import os
import logging

import azure.functions as func
import azure.durable_functions as df
from azure.durable_functions import RetryOptions


from activities import runDocIntel, callAiFoundry, writeToBlob, speechToText, callFoundryMultiModal
from configuration import Configuration

from pipelineUtils.blob_functions import BlobMetadata
from health import bp as health_routes

config = Configuration()

# NEXT_STAGE = config.get_value("NEXT_STAGE")
FINAL_OUTPUT_CONTAINER = config.get_value("FINAL_OUTPUT_CONTAINER")

app = df.DFApp(http_auth_level=func.AuthLevel.FUNCTION)


def snapshot_input(blob):
    # Settings are inputs to replay, not reads made while replaying an orchestration.
    return {**blob, 'settings': {
        'multi_modal': config.read_env_boolean('AOAI_MULTI_MODAL'),
        'ai_vision': config.read_env_boolean('AI_VISION_ENABLED'),
        'keep_folders': config.read_env_boolean('OUTPUT_KEEP_FOLDERS'),
        'output_container': config.get_value('FINAL_OUTPUT_CONTAINER', 'silver')}}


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
    instance_id = await client.start_new("process_blob", client_input=snapshot_input(blob_metadata.to_dict()))
    logging.info(f"Started orchestration {instance_id} for blob {blob.name}")


# Production: EventGrid-based blob trigger
@app.function_name(name="start_orchestrator_on_blob")
@app.blob_trigger(
    arg_name="blob",
    path="bronze/{name}",
    connection="DataStorage",
    source="EventGrid",
)
@app.durable_client_input(client_name="client")
async def start_orchestrator_blob(
    blob: func.InputStream,
    client: df.DurableOrchestrationClient,
):
    await _handle_blob_trigger(blob, client)


# Local development: Polling-based blob trigger (only registered in Development environment)
if os.getenv("AZURE_FUNCTIONS_ENVIRONMENT") == "Development":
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
        return func.HttpResponse("Invalid JSON.", status_code=400)

   
    blob_input = {
        "name": blob_name,
        "container": "bronze",
        "uri": blob_uri
    }

    #invoke the process_blob function with the list of blobs
    instance_id = await client.start_new('process_blob', client_input=snapshot_input(blob_input))
    logging.info(f"Started orchestration with Batch ID = '{instance_id}'.")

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

    # 1. Process Data Source based on file type
    if settings.get('multi_modal') and file_extension in callFoundryMultiModal.IMAGE_TYPES:
        aoai_input = {
            "name": blob_input.get("name"),
            "container": blob_input.get("container"),
            "uri": blob_input.get("uri"),
            "instance_id": sub_orchestration_id
        }

        text_result = yield context.call_activity_with_retry("callAoaiMultiModal", retry_options, aoai_input)


    elif settings.get('ai_vision'):
        result = {"status": "unsupported_configuration",
                  "error": "AI_VISION_ENABLED=true is unsupported; use Document Intelligence or AOAI_MULTI_MODAL"}
        context.set_custom_status(result)
        return result

    elif file_extension in audio_extensions:
        # Process audio with speech-to-text
        logging.info(f"Processing audio file: {blob_name}")
        text_result = yield context.call_activity_with_retry("speechToText", retry_options, blob_input)

    elif file_extension in document_extensions:
        # Process document with Document Intelligence
        logging.info(f"Processing document file: {blob_name}")
        text_result = yield context.call_activity_with_retry("runDocIntel", retry_options, blob_input)
        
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
        "instance_id": sub_orchestration_id 
    }

    if settings.get('multi_modal') and file_extension in callFoundryMultiModal.IMAGE_TYPES:
        aoai_output = text_result
    else:
        aoai_output = yield context.call_activity_with_retry("callAoai", retry_options, call_aoai_input)
    

    # 3. Write AOAI output to Blob Storage
    task_result = yield context.call_activity_with_retry(
        "writeToBlob", 
        retry_options,
        {
            "json_str": aoai_output, 
            "blob_name": blob_input["name"],
            "final_output_container": settings.get('output_container', 'silver'),
            "source_container": blob_input["container"],
            "keep_folders": settings.get('keep_folders', False)
        }
    )
    return {
        "blob": blob_input,
        "text_result": aoai_output,
        "task_result": task_result
    }   

app.register_functions(runDocIntel.bp)
app.register_functions(callAiFoundry.bp)
app.register_functions(writeToBlob.bp)
app.register_functions(speechToText.bp)
app.register_functions(callFoundryMultiModal.bp)
app.register_functions(health_routes)
