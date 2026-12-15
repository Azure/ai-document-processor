"""Regression tests exercise real helpers; service boundaries are replaced with fakes."""
import base64
import importlib
import importlib.util
import logging
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import fitz
import pytest


class SourceStorage:
    """Bronze sources for the HTTP start; names in missing do not exist."""
    def __init__(self):
        self.missing, self.read = set(), []

    def get_blob_client(self, container, name):
        def properties():
            from azure.core.exceptions import ResourceNotFoundError
            self.read.append((container, name))
            if name in self.missing:
                raise ResourceNotFoundError('BlobNotFound')
            return SimpleNamespace(etag='"synthetic"')
        return SimpleNamespace(get_blob_properties=properties)


@pytest.fixture
def runtime(monkeypatch, request):
    import azure.durable_functions as df
    for key in ('BLOB_TRIGGER_SOURCE', 'FUNCTION_APP_HOST_PLAN', 'AZURE_NETWORK_ISOLATION', 'AZURE_FUNCTIONS_ENVIRONMENT'):
        monkeypatch.delenv(key, raising=False)
    for key, value in getattr(request, 'param', {}).items():
        monkeypatch.setenv(key, value)
    # Drive the real generator directly; Azure's outer adapter expects history JSON.
    monkeypatch.setattr(df.Orchestrator, 'create', lambda function: function)
    values = {'PROMPT_FILE': 'prompts.yaml', 'OPENAI_API_BASE': 'https://example.invalid',
              'OPENAI_MODEL': 'example', 'OPENAI_API_VERSION': '2024-10-21', 'LOG_CONTENT': 'false'}

    class Config:
        credential = SimpleNamespace(get_token=lambda *args: SimpleNamespace(token='synthetic-token'))

        def get_value(self, key, default=None):
            return values.get(key, default)

        def read_env_boolean(self, key, default=False):
            return str(values.get(key, default)).lower() == 'true'

    configuration = ModuleType('configuration')
    configuration.Configuration = Config
    monkeypatch.setitem(sys.modules, 'configuration', configuration)
    blobs = ModuleType('pipelineUtils.blob_functions')
    blobs.BlobMetadata = lambda **kwargs: SimpleNamespace(to_dict=lambda: kwargs)
    blobs.list_blobs = lambda *args: []
    blobs.get_blob_content = lambda *args, **kwargs: b'system_prompt: extract\nuser_prompt: invoice\n'
    blobs.write_to_blob = lambda *args: True
    blobs.blob_service_client = SourceStorage()
    monkeypatch.setitem(sys.modules, 'pipelineUtils.blob_functions', blobs)
    db = ModuleType('pipelineUtils.db')
    db.save_chat_message = lambda *args: None
    monkeypatch.setitem(sys.modules, 'pipelineUtils.db', db)
    names = ['pipelineUtils.content_logging', 'pipelineUtils.prompts', 'pipelineUtils.azure_openai',
             'activities.callAiFoundry', 'activities.callFoundryMultiModal', 'activities.runDocIntel',
             'activities.writeToBlob', 'activities.speechToText', 'pipelineUtils.review_settings',
             'pipelineUtils.review_store', 'activities.evaluateReview', 'activities.updateReview',
             'activities.releaseReview', 'review_api', 'function_app']
    loaded = {}
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
        loaded[name] = importlib.import_module(name)
    yield SimpleNamespace(values=values, modules=loaded, blobs=blobs)
    for name in names:
        sys.modules.pop(name, None)


def test_blank_document_has_empty_text(runtime, monkeypatch):
    module = runtime.modules['activities.runDocIntel']
    for paragraphs in (None, []):
        monkeypatch.setattr(module, 'DocumentIntelligenceClient', lambda **kwargs: SimpleNamespace(
            begin_analyze_document=lambda *args: SimpleNamespace(result=lambda: SimpleNamespace(paragraphs=paragraphs))))
        assert module.extract_text_from_blob.build().get_user_function()({'name': 'blank.pdf', 'container': 'bronze'}) == ''


@pytest.mark.parametrize('runtime,source,blob_count', [
    ({}, 'EventGrid', 1),
    ({'FUNCTION_APP_HOST_PLAN': 'FlexConsumption'}, 'EventGrid', 1),
    ({'FUNCTION_APP_HOST_PLAN': 'Dedicated', 'AZURE_NETWORK_ISOLATION': 'true',
      'BLOB_TRIGGER_SOURCE': 'LogsAndContainerScan'}, 'LogsAndContainerScan', 1),
    ({'AZURE_FUNCTIONS_ENVIRONMENT': 'Development'}, 'EventGrid', 2),
    ({'AZURE_FUNCTIONS_ENVIRONMENT': 'Development', 'BLOB_TRIGGER_SOURCE': 'LogsAndContainerScan'},
     'LogsAndContainerScan', 1),
], indirect=['runtime'])
def test_blob_trigger_indexing_preserves_name_path_and_selects_one_polling_listener(runtime, source, blob_count):
    import json
    functions = runtime.modules['function_app'].app.get_functions()
    bindings = [(function.get_function_name(), binding) for function in functions
                for binding in json.loads(function.get_function_json())['bindings'] if binding['type'] == 'blobTrigger']
    assert len(bindings) == blob_count
    production = next(binding for name, binding in bindings if name == 'start_orchestrator_on_blob')
    assert production['source'] == source
    assert production['path'] == 'bronze/{name}' and production['connection'] == 'DataStorage'


def test_blob_source_is_a_startup_setting_and_handler_still_uses_existing_start(runtime, monkeypatch):
    import asyncio
    module = runtime.modules['function_app']
    monkeypatch.setenv('BLOB_TRIGGER_SOURCE', 'LogsAndContainerScan')
    assert module.BLOB_TRIGGER_SOURCE == 'EventGrid'
    calls = []

    async def start(client, blob, storage):
        calls.append((client, blob, storage))
        return 'synthetic-case'

    monkeypatch.setattr(module, 'start_case', start)
    blob = SimpleNamespace(name='bronze/document.pdf', uri='https://synthetic.invalid/bronze/document.pdf', length=12)
    asyncio.run(module.start_orchestrator_blob.build().get_user_function().__wrapped__(blob, 'client'))
    assert calls[0][0] == 'client'
    assert calls[0][1]['name'] == blob.name and 'review' in calls[0][1]
    assert calls[0][2] is runtime.blobs.blob_service_client


@pytest.mark.parametrize('auth_mode,review,management_urls', [
    ('entra', 'true', False),
    ('key', 'true', True),
    ('entra', 'false', True),
])
def test_http_start_hides_management_urls_only_for_entra_review(runtime, monkeypatch, auth_mode, review, management_urls):
    import asyncio
    import json
    import azure.functions as func
    module = runtime.modules['function_app']
    monkeypatch.setenv('REVIEW_AUTH_MODE', auth_mode)
    runtime.values['HUMAN_REVIEW_ENABLED'] = review

    async def start(client, blob, storage):
        return 'synthetic-case'

    class Client:
        def create_check_status_response(self, req, instance_id):
            return func.HttpResponse(json.dumps({'id': instance_id, 'sendEventPostUri': 'https://synthetic.invalid/?code=hub-key'}),
                                     status_code=202)

    monkeypatch.setattr(module, 'start_case', start)
    req = func.HttpRequest(method='POST', url='https://synthetic.invalid/api/client', body=b'{"name": "document.pdf"}')
    result = asyncio.run(module.start_orchestrator_http.build().get_user_function().__wrapped__(req, Client()))
    body = json.loads(result.get_body())
    assert result.status_code == 202 and body['id'] == 'synthetic-case'
    assert ('sendEventPostUri' in body) == management_urls
    assert ('hub-key' in result.get_body().decode()) == management_urls


def test_indexing_refuses_private_flex_before_registering_a_broken_trigger(runtime, monkeypatch):
    monkeypatch.setenv('AZURE_NETWORK_ISOLATION', 'true')
    monkeypatch.setenv('FUNCTION_APP_HOST_PLAN', 'FlexConsumption')
    with pytest.raises(ValueError, match='Private automatic blob ingestion requires'):
        importlib.reload(runtime.modules['function_app'])


@pytest.mark.parametrize('name,code,ignored', [
    ('bronze/_eval/run/sample.pdf', 'BlobNotFound', True),
    ('bronze/_eval/run/sample.pdf', 'ContainerNotFound', False),
    ('bronze/invoice.pdf', 'BlobNotFound', False),
])
def test_late_native_delivery_ignores_only_removed_eval_inputs(runtime, monkeypatch, name, code, ignored):
    import asyncio
    from azure.core.exceptions import ResourceNotFoundError

    module = runtime.modules['function_app']

    async def missing(*args):
        error = ResourceNotFoundError('Missing')
        error.error_code = code
        raise error

    monkeypatch.setattr(module, 'start_case', missing)
    blob = SimpleNamespace(name=name, length=12, uri='https://synthetic.invalid/' + name)
    if ignored:
        asyncio.run(module._handle_blob_trigger(blob, 'client'))
    else:
        with pytest.raises(ResourceNotFoundError):
            asyncio.run(module._handle_blob_trigger(blob, 'client'))



def test_cosmos_prompt_setting_is_actionable(runtime):
    with pytest.raises(ValueError, match='PROMPT_FILE=COSMOS is unsupported'):
        runtime.modules['pipelineUtils.prompts'].load_prompts('COSMOS')


@pytest.mark.parametrize('extension', ['pdf', 'png', 'jpg'])
def test_multimodal_converts_supported_inputs_to_png(runtime, monkeypatch, extension):
    module = runtime.modules['activities.callFoundryMultiModal']
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 60), 'ZEBRA-image-regression')
    content = doc.tobytes() if extension == 'pdf' else page.get_pixmap().tobytes(extension)
    monkeypatch.setattr(module, 'get_blob_content', lambda *args, **kwargs: content)
    images = module.convert_to_base64_images({'name': 'bronze/folder/test.' + extension, 'container': 'bronze'})
    assert len(images) == 1
    assert base64.b64decode(images[0]).startswith(b'\x89PNG')


def test_openai_receives_images_in_user_message(runtime, monkeypatch):
    module = runtime.modules['pipelineUtils.azure_openai']
    calls = []
    response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{}'))],
                               usage=SimpleNamespace(prompt_tokens=1, completion_tokens=2, total_tokens=3), model='example')

    def create(**kwargs):
        calls.append(kwargs)
        return response

    monkeypatch.setattr(module, 'get_bearer_token_provider', lambda *args: lambda: 'synthetic-token')
    monkeypatch.setattr(module, 'AzureOpenAI', lambda **kwargs: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    assert module.run_prompt('case', 'system', 'read', base64_images=['aW1hZ2U=']) == '{}'
    assert calls[0]['messages'][1]['content'][1] == {
        'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,aW1hZ2U='}}


def test_content_logging_requires_opt_in(runtime, caplog):
    module = runtime.modules['pipelineUtils.content_logging']
    with caplog.at_level(logging.INFO):
        module.log_content('document', 'ZEBRA-hidden')
        assert 'ZEBRA-hidden' not in caplog.text
        runtime.values['LOG_CONTENT'] = 'true'
        module.log_content('document', 'ZEBRA-visible')
        assert 'ZEBRA-visible' in caplog.text


def test_content_logging_loads_configuration_once(runtime, monkeypatch):
    module = runtime.modules['pipelineUtils.content_logging']
    created = []

    class Counted(module.Configuration):
        def __init__(self):
            created.append(self)

    monkeypatch.setattr(module, 'Configuration', Counted)
    monkeypatch.setattr(module, '_config', None)
    for _ in range(5):
        assert module.content_logging_enabled() is False
    assert len(created) == 1


@pytest.mark.parametrize('failed_roles', [('system',), ('user',), ('assistant',), ('system', 'user', 'assistant')])
def test_history_failure_preserves_one_model_call_and_result(runtime, monkeypatch, caplog, failed_roles):
    module = runtime.modules['pipelineUtils.azure_openai']
    writes, calls = [], []
    def save(identifier, role, content, usage):
        writes.append((identifier, role, content, usage))
        if role in failed_roles:
            raise RuntimeError('ZEBRA-history-secret')
    result = 'ZEBRA-output'
    completion = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=result))],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=2, total_tokens=3), model='example')
    monkeypatch.setattr(module, 'save_chat_message', save)
    monkeypatch.setattr(module, 'get_bearer_token_provider', lambda *args: lambda: 'synthetic-token')
    monkeypatch.setattr(module, 'AzureOpenAI', lambda **kwargs: SimpleNamespace(chat=SimpleNamespace(
        completions=SimpleNamespace(create=lambda **kwargs: (calls.append(kwargs) or completion)))))
    with caplog.at_level(logging.WARNING):
        assert module.run_prompt('case-history', 'ZEBRA-system', 'ZEBRA-user') == result
    assert len(calls) == 1
    assert [item[1] for item in writes] == ['system', 'user', 'assistant']
    assert all(item[0] == 'case-history' for item in writes)
    assert writes[-1][2:] == (result, {'prompt_tokens': 1, 'completion_tokens': 2, 'total_tokens': 3, 'model': 'example'})
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == len(failed_roles)
    assert all('case-history' in record.getMessage() and not record.exc_info for record in warnings)
    assert all('role ' + role in caplog.text for role in failed_roles)
    assert 'ZEBRA-' not in caplog.text


def test_history_failures_do_not_hide_a_real_model_failure(runtime, monkeypatch, caplog):
    module = runtime.modules['pipelineUtils.azure_openai']
    writes, calls = [], []
    failure = RuntimeError('Model request failed')
    def save(identifier, role, content, usage):
        writes.append(role)
        raise RuntimeError('ZEBRA-history-secret')
    def create(**kwargs):
        calls.append(kwargs)
        raise failure
    monkeypatch.setattr(module, 'save_chat_message', save)
    monkeypatch.setattr(module, 'get_bearer_token_provider', lambda *args: lambda: 'synthetic-token')
    monkeypatch.setattr(module, 'AzureOpenAI', lambda **kwargs: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    with pytest.raises(RuntimeError) as caught:
        module.run_prompt('case-model-failure', 'ZEBRA-system', 'ZEBRA-user')
    assert caught.value is failure and len(calls) == 1
    assert writes == ['system', 'user']
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 2 and all('case-model-failure' in record.getMessage() for record in warnings)
    assert 'ZEBRA-' not in caplog.text


def test_output_naming_preserves_compatibility_and_separates_folders(runtime):
    path = runtime.modules['activities.writeToBlob'].output_path
    assert path('bronze/a/x.pdf') == 'x-output.json'
    assert path('a/x.pdf', keep_folders=True) == 'a/x.pdf-output.json'
    assert path('b/x.pdf', keep_folders=True) == 'b/x.pdf-output.json'
    assert path('a/x.docx', keep_folders=True) == 'a/x.docx-output.json'


class Context:
    instance_id = 'case-test'

    def __init__(self, settings):
        self.settings = settings
        self.calls = []
        self.status = None

    def get_input(self):
        return {'name': 'a/x.pdf', 'container': 'bronze', 'settings': self.settings}

    def call_activity_with_retry(self, name, retry, payload):
        self.calls.append((name, payload))
        return name

    def set_custom_status(self, status):
        self.status = status


def test_review_off_text_path_retains_baseline_sequence(runtime):
    context = Context({})
    flow = runtime.modules['function_app'].process_blob.build().get_user_function()(context)
    assert next(flow) == 'runDocIntel'
    assert flow.send('extracted') == 'callAoai'
    assert context.calls[-1][1]['instance_id'] == context.instance_id
    assert flow.send('{"total":12}') == 'writeToBlob'
    with pytest.raises(StopIteration) as stopped:
        flow.send({'success': True})
    assert stopped.value.value['text_result'] == '{"total":12}'
    assert context.calls[-1][1]['keep_folders'] is False
    assert context.calls[-1][1]['final_output_container'] == 'silver'


def test_document_extraction_failure_waits_for_operator_in_process_blob(runtime):
    from test_review_flow import Context as ReviewContext

    context = ReviewContext()
    context.get_input = lambda: {'name': 'invoice.pdf', 'container': 'bronze',
                                 'review': {'enabled': True}}
    flow = runtime.modules['function_app'].process_blob.build().get_user_function()(context)
    race = next(flow)
    extraction, *waits = race.children
    assert extraction.name == 'runDocIntel'
    # Every yield keeps one wait open per review command.
    assert [wait.name for wait in waits] == ['ReviewCancel', 'ReviewDecision', 'ReviewRetry']
    # The workflow retries the step itself, pausing between attempts, and keeps the waits open.
    for _ in range(4):
        extraction.complete(RuntimeError('Document extraction failed'))
        pause = flow.send(extraction)
        assert pause.children[0].kind == 'pause' and pause.children[1:] == waits
        pause.children[0].complete(None)
        extraction = flow.send(pause.children[0]).children[0]
        assert extraction.name == 'runDocIntel'
    extraction.complete(RuntimeError('Document extraction failed'))

    write = flow.send(extraction).children[0]
    assert write.name == 'updateReview'
    assert write.payload['status'] == 'needs_attention'
    assert write.payload['failed_step'] == 'runDocIntel'
    assert write.payload['history'][-1]['event'] == 'step_failed'
    write.complete({'id': context.instance_id})
    wait = flow.send(write)
    assert wait.children[0].kind == 'timer'
    assert all(task in wait.children for task in waits)
    assert [task.name for task in context.attempts] == ['runDocIntel'] * 5 + ['updateReview']
    flow.close()


def test_multimodal_calls_model_once(runtime):
    context = Context({'multi_modal': True})
    flow = runtime.modules['function_app'].process_blob.build().get_user_function()(context)
    assert next(flow) == 'callAoaiMultiModal'
    assert context.calls[-1][1]['instance_id'] == context.instance_id
    assert flow.send('{}') == 'writeToBlob'
    with pytest.raises(StopIteration):
        flow.send({'success': True})
    assert [name for name, _ in context.calls] == ['callAoaiMultiModal', 'writeToBlob']


def test_unsupported_vision_has_clear_status(runtime):
    context = Context({'ai_vision': True})
    flow = runtime.modules['function_app'].process_blob.build().get_user_function()(context)
    with pytest.raises(StopIteration) as stopped:
        next(flow)
    assert 'AI_VISION_ENABLED' in stopped.value.value['error']
    assert context.status['status'] == 'unsupported_configuration'
    assert context.calls == []


def test_settings_are_read_before_orchestration(runtime):
    module = runtime.modules['function_app']
    runtime.values['AOAI_MULTI_MODAL'] = 'true'
    captured = module.snapshot_input({'name': 'a.pdf', 'container': 'bronze'})
    runtime.values['AOAI_MULTI_MODAL'] = 'false'
    assert captured['settings']['multi_modal'] is True


def test_eval_prefix_skips_review_and_preserves_run_folders(runtime, monkeypatch):
    module = runtime.modules['function_app']
    runtime.values['HUMAN_REVIEW_ENABLED'] = 'true'
    settings = runtime.modules['pipelineUtils.review_settings']
    monkeypatch.setattr(settings, 'get_blob_content', lambda *args: pytest.fail('Eval must not read review rules'))
    captured = module.snapshot_input({'name': 'bronze/_eval/run/file.pdf', 'container': 'bronze'})
    assert captured['review']['enabled'] is False
    assert captured['review']['evaluation'] is True
    assert captured['settings']['keep_folders'] is True
    assert captured['prompt_file'] == '_eval/run/prompts.yaml'


def test_rules_are_snapshotted_and_decimal_waits_preserved(runtime, monkeypatch):
    runtime.values['HUMAN_REVIEW_ENABLED'] = 'true'
    module = runtime.modules['pipelineUtils.review_settings']
    monkeypatch.setattr(module, 'get_blob_content', lambda *args: b'review:\n  mode: always\n  timeout_hours: 0.01\n')
    first = module.read_review_settings('file.pdf')
    monkeypatch.setattr(module, 'get_blob_content', lambda *args: b'review:\n  mode: never\n')
    second = module.read_review_settings('file.pdf')
    assert first['rules']['mode'] == 'always'
    assert first['rules']['timeout_hours'] == .01
    assert second['rules']['mode'] == 'never'
    assert first['rules_version'] != second['rules_version']


def test_configuration_failure_never_exposes_connection_string(monkeypatch, caplog):
    path = Path(__file__).parents[1] / 'configuration/configuration.py'
    spec = importlib.util.spec_from_file_location('isolated_configuration', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.delenv('APP_CONFIGURATION_URI', raising=False)
    monkeypatch.delenv('AZURE_FUNCTIONS_ENVIRONMENT', raising=False)
    secret = 'Endpoint=https://synthetic.invalid;Id=synthetic;Secret=ZEBRA-not-a-credential'
    monkeypatch.setenv('AZURE_APPCONFIG_CONNECTION_STRING', secret)
    monkeypatch.setattr(module, 'DefaultAzureCredential', lambda **kwargs: object())

    def fail(**kwargs):
        raise ValueError(secret)

    monkeypatch.setattr(module, 'load', fail)
    with pytest.raises(RuntimeError) as caught:
        module.Configuration()
    assert secret not in str(caught.value)
    assert secret not in caplog.text
    assert caught.value.__suppress_context__


def test_configuration_connection_fallback_loads_without_logging_value(monkeypatch, caplog):
    path = Path(__file__).parents[1] / 'configuration/configuration.py'
    spec = importlib.util.spec_from_file_location('fallback_configuration', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.delenv('APP_CONFIGURATION_URI', raising=False)
    monkeypatch.delenv('AZURE_FUNCTIONS_ENVIRONMENT', raising=False)
    fake = 'Endpoint=https://synthetic.invalid;Id=synthetic;Secret=ZEBRA-not-a-credential'
    monkeypatch.setenv('AZURE_APPCONFIG_CONNECTION_STRING', fake)
    monkeypatch.setattr(module, 'DefaultAzureCredential', lambda **kwargs: object())
    calls = []

    def load(**kwargs):
        calls.append(kwargs)
        return {'fallback_setting': 'loaded'}

    monkeypatch.setattr(module, 'load', load)
    with caplog.at_level('INFO'):
        config = module.Configuration()
    assert config.get_value('fallback_setting') == 'loaded'
    assert len(calls) == 1
    assert calls[0]['connection_string'] == fake
    assert 'endpoint' not in calls[0]
    assert fake not in caplog.text

@pytest.mark.parametrize('runtime', [{'AZURE_NETWORK_ISOLATION': 'true', 'FUNCTION_APP_HOST_PLAN': 'FlexConsumption',
                                      'BLOB_TRIGGER_SOURCE': 'PrivateTimerScan', 'AZURE_FUNCTIONS_ENVIRONMENT': 'Development'}],
                         indirect=True)
def test_private_flex_indexes_one_timer_and_no_blob_listener(runtime):
    import json
    bindings = [(f.get_function_name(), b) for f in runtime.modules['function_app'].app.get_functions()
                for b in json.loads(f.get_function_json())['bindings']]
    triggers = [b for name, b in bindings if name == 'scan_private_bronze' and b['type'] == 'timerTrigger']
    assert len(triggers) == 1 and triggers[0]['schedule'] == '0 * * * * *' and triggers[0]['useMonitor']
    assert not any(b['type'] == 'blobTrigger' for _, b in bindings)


class SpeechResponse:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    def json(self):
        return self.body


def speech_module(runtime, monkeypatch, responses):
    module = runtime.modules['activities.speechToText']

    class Config:
        credential = SimpleNamespace(get_token=lambda *args: SimpleNamespace(token='synthetic-token'))

        def get_value(self, key, default=None):
            return 'https://speech.invalid/'

    calls = []

    def call(method):
        def send(url, **kwargs):
            calls.append((method, url))
            return responses.pop(0)
        return send

    monkeypatch.setattr(module, 'Configuration', Config)
    monkeypatch.setattr(module.requests, 'post', call('POST'))
    monkeypatch.setattr(module.requests, 'get', call('GET'))
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: None)
    return module.run.build().get_user_function(), calls


def test_speech_submission_error_is_logged_and_raised_clearly(runtime, monkeypatch, caplog):
    run, calls = speech_module(runtime, monkeypatch, [SpeechResponse(401, {'error': {
        'code': 'PermissionDenied', 'message': 'Principal does not have access'}})])
    with caplog.at_level(logging.ERROR), pytest.raises(RuntimeError, match='submission failed: HTTP 401 PermissionDenied'):
        run({'name': 'hello.wav', 'container': 'bronze', 'uri': 'https://data.invalid/bronze/hello.wav'})
    assert calls == [('POST', 'https://speech.invalid/speechtotext/transcriptions:submit?api-version=2025-10-15')]
    assert 'Principal does not have access' in caplog.text


def test_failed_transcription_reports_the_service_error(runtime, monkeypatch, caplog):
    run, _ = speech_module(runtime, monkeypatch, [
        SpeechResponse(201, {'self': 'https://speech.invalid/t/1'}),
        SpeechResponse(200, {'status': 'Failed', 'properties': {'error': {
            'code': 'InvalidData', 'message': 'Failed to download the audio'}}})])
    with caplog.at_level(logging.ERROR), pytest.raises(RuntimeError, match='InvalidData: Failed to download the audio'):
        run({'name': 'hello.wav', 'container': 'bronze', 'uri': 'https://data.invalid/bronze/hello.wav'})


def test_successful_transcription_reads_the_transcription_file(runtime, monkeypatch):
    run, _ = speech_module(runtime, monkeypatch, [
        SpeechResponse(201, {'self': 'https://speech.invalid/t/1'}),
        SpeechResponse(200, {'status': 'Succeeded', 'links': {'files': 'https://speech.invalid/t/1/files'}}),
        SpeechResponse(200, {'values': [{'kind': 'TranscriptionReport', 'links': {'contentUrl': 'https://r'}},
                                        {'kind': 'Transcription', 'links': {'contentUrl': 'https://c'}}]}),
        SpeechResponse(200, {'combinedRecognizedPhrases': [{'display': 'Hello world.'}]})])
    assert run({'name': 'hello.wav', 'container': 'bronze', 'uri': 'https://data.invalid/bronze/hello.wav'}) == 'Hello world.'


def test_process_blob_handles_concurrent_approvals_under_sdk_replay(runtime):
    import warnings
    from durable_replay import Replay
    records = []

    def activity(name, payload):
        if name == 'updateReview':
            records.append(payload)
            return {'id': payload['id']}
        return {'runDocIntel': 'text', 'callAoai': '{"total": 1}', 'writeToBlob': {'success': True},
                'evaluateReview': {'output': {'total': 1}, 'reasons': [{'reason': 'flagged'}]},
                'releaseReview': {'path': 'invoice.pdf-output.json', 'container': 'gold'}}[name]

    orchestrator = runtime.modules['function_app'].process_blob.build().get_user_function()
    review = {'enabled': True, 'rules': {'approvals_required': 2}, 'release_container': 'gold', 'rules_version': 'v1'}
    approve = lambda actor, command_id: ('ReviewDecision', {  # noqa: E731
        'decision': 'approve', 'actor': actor, 'command_id': command_id})
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        replay = Replay(orchestrator, activity, {'name': 'invoice.pdf', 'container': 'bronze', 'review': review})
        replay.complete_activities()
        assert records[-1]['status'] == 'awaiting_review'
        # The same identity twice in one batch, then a second approver.
        replay.deliver(approve('one', 'a'), approve('one', 'b'))
        replay.complete_activities()
        replay.deliver(approve('two', 'c'))
        replay.complete_activities()
    assert replay.error is None and replay.done
    assert replay.output['status'] == 'completed'
    assert max(replay.timers_per_episode) <= 1
    assert [a['actor'] for a in records[-1]['approvals']] == ['one', 'two']
    assert [e['event'] for e in records[-1]['history'] if e.get('command_id') == 'b'] == ['decision_not_applied']
    assert [name for name, _ in replay.calls].count('releaseReview') == 1


def test_http_start_refuses_a_missing_blob_with_404(runtime, monkeypatch):
    import asyncio
    import json
    import azure.functions as func
    module = runtime.modules['function_app']
    runtime.blobs.blob_service_client.missing.add('absent.pdf')
    started = []

    async def start(client, blob, storage):
        started.append(blob)
        return 'synthetic-case'

    monkeypatch.setattr(module, 'start_case', start)
    handler = module.start_orchestrator_http.build().get_user_function().__wrapped__
    req = func.HttpRequest(method='POST', url='https://synthetic.invalid/api/client', body=b'{"name": "bronze/absent.pdf"}')
    result = asyncio.run(handler(req, None))
    assert result.status_code == 404 and result.mimetype == 'application/json'
    assert 'absent.pdf' in json.loads(result.get_body())['error']
    assert started == [] and runtime.blobs.blob_service_client.read == [('bronze', 'absent.pdf')]


@pytest.mark.parametrize('body', [b'not json', b'[]', b'{}', b'{"name": ""}', b'{"name": 7}'])
def test_http_start_refuses_a_malformed_request_with_json_400(runtime, body):
    import asyncio
    import json
    import azure.functions as func
    module = runtime.modules['function_app']
    handler = module.start_orchestrator_http.build().get_user_function().__wrapped__
    req = func.HttpRequest(method='POST', url='https://synthetic.invalid/api/client', body=body)
    result = asyncio.run(handler(req, None))
    assert result.status_code == 400 and json.loads(result.get_body())['error']
    assert runtime.blobs.blob_service_client.read == []
