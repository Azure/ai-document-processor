from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
import pytest
from reviewClient import ReviewClient, open_cases
import reviewClient


def test_open_count_follows_every_page_and_deduplicates_transitions(monkeypatch):
    monkeypatch.delenv('REVIEW_ACCESS_TOKEN', raising=False)
    calls = []
    def request(method, url, **kwargs):
        query = parse_qs(urlsplit(url).query)
        calls.append(query)
        status = query['status'][0]
        if status == 'awaiting_review':
            body = {'items': [{'id': 'one', 'status': status}], 'next_cursor': 'next'} if 'cursor' not in query else {
                'items': [{'id': 'two', 'status': status}], 'next_cursor': None}
        elif status == 'processing':
            body = {'items': [{'id': 'one', 'status': status}], 'next_cursor': None}
        else:
            body = {'items': [], 'next_cursor': None}
        return SimpleNamespace(status_code=200, json=lambda: body)
    client = ReviewClient('https://example.invalid/api', key='synthetic', session=SimpleNamespace(request=request))
    assert open_cases(client)['count'] == 2
    assert len(calls) == 4


def test_repeated_cursor_cannot_loop_forever(monkeypatch):
    monkeypatch.delenv('REVIEW_ACCESS_TOKEN', raising=False)
    session = SimpleNamespace(request=lambda *args, **kwargs: SimpleNamespace(status_code=200,
        json=lambda: {'items': [], 'next_cursor': 'same'}))
    client = ReviewClient('https://example.invalid/api', key='synthetic', session=session)
    with pytest.raises(RuntimeError, match='repeated'):
        list(client.records('awaiting_review'))


def test_pending_confirmation_uses_only_get_and_waits_for_its_command(monkeypatch):
    monkeypatch.delenv('REVIEW_ACCESS_TOKEN', raising=False)
    monkeypatch.setattr(reviewClient.time, 'sleep', lambda _: None)
    calls = []
    def request(method, url, **kwargs):
        calls.append((method, url))
        body = {'status': 'processing', 'history': [{'command_id': 'different' if len(calls) == 1 else 'receipt'}]}
        return SimpleNamespace(status_code=200, json=lambda: body)
    client = ReviewClient('https://example.invalid/api', key='synthetic', session=SimpleNamespace(request=request))
    assert client.wait_for_command('case', 'receipt')['history'] == [{'command_id': 'receipt'}]
    assert calls == [('GET', 'https://example.invalid/api/reviews/case')] * 2


def test_pending_confirmation_remains_bounded_without_post_retry(monkeypatch):
    monkeypatch.delenv('REVIEW_ACCESS_TOKEN', raising=False)
    client = ReviewClient('https://example.invalid/api', key='synthetic')
    calls = []
    monkeypatch.setattr(client, 'get', lambda path: (calls.append(path) or {'history': []}))
    client.deadline = 0
    with pytest.raises(TimeoutError, match='do not resend'):
        client.wait_for_command('case', 'receipt')
    assert calls == ['reviews/case']


def test_smoke_retains_pending_receipt_and_confirms_before_a_dependent_check(monkeypatch, tmp_path):
    import json
    import reviewSmokeTest as smoke
    monkeypatch.delenv('REVIEW_ACCESS_TOKEN', raising=False)
    monkeypatch.setattr(reviewClient.time, 'sleep', lambda _: None)
    record = {'id': 'case', 'status': 'awaiting_review', 'history': [], 'silver_path': 'case.json'}
    calls, submitted = [], []
    def request(method, url, **kwargs):
        calls.append((method, url))
        if method == 'POST' and url.endswith('/cancel'):
            submitted.append('cancel')
            body = {'accepted': True, 'confirmation': 'pending', 'command_id': 'receipt'}
            return SimpleNamespace(status_code=202, text=json.dumps(body), json=lambda: body)
        if method == 'POST':
            assert record['history'] == [{'command_id': 'receipt'}]
            return SimpleNamespace(status_code=409, text='{}')
        if submitted:
            record.update(status='cancelled', history=[{'command_id': 'receipt'}])
        return SimpleNamespace(status_code=200, json=lambda: record.copy())
    client = ReviewClient('https://example.invalid/api', key='synthetic', session=SimpleNamespace(request=request))
    storage = SimpleNamespace(get_blob_client=lambda *args: SimpleNamespace(exists=lambda: False))
    monkeypatch.setattr(smoke, 'clients', lambda args: (client, storage))
    monkeypatch.setattr(smoke, 'azure', lambda *args: 'test-build')
    args = SimpleNamespace(report=tmp_path / 'smoke.json', case='case', check='cancel', subscription='test',
        timeout_seconds=30, resource_group='test', app='test', gold_container='gold')
    assert smoke.run(args) == 0
    report = json.loads(args.report.read_text())
    assert json.loads(report['commands'][0]['response_body'])['confirmation'] == 'pending'
    assert report['commands'][0]['state'] == 'confirmation_observed'
    assert [url.rsplit('/', 1)[-1] for method, url in calls if method == 'POST'] == ['cancel', 'decision']
