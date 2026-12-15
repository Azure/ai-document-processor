import asyncio
import os
import json
import logging

import azure.functions as func
import azure.durable_functions as df
from azure.core.exceptions import ResourceNotFoundError
from azure.durable_functions import RetryOptions


from activities import runDocIntel, callAiFoundry, writeToBlob, speechToText, callFoundryMultiModal
from activities import evaluateReview, updateReview, releaseReview, notifyReview
from pipelineUtils.review_settings import read_review_settings, source_name
from pipelineUtils.review_flow import begin_review, run_step, review_gate, finish_case, CaseEnded
from review_api import bp as review_routes
from configuration import Configuration

from pipelineUtils.blob_functions import BlobMetadata, blob_service_client
from health import bp as health_routes
from pipelineUtils.review_start import start_case
from maintenance import bp as maintenance_routes
from pipelineUtils.blob_trigger import blob_trigger_source
from pipelineUtils.review_auth import mode as review_auth_mode

BLOB_TRIGGER_SOURCE = blob_trigger_source(os.environ)
config = Configuration()

# NEXT_STAGE = config.get_value("NEXT_STAGE")
FINAL_OUTPUT_CONTAINER = config.get_value("FINAL_OUTPUT_CONTAINER")

app = df.DFApp(http_auth_level=func.AuthLevel.FUNCTION)


def snapshot_input(blob):
    # Settings are inputs to replay, not reads made while replaying an orchestration.
    review = read_review_settings(blob['name'], blob.get('container', 'bronze'))
    captured = {**blob, 'review': review, 'settings': {
        'multi_modal': config.read_env_boolean('AOAI_MULTI_MODAL'),
        'ai_vision': config.read_env_boolean('AI_VISION_ENABLED'),
        'keep_folders': config.read_env_boolean('OUTPUT_KEEP_FOLDERS') or review['enabled'] or review['evaluation'],
        'output_container': config.get_value('FINAL_OUTPUT_CONTAINER', 'silver')}}
    if review['evaluation']:
        prefix = '/'.join(source_name(blob['name'], blob.get('container', 'bronze')).split('/')[:2])
        captured['prompt_file'] = prefix + '/prompts.yaml'
    return captured


# Shared handler for blob triggers (used by both EventGrid and polling triggers)
async def _handle_blob_trigger(
    blob: func.InputStream,
    client: df.DurableOrchestrationClient,
):
    logging.info(f"Blob Trigger - Blob Received: {blob}")
    logging.info(f"path: {blob.name}")
    logging.info(f"Size: {blob.length} bytes")
    logging.info(f"URI: {blob.uri}")

    blob_metadata = BlobMetadata(
        name=blob.name,
        container="bronze",
        uri=blob.uri
    )
    logging.info(f"Blob Metadata: {blob_metadata}")
    logging.info(f"Blob Metadata JSON: {blob_metadata.to_dict()}")
    captured = snapshot_input(blob_metadata.to_dict())
    try:
        instance_id = await start_case(client, captured, blob_service_client)
    except ResourceNotFoundError as error:
        # A duplicate notification can arrive after the scorer removes its input.
        if not captured['review']['evaluation'] or getattr(error, 'error_code', None) != 'BlobNotFound':
            raise
        logging.info("Evaluation input already removed: %s", blob.name)
        return
    logging.info(f"Started orchestration {instance_id} for blob {blob.name}")


# A private Flex app uses the platform timer to discover bronze blobs inside its VNet.
if BLOB_TRIGGER_SOURCE == 'PrivateTimerScan':
    from pipelineUtils.private_scan import scan_bronze

    @app.function_name(name="scan_private_bronze")
    @app.timer_trigger(schedule="0 * * * * *", arg_name="timer", use_monitor=True)
    @app.durable_client_input(client_name="client")
    async def scan_private_bronze(timer: func.TimerRequest, client: df.DurableOrchestrationClient):
        await scan_bronze(client, blob_service_client, snapshot_input)
else:
    @app.function_name(name="start_orchestrator_on_blob")
    @app.blob_trigger(
        arg_name="blob",
        path="bronze/{name}",
        connection="DataStorage",
        source=BLOB_TRIGGER_SOURCE,
    )
    @app.durable_client_input(client_name="client")
    async def start_orchestrator_blob(
        blob: func.InputStream,
        client: df.DurableOrchestrationClient,
    ):
        await _handle_blob_trigger(blob, client)


# Local development: Polling-based blob trigger (only registered in Development environment)
if os.getenv("AZURE_FUNCTIONS_ENVIRONMENT") == "Development" and BLOB_TRIGGER_SOURCE == 'EventGrid':
    @app.function_name(name="start_orchestrator_on_blob_local")
    @app.blob_trigger(
        arg_name="blob",
        path="bronze/{name}",
        connection="DataStorage",
        # No source="EventGrid" — uses polling instead
    )
    @app.durable_client_input(client_name="client")
    async def start_orchestrator_blob_local(
        blob: func.InputStream,
        client: df.DurableOrchestrationClient,
    ):
        await _handle_blob_trigger(blob, client)


def json_error(message, status):
    return func.HttpResponse(json.dumps({'error': message}), status_code=status, mimetype='application/json')


# An HTTP-triggered function with a Durable Functions client binding
@app.route(route="client")
@app.durable_client_input(client_name="client")
async def start_orchestrator_http(req: func.HttpRequest, client):
    """
    Starts a new orchestration instance and returns a response to the client.

    args:
        req (func.HttpRequest): The HTTP request object. Contains an array of JSONs with fields: name, and container
        client (DurableOrchestrationClient): The Durable Functions client.
    response:
        func.HttpResponse: The HTTP response object.
    """
    
    #Perform basic validation on the request body
    try:
        body = req.get_json()
        if not isinstance(body, dict) or not isinstance(body.get("name"), str) or not body["name"]:
            raise ValueError("name is required")
        blob_name = body.get("name")
        blob_uri = body.get("uri")

    except ValueError:
        return json_error('A JSON object with a non-empty "name" is required', 400)

    try:
        # Refuse a missing source here rather than failing inside case start.
        source = blob_service_client.get_blob_client('bronze', blob_name.removeprefix('bronze/'))
        await asyncio.to_thread(source.get_blob_properties)
    except ResourceNotFoundError:
        return json_error(f'No blob named {blob_name} in the bronze container', 404)

    blob_input = {
        "name": blob_name,
        "container": "bronze",
        "uri": blob_uri
    }

    #invoke the process_blob function with the list of blobs
    instance_id = await start_case(client, snapshot_input(blob_input), blob_service_client)
    logging.info(f"Started orchestration with Batch ID = '{instance_id}'.")

    if review_auth_mode() == 'entra' and config.read_env_boolean('HUMAN_REVIEW_ENABLED'):
        # Management URLs carry the task-hub key, which can raise review events
        # directly and bypass the identity checks in the review API.
        return func.HttpResponse(json.dumps({'id': instance_id}), status_code=202, mimetype='application/json')
    response = client.create_check_status_response(req, instance_id)
    return response


#Sub orchestrator
@app.function_name(name="process_blob")
@app.orchestration_trigger(context_name="context")
def process_blob(context):
    blob_input = context.get_input()
    settings = blob_input.get('settings', {})
    sub_orchestration_id = context.instance_id 
    logging.info(f"Process Blob sub Orchestration - Processing blob_metadata: {blob_input} with sub orchestration id: {sub_orchestration_id}")
    # Get file extensions
    blob_name = blob_input.get("name", "")
    file_extension = blob_name.lower().split('.')[-1] if '.' in blob_name else ""
    # Audio file extensions
    audio_extensions = ['wav', 'mp3', 'opus', 'ogg', 'flac', 'wma', 'aac', 'webm']
    # Document file extensions
    document_extensions = ['pdf', 'docx', 'doc', 'xlsx', 'pptx', 'jpg', 'jpeg', 'png', 'tiff', 'bmp']
    

    # Define retry options for handling transient failures
    # Note: backoff_coefficient requires azure-functions-durable >= 1.3.0
    retry_options = RetryOptions(
        first_retry_interval_in_milliseconds=5000,    # 5 seconds initial wait
        max_number_of_attempts=5                       # More attempts for rate limit scenarios
    )

    subject = {'document_name': source_name(blob_input['name'], blob_input['container']),
               'container': blob_input['container'],
               'source_etag': blob_input.get('source_etag'),
               'silver_container': settings.get('output_container', 'silver'),
               'silver_path': writeToBlob.output_path(blob_input['name'], blob_input['container'],
                                                     settings.get('keep_folders', False), blob_input.get('review_version'))}
    ctl = begin_review(context, blob_input.get('review'), subject)
    ctl['retry'] = retry_options
    try:
        # 1. Process Data Source based on file type
        if settings.get('multi_modal') and file_extension in callFoundryMultiModal.IMAGE_TYPES:
            aoai_input = {
                "name": blob_input.get("name"),
                "container": blob_input.get("container"),
                "uri": blob_input.get("uri"),
                "instance_id": sub_orchestration_id,
                "prompt_file": blob_input.get("prompt_file"),
                "source_etag": blob_input.get("source_etag")
            }

            text_result = yield from run_step(context, ctl, "callAoaiMultiModal", aoai_input)


        elif settings.get('ai_vision'):
            result = {"status": "unsupported_configuration",
                      "error": "AI_VISION_ENABLED=true is unsupported; use Document Intelligence or AOAI_MULTI_MODAL"}
            context.set_custom_status(result)
            return result

        elif file_extension in audio_extensions:
            # Process audio with speech-to-text
            logging.info(f"Processing audio file: {blob_name}")
            text_result = yield from run_step(context, ctl, "speechToText", blob_input)

        elif file_extension in document_extensions:
            # Process document with Document Intelligence
            logging.info(f"Processing document file: {blob_name}")
            text_result = yield from run_step(context, ctl, "runDocIntel", blob_input)

        else:
            # Unsupported file type
            logging.warning(f"Unsupported file type: {file_extension} for blob: {blob_name}")
            return {
                "blob": blob_input,
                "error": f"Unsupported file type: {file_extension}",
                "status": "skipped"
            }

        # 2. Feed Output into AOAI to get insights
        # Package the data into a dictionary
        call_aoai_input = {
            "text_result": text_result,
            "instance_id": sub_orchestration_id,
            "prompt_file": blob_input.get("prompt_file")
        }

        if settings.get('multi_modal') and file_extension in callFoundryMultiModal.IMAGE_TYPES:
            aoai_output = text_result
        else:
            aoai_output = yield from run_step(context, ctl, "callAoai", call_aoai_input)


        # 3. Write AOAI output to Blob Storage
        task_result = yield from run_step(
            context, ctl, "writeToBlob",
            {
                "json_str": aoai_output,
                "blob_name": blob_input["name"],
                "final_output_container": settings.get('output_container', 'silver'),
                "source_container": blob_input["container"],
                "keep_folders": settings.get('keep_folders', False),
                "review_version": blob_input.get("review_version")
            }
        )
        if ctl['enabled']:
            checked = yield from run_step(context, ctl, 'evaluateReview', {'output': aoai_output, 'rules': ctl['rules'], 'case_id': context.instance_id})
            gate = yield from review_gate(context, ctl, checked['output'], checked['reasons'])
            if gate['status'] != 'approved':
                return {'case_id': context.instance_id, 'status': gate['status']}
            released = yield from run_step(context, ctl, 'releaseReview', {
                'case_id': context.instance_id, 'container': ctl['settings']['release_container'],
                'path': writeToBlob.output_path(blob_input['name'], blob_input['container'], True, blob_input.get('review_version')),
                'output': gate['output'], 'released_by': gate['released_by'],
                'rules_version': ctl['settings']['rules_version'],
                'released_at': context.current_utc_datetime.isoformat()}, releases=True)
            yield from finish_case(context, ctl, 'completed', gold_path=released['path'],
                                   gold_container=released['container'], released_by=gate['released_by'])
            return {'case_id': context.instance_id, 'status': 'completed', 'release': released}
        return {
            "blob": blob_input,
            "text_result": aoai_output,
            "task_result": task_result
        }
    except CaseEnded as ended:
        yield from finish_case(context, ctl, ended.status, ended.command, reason=ended.reason)
        return {'case_id': context.instance_id, 'status': ended.status}


app.register_functions(runDocIntel.bp)
app.register_functions(callAiFoundry.bp)
app.register_functions(writeToBlob.bp)
app.register_functions(speechToText.bp)
app.register_functions(callFoundryMultiModal.bp)
app.register_functions(health_routes)
app.register_functions(evaluateReview.bp)
app.register_functions(updateReview.bp)
app.register_functions(releaseReview.bp)
app.register_functions(review_routes)
app.register_functions(notifyReview.bp)
app.register_functions(maintenance_routes)
