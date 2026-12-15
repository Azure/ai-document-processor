import copy
import hashlib
import json
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import Mock
import pytest
from azure.core.exceptions import HttpResponseError, ResourceNotFoundError
import loadTestJournal as recovery
import reviewLoadTest
from reviewLoadTest import COUNT


@pytest.fixture
def journal(tmp_path, monkeypatch):
    run_id = 'load-0123456789ab'
    report = {'schema': 2, 'run_id': run_id, 'count': COUNT,
              'names': recovery.expected_names(run_id, COUNT), 'uploads': {}, 'approvals': {},
              'url': 'https://example.invalid/api', 'storage': 'synthetic', 'function_app': 'synthetic',
              'resource_group': 'synthetic', 'tenant': 'synthetic', 'subscription': 'synthetic'}
    def invoice(folder, index, prefix):
        folder.mkdir(exist_ok=True)
        (folder / f'{prefix}-{index:03d}.pdf').write_bytes(f'original-{index}'.encode())
    monkeypatch.setattr(recovery, 'make_invoice', invoice)
    result = recovery.Journal(tmp_path / 'load.json', report)
    result.save()
    return result


class Blob:
    def __init__(self, outcome=None):
        self.body, self.etag, self.uploads = None, 'original-etag', 0
        self.outcome = outcome

    def upload_blob(self, content, overwrite):
        assert overwrite is False
        self.uploads += 1
        self.body = content.read()
        if self.outcome == 'lost-reply':
            self.outcome = None
            raise TimeoutError('reply lost after commit')
        return {'etag': self.etag}

    def get_blob_properties(self):
        if self.outcome == 'denied-read':
            raise HttpResponseError('NSP InboundDenied')
        if self.body is None:
            raise ResourceNotFoundError('absent')
        return SimpleNamespace(etag=self.etag)

    def download_blob(self, **kwargs):
        assert kwargs['etag'] == self.etag
        return SimpleNamespace(readall=lambda: self.body)


def storage(blob):
    return SimpleNamespace(get_blob_client=lambda container, name: blob)


def test_exact_3000_names_and_target_are_required(journal):
    args = SimpleNamespace(journal=journal.path, url=journal.report['url'], storage='synthetic',
                           app='synthetic', resource_group='synthetic', tenant='synthetic', subscription='synthetic')
    assert len(set(recovery.read_resume(args, COUNT)['names'])) == 3000
    args.app = 'different'
    with pytest.raises(ValueError, match='target differs'):
        recovery.read_resume(args, COUNT)
    args.app = 'synthetic'
    journal.report['names'][0] = 'owner-do-not-touch.pdf'
    journal.save()
    with pytest.raises(ValueError, match='Reserved names changed'):
        recovery.read_resume(args, COUNT)


def test_upload_lost_reply_is_reconciled_without_resubmission(journal):
    name, blob = journal.report['names'][0], Blob('lost-reply')
    with pytest.raises(TimeoutError):
        journal.upload(storage(blob), 1, name)
    original = (journal.path.parent / journal.report['run_id'] / Path(name).name).read_bytes()
    restored = recovery.Journal(journal.path, json.loads(journal.path.read_text()))
    restored.upload(storage(blob), 1, name)
    assert blob.uploads == 1
    assert restored.report['uploads'][name]['etag'] == 'original-etag'
    assert restored.report['uploads'][name]['sha256'] == hashlib.sha256(original).hexdigest()
    assert restored.report['uploads'][name]['case_id'] == recovery.case_id(name, 'original-etag')


def test_denied_reconciliation_is_unknown_and_never_overwrites(journal):
    name, blob = journal.report['names'][0], Blob('lost-reply')
    with pytest.raises(TimeoutError):
        journal.upload(storage(blob), 1, name)
    blob.outcome = 'denied-read'
    with pytest.raises(HttpResponseError):
        journal.upload(storage(blob), 1, name)
    assert blob.uploads == 1
    assert journal.report['uploads'][name]['state'] == 'submitting'


@pytest.mark.parametrize('change', ['bytes', 'etag', 'local', 'removed'])
def test_replaced_or_missing_inputs_refuse_continuation(journal, change):
    name, blob = journal.report['names'][0], Blob()
    journal.upload(storage(blob), 1, name)
    if change == 'bytes':
        blob.body = b'replaced'
    elif change == 'etag':
        blob.etag = 'replacement-etag'
    elif change == 'local':
        (journal.path.parent / journal.report['run_id'] / Path(name).name).write_bytes(b'changed')
    else:
        blob.body = None
    with pytest.raises(ValueError):
        journal.upload(storage(blob), 1, name)
    assert blob.uploads == 1


@pytest.fixture
def waiting_case(journal):
    name = journal.report['names'][0]
    journal.upload(storage(Blob()), 1, name)
    upload = journal.report['uploads'][name]
    return {'id': upload['case_id'], 'document_name': name, 'source_etag': upload['etag'],
            'approvals_required': 1, 'status': 'awaiting_review', 'approvals': [], 'history': []}


@pytest.mark.parametrize('status', [202, 'pending-202', 503])
def test_acknowledged_approval_is_never_repeated(journal, waiting_case, status):
    calls = []
    def request(*args):
        calls.append(args)
        return SimpleNamespace(status_code=202 if status == 'pending-202' else status,
            text=json.dumps({'command_id': args[2]['command_id'], 'accepted': True,
                             'confirmation': 'pending' if status == 'pending-202' else 'recorded'}))
    client = SimpleNamespace(request=request)
    journal.approve(client, waiting_case)
    restored = recovery.Journal(journal.path, json.loads(journal.path.read_text()))
    restored.approve(client, waiting_case)
    assert len(calls) == 1
    assert restored.approval_counts() == {'pending_confirmation_responses': int(status == 'pending-202'),
                                         'http_503_responses': int(status == 503),
                                         'http_response_unknown': 0}
    with pytest.raises(ValueError, match='outside reserved'):
        restored.approve(client, {'id': 'protected-owner-case', 'document_name': 'owner-do-not-touch.pdf'})


@pytest.mark.parametrize('outcome', ['already-recorded', 'never-received', 'late-first-request'])
def test_load_timeout_reconciles_one_decision(journal, waiting_case, outcome):
    calls = []
    case = copy.deepcopy(waiting_case)
    def apply(body):
        case['status'] = 'completed'
        case['approvals'].append({'actor': body['actor'], 'command_id': body['command_id']})
        case['history'].append(dict(event='approved', **body))
        case['released_by'] = 'person'
    def post(method, path, body):
        assert method == 'POST' and path == 'reviews/' + case['id'] + '/decision'
        calls.append(body.copy())
        if len(calls) == 1:
            if outcome == 'already-recorded':
                apply(body)
            raise recovery.requests.ReadTimeout('reply lost')
        assert body == calls[0]
        apply(body)
        return SimpleNamespace(status_code=409 if outcome == 'late-first-request' else 202,
                               text=json.dumps({'command_id': body['command_id']}))
    client = SimpleNamespace(request=post, get=lambda path: case)
    journal.approve(client, waiting_case)
    restored = recovery.Journal(journal.path, json.loads(journal.path.read_text()))
    restored.approve(client, waiting_case)
    assert len(calls) == (1 if outcome == 'already-recorded' else 2)
    assert len(case['approvals']) == 1
    assert restored.report['approvals'][case['id']]['command_id'] == calls[0]['command_id']
    assert restored.recorded_decisions([case]) == 1
    case['history'].append(copy.deepcopy(case['history'][0]))
    with pytest.raises(ValueError, match='one recorded'):
        restored.recorded_decisions([case])


def test_legacy_journal_recovers_original_payload(journal, waiting_case):
    calls = []
    journal.report['approvals'][waiting_case['id']] = {'state': 'submitting', 'utc': recovery.utc()}
    journal.save()
    def request(method, path, body):
        calls.append(body)
        return SimpleNamespace(status_code=202, text='{"command_id":"legacy-id"}')
    restored = recovery.Journal(journal.path, json.loads(journal.path.read_text()))
    restored.approve(SimpleNamespace(request=request, get=lambda path: waiting_case), waiting_case)
    assert calls == [{'decision': 'approve', 'actor': 'synthetic-load-reviewer'}]


@pytest.mark.parametrize('changes', [{'approvals_required': 2}, {'source_etag': 'different'},
                                     {'status': 'cancelled'}, {'status': 'expired'}])
def test_ambiguous_approval_fails_closed_on_changed_case(journal, waiting_case, changes):
    journal.report['approvals'][waiting_case['id']] = {'state': 'submitting'}
    client = SimpleNamespace(get=lambda path: dict(waiting_case, **changes))
    with pytest.raises((ValueError, RuntimeError)):
        journal.approve(client, waiting_case)


def test_failed_reconciliation_read_does_not_submit(journal, waiting_case):
    journal.report['approvals'][waiting_case['id']] = {'state': 'submitting'}
    def read(path):
        raise recovery.requests.ConnectionError('cannot read original case')
    with pytest.raises(recovery.requests.ConnectionError):
        journal.approve(SimpleNamespace(get=read), waiting_case)


@pytest.mark.parametrize('actor', ['synthetic-load-reviewer', 'different-reviewer'])
def test_legacy_approval_already_recorded(journal, waiting_case, actor):
    entry = {'state': 'submitting'}
    journal.report['approvals'][waiting_case['id']] = entry
    waiting_case.update(status='completed', approvals=[{'command_id': 'legacy', 'actor': actor}],
                        history=[{'command_id': 'legacy', 'actor': actor, 'event': 'approved'}])
    client = SimpleNamespace(get=lambda path: waiting_case)
    if actor == 'synthetic-load-reviewer':
        journal.approve(client, waiting_case)
        assert entry['state'] == 'confirmed' and entry['command_id'] == 'legacy'
    else:
        with pytest.raises(RuntimeError, match='cannot be confirmed'):
            journal.approve(client, waiting_case)


def test_second_timeout_leaves_recoverable_journal(journal, waiting_case):
    calls = []
    def request(method, path, body):
        calls.append(body.copy())
        raise TimeoutError('still unknown')
    client = SimpleNamespace(request=request, get=lambda path: waiting_case)
    with pytest.raises(TimeoutError):
        journal.approve(client, waiting_case)
    assert len(calls) == 2 and calls[0] == calls[1]
    entry = json.loads(journal.path.read_text())['approvals'][waiting_case['id']]
    assert entry['state'] == 'submitting' and entry['requested_command_id'] == calls[0]['command_id']


def test_receipt_for_another_command_cannot_pass(journal, waiting_case):
    wrong = SimpleNamespace(status_code=202, text='{"command_id": "other"}')
    with pytest.raises(RuntimeError, match='does not match'):
        journal.approve(SimpleNamespace(request=lambda *args: wrong), waiting_case)
    assert 'http_status' not in journal.report['approvals'][waiting_case['id']]


def test_resume_sends_same_wire_id_after_process_dies(journal, waiting_case):
    ids = []
    def post(*args):
        ids.append(args[2]['command_id'])
        if len(ids) == 1:
            raise SystemExit('interrupted after sending')
        return SimpleNamespace(status_code=202, text=json.dumps({'command_id': ids[-1]}))
    client = SimpleNamespace(request=post, get=lambda _: waiting_case)
    with pytest.raises(SystemExit):
        journal.approve(client, waiting_case)
    restored = recovery.Journal(journal.path, json.loads(journal.path.read_text()))
    restored.approve(client, waiting_case)
    assert ids == [restored.report['approvals'][waiting_case['id']]['requested_command_id']] * 2


def test_case_ids_are_bound_to_original_name_and_etag(journal):
    names = journal.report['names']
    ids = {recovery.case_id(name, f'etag-{index}') for index, name in enumerate(names)}
    assert len(ids) == 3000
    assert recovery.case_id(names[0], 'etag-0') != recovery.case_id(names[0], 'changed')
    snapshot = copy.deepcopy(journal.report)
    with pytest.raises(ValueError, match='outside reserved'):
        journal.upload(storage(Blob()), 1, 'owner-do-not-touch.pdf')
    assert journal.report == snapshot


def test_history_counts_writes_that_never_created_a_review_record(journal):
    observations = {}
    for index, name in enumerate(journal.report['names']):
        identifier = recovery.case_id(name, f'etag-{index}')
        journal.report['uploads'][name] = {'case_id': identifier, 'etag': f'etag-{index}'}
        events = [{'EventType': 'ExecutionStarted'}]
        if index == 0:
            events += [{'EventType': 'TaskFailed', 'FunctionName': 'updateReview'}] * 5
        elif index == 1:
            events += [{'EventType': 'TaskFailed', 'FunctionName': 'callAoai'}]
        events += [{'EventType': 'ExecutionCompleted'}]
        observations[identifier] = {'http_status': 200, 'raw_file': f'{identifier}.json', 'body': {
            'instanceId': identifier, 'runtimeStatus': 'Failed' if index == 0 else 'Completed', 'historyEvents': events,
            'input': json.dumps({'container': 'bronze', 'name': 'bronze/' + name, 'source_etag': f'etag-{index}'})}}
    result = recovery.summarize_histories(journal.report, observations)
    assert result['record_write_failed_attempts'] == 5
    assert result['record_write_affected_cases'] == 1
    assert result['other_failed_activity_attempts_observed'] == 1
    assert len(result['input_history_mapping']) == 3000
    assert len(result['failed_durable_instance_ids']) == 1
    observations.pop(next(iter(observations)))
    incomplete = recovery.summarize_histories(journal.report, observations)
    assert incomplete['record_write_failed_attempts'] is None
    assert incomplete['record_write_affected_cases'] is None
    assert len(incomplete['unresolved_history_names']) == 1


def test_unknown_history_function_or_running_case_does_not_report_zero(journal):
    name = journal.report['names'][0]
    identifier = recovery.case_id(name, 'etag')
    journal.report['uploads'][name] = {'case_id': identifier, 'etag': 'etag'}
    observations = {identifier: {'http_status': 200, 'body': {'instanceId': identifier, 'runtimeStatus': 'Running',
        'historyEvents': [{'EventType': 'ExecutionStarted'}, {'EventType': 'TaskFailed'}]}}}
    result = recovery.summarize_histories(journal.report, observations)
    assert result['record_write_failed_attempts'] is None
    assert len(result['unresolved_history_names']) == 3000

@pytest.mark.parametrize("final_state", ["awaiting_review", "cancelled"])
def test_until_waiting_stops_before_approval(tmp_path, monkeypatch, final_state):
    args = SimpleNamespace(journal=tmp_path / "load.json", until_waiting=True, workers=1,
                           timeout_seconds=60, storage="data", url="https://unit.invalid/api",
                           app="app", resource_group="group", subscription="sub", tenant="tenant")
    store = Mock()
    store.get_blob_client.return_value.download_blob.return_value.readall.return_value = (
        b"review: {mode: always, approvals_required: 1}")
    api = SimpleNamespace(deadline=reviewLoadTest.time.monotonic() + 60, session=Mock())
    monkeypatch.setattr(reviewLoadTest, "COUNT", 2)
    monkeypatch.setattr(reviewLoadTest, "clients", lambda args: (api, store))
    monkeypatch.setattr(reviewLoadTest, "azure", lambda *args: [
        {"name": "BUILD_COMMIT", "value": "abc"},
        {"name": "HUMAN_REVIEW_ENABLED", "value": "true"}])
    records = []
    def upload(journal, storage, index, name):
        identifier = recovery.case_id(name, str(index))
        journal.report["uploads"][name] = {"etag": str(index), "case_id": identifier}
        records.append({"id": identifier, "document_name": name, "status": "awaiting_review"})
    monkeypatch.setattr(recovery.Journal, "upload", upload)
    def listing(api, prefix):
        if "case_ids" in json.loads(args.journal.read_text()):
            return [dict(record, status=final_state) for record in records]
        return records
    monkeypatch.setattr(reviewLoadTest, "run_records", listing)
    if final_state == "awaiting_review":
        assert reviewLoadTest.run(args) == 0
        assert json.loads(args.journal.read_text())["state"] == "awaiting_approvals"
    else:
        with pytest.raises(RuntimeError, match="Waiting checkpoint"):
            reviewLoadTest.run(args)
    saved = json.loads(args.journal.read_text())
    assert len(saved["case_ids"]) == 2 and saved["approvals"] == {}
    assert "approval_started_utc" not in saved and "gold_count" not in saved


def test_acknowledged_upload_reads_original_without_rewriting_journal(journal, monkeypatch):
    name, blob = journal.report['names'][0], Blob()
    journal.upload(storage(blob), 1, name)
    original = journal.path.read_bytes()
    monkeypatch.setattr(journal, 'save', Mock(side_effect=AssertionError('unchanged upload was saved')))
    journal.upload(storage(blob), 1, name)
    assert journal.path.read_bytes() == original and blob.uploads == 1
    receipts = [json.loads(path.read_text()) for path in journal.raw.glob('*.json')]
    assert any(r['action'] == 'upload-readback' and r['etag'] == blob.etag for r in receipts)


@pytest.mark.parametrize('persistent', [False, True])
def test_windows_sharing_error_preserves_approval_intent(journal, waiting_case, monkeypatch, persistent):
    replace = Path.replace
    previous = journal.path.read_bytes()
    attempts = 0

    def temporarily_locked(path, target):
        nonlocal attempts
        attempts += 1
        if persistent or attempts == 1:
            assert target.read_bytes() == previous
            error = PermissionError('sharing conflict')
            error.winerror = 5
            raise error
        return replace(path, target)

    monkeypatch.setattr(Path, 'replace', temporarily_locked)
    monkeypatch.setattr('reviewTestSupport.time.sleep', lambda seconds: None)
    identifier = waiting_case['id']

    def submit(method, path, body):
        saved = json.loads(journal.path.read_text())['approvals'][identifier]
        assert saved['requested_command_id'] == body['command_id']
        return SimpleNamespace(status_code=202, text=json.dumps({'command_id': body['command_id']}))

    client = SimpleNamespace(request=Mock(side_effect=submit))
    if persistent:
        with pytest.raises(PermissionError):
            journal.approve(client, waiting_case)
        client.request.assert_not_called()
        assert journal.path.read_bytes() == previous and identifier not in journal.report['approvals']
        monkeypatch.setattr(Path, 'replace', replace)
    journal.approve(client, waiting_case)
    assert attempts >= 2
    client.request.assert_called_once()


def load_args(tmp_path, **extra):
    return SimpleNamespace(journal=tmp_path / "load.json", until_waiting=True, workers=1,
                           timeout_seconds=60, storage="data", url="https://unit.invalid/api",
                           app="app", resource_group="group", subscription="sub", tenant="tenant", **extra)


def test_count_option_sets_the_reserved_documents_and_resume_reads_it(tmp_path, monkeypatch):
    args = load_args(tmp_path, count=2)
    store = Mock()
    store.get_blob_client.return_value.download_blob.return_value.readall.return_value = (
        b"review: {mode: always, approvals_required: 1}")
    api = SimpleNamespace(deadline=reviewLoadTest.time.monotonic() + 60, session=Mock())
    monkeypatch.setattr(reviewLoadTest, "clients", lambda args: (api, store))
    monkeypatch.setattr(reviewLoadTest, "azure", lambda *args: [
        {"name": "BUILD_COMMIT", "value": "abc"}, {"name": "HUMAN_REVIEW_ENABLED", "value": "true"}])
    records = []
    def upload(journal, storage, index, name):
        identifier = recovery.case_id(name, str(index))
        journal.report["uploads"][name] = {"etag": str(index), "case_id": identifier}
        records.append({"id": identifier, "document_name": name, "status": "awaiting_review"})
    monkeypatch.setattr(recovery.Journal, "upload", upload)
    monkeypatch.setattr(reviewLoadTest, "run_records", lambda api, prefix: records)
    assert reviewLoadTest.run(args) == 0
    saved = json.loads(args.journal.read_text())
    assert saved["count"] == 2 and len(saved["names"]) == 2 and len(saved["case_ids"]) == 2
    resumed = load_args(tmp_path, count=None, resume=True)
    assert reviewLoadTest.run(resumed) == 0, 'resume without --count uses the journal count'
    with pytest.raises(ValueError, match='count cannot be resumed'):
        reviewLoadTest.run(load_args(tmp_path, count=3, resume=True))


def test_resumed_run_that_completes_moves_the_interrupted_error(tmp_path, monkeypatch):
    store = Mock()
    store.get_blob_client.return_value.download_blob.return_value.readall.return_value = (
        b"review: {mode: always, approvals_required: 1}")
    api = SimpleNamespace(deadline=reviewLoadTest.time.monotonic() + 60, session=Mock())
    monkeypatch.setattr(reviewLoadTest, "clients", lambda args: (api, store))
    monkeypatch.setattr(reviewLoadTest, "azure", lambda *args: [
        {"name": "BUILD_COMMIT", "value": "abc"}, {"name": "HUMAN_REVIEW_ENABLED", "value": "true"}])
    records = []
    def upload(journal, storage, index, name):
        identifier = recovery.case_id(name, str(index))
        journal.report["uploads"][name] = {"etag": str(index), "case_id": identifier}
        if all(record["id"] != identifier for record in records):
            records.append({"id": identifier, "document_name": name, "status": "awaiting_review"})
    monkeypatch.setattr(recovery.Journal, "upload", upload)
    monkeypatch.setattr(reviewLoadTest, "run_records", lambda api, prefix: records)
    assert reviewLoadTest.run(load_args(tmp_path, count=2)) == 0
    interrupted = json.loads((tmp_path / "load.json").read_text())
    interrupted.update(state="incomplete", error="TimeoutError: Approval segment deadline elapsed",
                       errors=[{"utc": "t", "error": "TimeoutError: Approval segment deadline elapsed"}])
    (tmp_path / "load.json").write_text(json.dumps(interrupted))

    def approve(journal, client, record):
        record["status"] = "completed"
    monkeypatch.setattr(recovery.Journal, "approve", approve)
    monkeypatch.setattr(reviewLoadTest, "ReviewClient", lambda url, remaining: SimpleNamespace(session=Mock()))
    monkeypatch.setattr(recovery.Journal, "recorded_decisions", lambda journal, completed: len(completed))
    store.get_container_client.return_value.list_blobs.return_value = [
        SimpleNamespace(name=record["document_name"], metadata={"case_id": record["id"]}, etag="e")
        for record in records]
    resumed = load_args(tmp_path, count=None, resume=True)
    resumed.until_waiting = False
    assert reviewLoadTest.run(resumed) == 0
    saved = json.loads((tmp_path / "load.json").read_text())
    assert saved["state"] == "complete" and "error" not in saved
    assert saved["previous_error"] == "TimeoutError: Approval segment deadline elapsed"
    assert len(saved["errors"]) == 1


@pytest.mark.parametrize("count", [0, -1, reviewLoadTest.MAX_COUNT + 1])
def test_count_option_is_bounded(tmp_path, count):
    with pytest.raises(ValueError, match='Document count'):
        reviewLoadTest.run(load_args(tmp_path, count=count))
    assert not (tmp_path / "load.json").exists()


def test_reconcile_histories_records_counts_in_the_journal(tmp_path, capsys):
    run_id = 'load-0123456789ab'
    names = recovery.expected_names(run_id, 2)
    uploads = {name: {'etag': f'etag-{index}', 'case_id': recovery.case_id(name, f'etag-{index}')}
               for index, name in enumerate(names)}
    report = {'schema': 2, 'run_id': run_id, 'count': 2, 'names': names, 'uploads': uploads,
              'url': 'https://unit.invalid/api', 'function_app': 'app', 'resource_group': 'group', 'subscription': 'sub'}
    args = load_args(tmp_path, reconcile_histories=True)
    args.journal.write_text(json.dumps(report))

    def read(identifier):
        name, upload = next((n, u) for n, u in uploads.items() if u['case_id'] == identifier)
        events = [{'EventType': 'ExecutionStarted'}, {'EventType': 'ExecutionCompleted'}]
        if name == names[0]:
            events.insert(1, {'EventType': 'TaskFailed', 'FunctionName': 'updateReview'})
        return 200, {'instanceId': identifier, 'runtimeStatus': 'Completed', 'historyEvents': events,
                     'input': {'container': 'bronze', 'name': name, 'source_etag': upload['etag']}}

    assert reviewLoadTest.reconcile_histories(args, read) == 0
    saved = json.loads(args.journal.read_text())
    assert saved['record_write_failed_attempts'] == 1 and saved['record_write_affected_cases'] == 1
    assert saved['history_reconciliation']['unresolved_history_names'] == []
    assert len(list((tmp_path / 'load-histories').glob('*.json'))) == 2
    assert reviewLoadTest.reconcile_histories(args, lambda identifier: (404, {})) == 1
    assert json.loads(args.journal.read_text())['record_write_failed_attempts'] is None
    args.app = 'other'
    with pytest.raises(ValueError, match='function_app'):
        reviewLoadTest.reconcile_histories(args, read)
