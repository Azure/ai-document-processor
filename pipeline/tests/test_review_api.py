import asyncio
import importlib
import json
import sys
from types import ModuleType, SimpleNamespace
import azure.functions as func
import pytest


@pytest.fixture
def api(monkeypatch):
    blobs = ModuleType('pipelineUtils.blob_functions')
    blobs.blob_service_client = object()
    monkeypatch.setitem(sys.modules, 'pipelineUtils.blob_functions', blobs)
    monkeypatch.delitem(sys.modules, 'review_api', raising=False)
    module = importlib.import_module('review_api')
    return module


def request(action='decision', body=None, params=None, headers=None):
    return func.HttpRequest(method='POST', url='https://example.invalid/api/reviews/case/' + action,
        route_params={'id': 'case', 'action': action}, params=params or {}, headers=headers or {},
        body=json.dumps(body if body is not None else {'decision': 'approve', 'actor': 'one'}).encode())


class Client:
    def __init__(self, record):
        self.record, self.events = record, []
        self.status_options = []

    async def get_status(self, identifier, **kwargs):
        self.status_options.append(kwargs)
        return SimpleNamespace(runtime_status=SimpleNamespace(name='Running'), input={'review': {'enabled': True}})

    async def raise_event(self, identifier, name, payload):
        self.events.append((name, payload))
        self.record['history'].append({k: payload[k] for k in ('command_id', 'command_fingerprint') if k in payload})
        self.record['status'] = 'cancelled' if name == 'ReviewCancel' else 'processing'


def test_sequential_duplicate_decision_returns_409(api, monkeypatch):
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 1, 'history': [], 'approvals': []}
    monkeypatch.setattr(api.review_store, 'read_record', lambda identifier: record)
    client = Client(record)
    # Exercise the endpoint body with a fake rich client. The Functions binding
    # wrapper constructs that client from its JSON trigger input in Azure.
    endpoint = api.command.build().get_user_function().__wrapped__
    first = asyncio.run(endpoint(request(), client))
    assert first.status_code == 202
    assert json.loads(first.get_body())['confirmation'] == 'recorded'
    assert json.loads(first.get_body())['accepted'] is True
    repeated = asyncio.run(endpoint(request(), client))
    assert repeated.status_code == 409
    assert json.loads(repeated.get_body()) == {'status': 'processing', 'error': 'This case is no longer awaiting review'}
    assert len(client.events) == 1


def test_receipt_for_a_command_that_was_not_applied_says_so(api, monkeypatch):
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 1, 'history': [], 'approvals': []}
    monkeypatch.setattr(api.review_store, 'read_record', lambda identifier: record)
    client = Client(record)
    endpoint = api.command.build().get_user_function().__wrapped__
    body = {'decision': 'approve', 'actor': 'one', 'command_id': '0b7f2c1e-4d5a-4c3b-9a8e-1f2d3c4b5a69'}
    first = json.loads(asyncio.run(endpoint(request(body=body), client)).get_body())
    # The case ended before the orchestration applied the decision.
    record['status'] = 'cancelled'
    record['history'][-1].update(event='decision_not_applied', not_applied='case_ended')
    replay = asyncio.run(endpoint(request(body=body), client))
    body = json.loads(replay.get_body())
    assert replay.status_code == 202 and body['command_id'] == first['command_id']
    assert body['confirmation'] == 'recorded' and body['status'] == 'cancelled'
    assert body['applied'] is False and body['not_applied'] == 'case_ended'
    assert len(client.events) == 1


def test_repeat_approval_by_the_same_identity_says_so(api, monkeypatch):
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 2, 'history': [],
              'approvals': [{'actor': 'one'}], 'approvals_required': 2}
    monkeypatch.setattr(api.review_store, 'read_record', lambda identifier: record)
    client = Client(record)
    endpoint = api.command.build().get_user_function().__wrapped__
    result = asyncio.run(endpoint(request(), client))
    assert result.status_code == 409
    assert json.loads(result.get_body()) == {'status': 'awaiting_review',
                                             'error': 'This identity has already approved this case'}
    assert client.events == []


class DelayedClient(Client):
    async def raise_event(self, identifier, name, payload):
        self.events.append((name, payload))


def fast_confirmation_clock(api, monkeypatch):
    clock = SimpleNamespace(now=0)
    clock.time = lambda: clock.now
    async def sleep(_):
        clock.now += 16
        await asyncio.sleep(0)
    monkeypatch.setattr(api, 'asyncio', SimpleNamespace(to_thread=asyncio.to_thread, wait_for=asyncio.wait_for,
        TimeoutError=asyncio.TimeoutError, sleep=sleep, get_running_loop=lambda: clock))


@pytest.mark.parametrize('action,body,status', [
    ('decision', {'decision': 'approve', 'actor': 'one'}, 'awaiting_review'),
    ('retry', {'actor': 'one'}, 'needs_attention'),
    ('cancel', {'actor': 'one'}, 'awaiting_review'),
])
def test_submitted_command_returns_pending_receipt_when_confirmation_expires(api, monkeypatch, action, body, status):
    record = {'id': 'case', 'status': status, 'revision': 1, 'history': [], 'approvals': []}
    monkeypatch.setattr(api.review_store, 'read_record', lambda _: record)
    fast_confirmation_clock(api, monkeypatch)
    client = DelayedClient(record)
    result = asyncio.run(api.command.build().get_user_function().__wrapped__(request(action, body), client))
    receipt = json.loads(result.get_body())
    assert result.status_code == 202 and receipt['accepted'] is True
    assert receipt['confirmation'] == 'pending'
    assert receipt['command_id'] == client.events[0][1]['command_id']
    assert 'status' not in receipt and record['status'] == status and record['history'] == []
    assert len(client.events) == 1


COMMAND_ID = '5c3239d6-e6d1-43ef-b515-dd97eb3f2ef3'


def test_client_decision_id_survives_reminder_and_completed_replay(api, monkeypatch):
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 1, 'history': [], 'approvals': []}
    monkeypatch.setattr(api.review_store, 'read_record', lambda _: record)
    fast_confirmation_clock(api, monkeypatch)
    delayed = DelayedClient(record)
    endpoint = api.command.build().get_user_function().__wrapped__
    body = {'decision': 'approve', 'actor': 'one', 'command_id': COMMAND_ID}
    first = asyncio.run(endpoint(request(body=body), delayed))
    assert json.loads(first.get_body())['command_id'] == COMMAND_ID
    record['revision'] += 1
    record['history'].append({'event': 'reminder'})
    client = Client(record)
    second = asyncio.run(endpoint(request(body=body), client))
    assert second.status_code == 202
    assert json.loads(second.get_body())['command_id'] == COMMAND_ID
    assert delayed.events == client.events
    record['status'] = 'completed'
    replay = asyncio.run(endpoint(request(body=body), client))
    assert replay.status_code == 202 and json.loads(replay.get_body())['confirmation'] == 'recorded'
    for change in ({'actor': 'two'}, {'decision': 'reject'}, {'corrected_output': {'total': 4}}):
        assert asyncio.run(endpoint(request(body=body | change), client)).status_code == 409
    assert len(client.events) == 1


@pytest.mark.parametrize('bad_id', [123, None, 'invalid', COMMAND_ID.upper()])
def test_invalid_client_decision_id(api, bad_id):
    with pytest.raises(ValueError, match='UUIDv4'):
        api.command_body(request(body={'decision': 'approve', 'command_id': bad_id}), 'decision', 'case')


def test_concurrent_pending_duplicates_keep_the_same_command_id(api, monkeypatch):
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 1, 'history': [], 'approvals': []}
    monkeypatch.setattr(api.review_store, 'read_record', lambda _: record)
    fast_confirmation_clock(api, monkeypatch)
    client = DelayedClient(record)
    endpoint = api.command.build().get_user_function().__wrapped__
    async def submit():
        return await asyncio.gather(endpoint(request(), client), endpoint(request(), client))
    results = asyncio.run(submit())
    receipts = [json.loads(result.get_body()) for result in results]
    assert all(result.status_code == 202 for result in results)
    assert all(receipt['confirmation'] == 'pending' for receipt in receipts)
    assert len({receipt['command_id'] for receipt in receipts}) == 1
    assert len(client.events) == 2 and len({event[1]['command_id'] for event in client.events}) == 1
    assert record['approvals'] == [] and record['history'] == []


def test_failed_event_submission_is_not_accepted(api, monkeypatch):
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 1, 'history': [], 'approvals': []}
    monkeypatch.setattr(api.review_store, 'read_record', lambda _: record)
    class RefusingClient(Client):
        async def raise_event(self, *args):
            raise RuntimeError('submission failed')
    result = asyncio.run(api.command.build().get_user_function().__wrapped__(request(), RefusingClient(record)))
    assert result.status_code == 409
    assert 'accepted' not in json.loads(result.get_body())


def test_confirmation_read_error_keeps_accepted_receipt_without_logging_content(api, monkeypatch, caplog):
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 1, 'history': [], 'approvals': []}
    client = DelayedClient(record)
    def read(_):
        if client.events:
            raise RuntimeError('ZEBRA-content-or-credential')
        return record
    monkeypatch.setattr(api.review_store, 'read_record', read)
    result = asyncio.run(api.command.build().get_user_function().__wrapped__(request(), client))
    receipt = json.loads(result.get_body())
    assert result.status_code == 202 and receipt['confirmation'] == 'pending'
    assert receipt['command_id'] == client.events[0][1]['command_id']
    assert 'case' in caplog.text and receipt['command_id'] in caplog.text
    assert 'ZEBRA' not in caplog.text and all(not record.exc_info for record in caplog.records)


def test_slow_confirmation_read_is_bounded_after_submission(api, monkeypatch):
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 1, 'history': [], 'approvals': []}
    client, timeouts = DelayedClient(record), []
    async def to_thread(fn, identifier):
        if client.events:
            await asyncio.Event().wait()
        return record
    async def bounded_read(awaitable, timeout):
        timeouts.append(timeout)
        return await asyncio.wait_for(awaitable, timeout=.01)
    monkeypatch.setattr(api, 'asyncio', SimpleNamespace(to_thread=to_thread, wait_for=bounded_read,
        TimeoutError=asyncio.TimeoutError, sleep=asyncio.sleep, get_running_loop=asyncio.get_running_loop))
    result = asyncio.run(api.command.build().get_user_function().__wrapped__(request(), client))
    assert result.status_code == 202 and json.loads(result.get_body())['confirmation'] == 'pending'
    assert len(timeouts) == len(client.events) == 1 and 0 < timeouts[0] <= 15


def test_cancel_then_approve_is_refused(api, monkeypatch):
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 1, 'history': []}
    monkeypatch.setattr(api.review_store, 'read_record', lambda identifier: record)
    client = Client(record)
    endpoint = api.command.build().get_user_function().__wrapped__
    assert asyncio.run(endpoint(request('cancel', {'actor': 'operator'}), client)).status_code == 202
    assert asyncio.run(endpoint(request(), client)).status_code == 409
    assert [name for name, _ in client.events] == ['ReviewCancel']


@pytest.mark.parametrize('action,body', [
    ('decision', {'decision': 'approve', 'actor': 'one'}),
    ('decision', {'decision': 'approve', 'actor': 'one', 'command_id': '0b7f2c1e-4d5a-4c3b-9a8e-1f2d3c4b5a69'}),
    ('retry', {'actor': 'operator'}),
    ('cancel', {'actor': 'operator'})])
def test_command_on_an_ended_case_says_the_case_has_ended(api, monkeypatch, action, body):
    record = {'id': 'case', 'status': 'cancelled', 'revision': 3, 'history': [{'event': 'cancelled'}], 'approvals': []}
    monkeypatch.setattr(api.review_store, 'read_record', lambda identifier: record)
    client = Client(record)
    endpoint = api.command.build().get_user_function().__wrapped__
    refused = asyncio.run(endpoint(request(action, body), client))
    assert refused.status_code == 409
    assert json.loads(refused.get_body()) == {
        'status': 'cancelled', 'error': 'This case has ended (cancelled); the command was not applied'}
    assert client.events == []


def test_retry_outside_needs_attention_says_why(api, monkeypatch):
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 1, 'history': []}
    monkeypatch.setattr(api.review_store, 'read_record', lambda identifier: record)
    endpoint = api.command.build().get_user_function().__wrapped__
    refused = asyncio.run(endpoint(request('retry', {'actor': 'operator'}), Client(record)))
    assert refused.status_code == 409
    assert json.loads(refused.get_body())['error'] == 'Retry is available only for a case in needs_attention'


def test_cancel_before_first_review_record_reads_the_instance_snapshot(api, monkeypatch):
    record = {'id': 'case', 'status': 'processing', 'revision': 0, 'history': []}
    client = Client(record)
    monkeypatch.setattr(api.review_store, 'read_record', lambda identifier: record if client.events else None)
    endpoint = api.command.build().get_user_function().__wrapped__
    assert asyncio.run(endpoint(request('cancel', {'actor': 'operator'}), client)).status_code == 202
    assert client.status_options == [{'show_input': True}]
    assert client.record['status'] == 'cancelled'


def test_invalid_model_json_requires_correction(api, monkeypatch):
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 1, 'history': [],
              'reasons': [{'reason': 'invalid_json'}]}
    monkeypatch.setattr(api.review_store, 'read_record', lambda identifier: record)
    client = Client(record)
    assert asyncio.run(api.command.build().get_user_function().__wrapped__(request(), client)).status_code == 400
    assert client.events == []


def test_document_uses_only_record_path(api, monkeypatch):
    record = {'id': 'case', 'container': 'bronze', 'document_name': 'safe/file.pdf', 'source_etag': 'original'}
    monkeypatch.setattr(api.review_store, 'read_record', lambda identifier: record)
    paths, conditions = [], []
    blob = SimpleNamespace(get_blob_properties=lambda: SimpleNamespace(size=3, etag='current',
        content_settings=SimpleNamespace(content_type='application/pdf')),
        download_blob=lambda **kwargs: (conditions.append(kwargs) or SimpleNamespace(readall=lambda: b'PDF')))
    service = SimpleNamespace(get_blob_client=lambda container, path: (paths.append((container, path)) or blob))
    monkeypatch.setattr(api, 'blob_service_client', service)
    result = asyncio.run(api.get_document.build().get_user_function()(request(params={'path': 'private/key', 'container': 'other'})))
    assert result.get_body() == b'PDF'
    assert paths == [('bronze', 'safe/file.pdf')]
    assert conditions[0]['etag'] == 'original'


def test_list_carries_cursor_to_store(api, monkeypatch):
    calls = []
    monkeypatch.setattr(api.review_store, 'list_records', lambda *args: (calls.append(args) or {'items': [], 'next_cursor': 'next'}))
    result = asyncio.run(api.list_reviews.build().get_user_function()(request(params={'limit': '17', 'cursor': 'current'})))
    assert calls == [('awaiting_review', 17, 'current')]
    assert json.loads(result.get_body())['next_cursor'] == 'next'


def test_release_after_lost_acknowledgement_still_has_one_blob(monkeypatch):
    blobs = ModuleType('pipelineUtils.blob_functions')
    blobs.blob_service_client = object()
    monkeypatch.setitem(sys.modules, 'pipelineUtils.blob_functions', blobs)
    monkeypatch.delitem(sys.modules, 'activities.releaseReview', raising=False)
    module = importlib.import_module('activities.releaseReview')
    written, attempts = {}, []
    def get_blob(container, path):
        def upload(body, **kwargs):
            assert kwargs['overwrite']
            written[(container, path)] = (body, kwargs['metadata'])
            attempts.append(path)
            if len(attempts) == 1:
                raise RuntimeError('Acknowledgement was lost after the write')
        return SimpleNamespace(upload_blob=upload)
    payload = {'container': 'gold', 'path': 'a/file.pdf-output.json', 'output': {'total': 3},
               'case_id': 'case', 'released_by': 'person', 'rules_version': 'v1', 'released_at': '2026-01-01T00:00:00Z'}
    service = SimpleNamespace(get_blob_client=get_blob)
    with pytest.raises(RuntimeError, match='Acknowledgement'):
        module.release(payload, service)
    module.release(payload, service)
    assert len(written) == 1
    assert json.loads(written[('gold', payload['path'])][0]) == {'total': 3}


def test_entra_command_ignores_the_body_actor(api, monkeypatch):
    import base64
    monkeypatch.setenv('REVIEW_AUTH_MODE', 'entra')
    monkeypatch.setenv('AZURE_TENANT_ID', 'test-tenant')
    principal = {'auth_typ': 'aad', 'claims': [{'typ': 'oid', 'val': 'signed-object-id'},
        {'typ': 'tid', 'val': 'test-tenant'}, {'typ': 'roles', 'val': 'Review.Approver'}]}
    headers = {'x-ms-client-principal': base64.b64encode(json.dumps(principal).encode()).decode()}
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 1, 'history': [], 'approvals': []}
    monkeypatch.setattr(api.review_store, 'read_record', lambda identifier: record)
    client = Client(record)
    result = asyncio.run(api.command.build().get_user_function().__wrapped__(
        request(body={'decision': 'approve', 'actor': 'forged-name'}, headers=headers), client))
    assert result.status_code == 202
    assert client.events[0][1]['actor'] == 'signed-object-id'


def test_optional_page_on_and_off(api, monkeypatch):
    enabled = False
    monkeypatch.setattr(api, 'Configuration', lambda: SimpleNamespace(read_env_boolean=lambda key: enabled))
    endpoint = api.review_page.build().get_user_function()
    assert asyncio.run(endpoint(request())).status_code == 404
    enabled = True
    result = asyncio.run(endpoint(request()))
    assert result.status_code == 200 and b'<html' in result.get_body()


def test_get_review_returns_null_output_when_silver_was_never_written(api, monkeypatch):
    from azure.core.exceptions import ResourceNotFoundError

    class Missing:
        def download_blob(self, **kwargs):
            raise ResourceNotFoundError('BlobNotFound')

    monkeypatch.setattr(api, 'blob_service_client', SimpleNamespace(get_blob_client=lambda container, path: Missing()))
    record = {'id': 'case', 'status': 'needs_attention', 'failed_step': 'runDocIntel',
              'silver_container': 'silver', 'silver_path': 'a/doc.pdf-output.json', 'history': []}
    monkeypatch.setattr(api.review_store, 'read_record', lambda _: record)
    req = func.HttpRequest(method='GET', url='https://example.invalid/api/reviews/case',
                           route_params={'id': 'case'}, body=b'')
    result = asyncio.run(api.get_review.build().get_user_function()(req))
    assert result.status_code == 200
    body = json.loads(result.get_body())
    assert body['model_output'] is None and body['status'] == 'needs_attention'


class LosingClient(Client):
    """Another command ends the case first; this one never reaches the history."""
    async def raise_event(self, identifier, name, payload):
        self.events.append((name, payload))
        self.record['history'].append({'event': 'cancelled', 'command_id': 'other'})
        self.record['status'] = 'cancelled'


def test_decision_that_loses_to_a_cancel_is_reported_as_not_applied(api, monkeypatch):
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 1, 'history': [], 'approvals': []}
    monkeypatch.setattr(api.review_store, 'read_record', lambda identifier: record)
    client = LosingClient(record)
    result = asyncio.run(api.command.build().get_user_function().__wrapped__(request(), client))
    assert result.status_code == 409
    assert json.loads(result.get_body()) == {
        'status': 'cancelled', 'error': 'This case has ended (cancelled); the command was not applied'}
    assert len(client.events) == 1


def test_case_read_gives_the_fingerprint_of_the_content_on_offer(api, monkeypatch):
    from pipelineUtils.field_diff import content_fingerprint
    monkeypatch.setattr(api, 'blob_service_client', SimpleNamespace(get_blob_client=lambda container, path: SimpleNamespace(
        download_blob=lambda **kwargs: SimpleNamespace(readall=lambda: b'{"total": 1}'))))
    record = {'id': 'case', 'status': 'awaiting_review', 'silver_path': 'a.json', 'history': [],
              'proposed_output': {'total': 2.0}}
    monkeypatch.setattr(api.review_store, 'read_record', lambda _: record)
    req = func.HttpRequest(method='GET', url='https://example.invalid/api/reviews/case',
                           route_params={'id': 'case'}, body=b'')
    body = json.loads(asyncio.run(api.get_review.build().get_user_function()(req)).get_body())
    # A record read back from Cosmos DB can turn 2.0 into 2; the fingerprint is the same.
    assert body['content_fingerprint'] == content_fingerprint({'total': 2})


def test_plain_approval_is_stamped_with_the_content_it_was_accepted_for(api, monkeypatch):
    from pipelineUtils.field_diff import content_fingerprint
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 2, 'history': [], 'approvals': [],
              'proposed_output': {'total': 2}}
    monkeypatch.setattr(api.review_store, 'read_record', lambda _: record)
    endpoint = api.command.build().get_user_function().__wrapped__
    client = Client(record)
    asyncio.run(endpoint(request(), client))
    assert client.events[-1][1]['based_on'] == content_fingerprint({'total': 2})
    # The fingerprint a client read the case with is kept as sent.
    record.update(status='awaiting_review')
    shown = content_fingerprint(None)
    asyncio.run(endpoint(request(body={'decision': 'approve', 'actor': 'two', 'based_on': shown}), client))
    assert client.events[-1][1]['based_on'] == shown
    # A correction proposes content and is not stamped.
    record.update(status='awaiting_review')
    asyncio.run(endpoint(request(body={'decision': 'approve', 'actor': 'three', 'corrected_output': {'total': 3}}), client))
    assert 'based_on' not in client.events[-1][1]
    bad = asyncio.run(endpoint(request(body={'decision': 'approve', 'actor': 'four', 'based_on': 'not-hex'}), client))
    assert bad.status_code == 400


def test_approval_for_changed_content_is_confirmed_as_not_applied(api, monkeypatch):
    record = {'id': 'case', 'status': 'awaiting_review', 'revision': 2, 'history': [], 'approvals': []}
    monkeypatch.setattr(api.review_store, 'read_record', lambda _: record)

    class Changed(Client):
        async def raise_event(self, identifier, name, payload):
            self.events.append((name, payload))
            record['history'].append({'event': 'decision_not_applied', 'command_id': payload['command_id'],
                                      'not_applied': 'content_changed'})
    body = {'decision': 'approve', 'actor': 'two', 'based_on': '0123456789abcdef'}
    result = asyncio.run(api.command.build().get_user_function().__wrapped__(request(body=body), Changed(record)))
    receipt = json.loads(result.get_body())
    assert result.status_code == 202 and receipt['confirmation'] == 'recorded'
    assert receipt['applied'] is False and receipt['not_applied'] == 'content_changed'
