import json
from types import SimpleNamespace

import pytest
import requests

from reviewClient import ReviewClient
import reviewSmokeTest as smoke


@pytest.mark.parametrize('outcome', ['matched', 'other_comment', 'other_command', 'two_approvals',
                                     'other_case', 'unconfirmed', 'wrong_gold'])
def test_restart_lost_response_uses_only_same_case_reads(monkeypatch, tmp_path, outcome):
    monkeypatch.delenv('REVIEW_ACCESS_TOKEN', raising=False)
    args = SimpleNamespace(report=tmp_path / 'restart.json', case='case', check='restart',
                           subscription='test', timeout_seconds=90, resource_group='test', app='test')
    calls = []
    restarts = []
    submitted = []
    reads_after_submit = []

    def request(method, url, **kwargs):
        calls.append((method, url))
        if method == 'POST':
            submitted.append(kwargs['json'].copy())
            assert len(submitted) == 1
            # Persist the intent before sending, even if the process loses the response.
            assert json.loads(args.report.read_text())['commands'][-1]['state'] == 'submitting'
            raise requests.ReadTimeout('response lost')
        record = {'id': 'case', 'status': 'awaiting_review', 'approvals': [], 'history': []}
        if submitted:
            reads_after_submit.append(url)
            if len(reads_after_submit) == 1:
                raise requests.ReadTimeout('transient GET failure')
            if outcome != 'unconfirmed':
                comment = submitted[0].get('comment')
                approval = {'command_id': 'another' if outcome == 'other_command' else 'receipt'}
                record.update(id='other' if outcome == 'other_case' else 'case', status='completed',
                              approvals=[approval] * (2 if outcome == 'two_approvals' else 1),
                              history=[{'event': 'approved', 'command_id': 'receipt',
                                        'comment': 'unrelated' if outcome == 'other_comment' else comment}],
                              gold_container='gold', gold_path='test.json')
        return SimpleNamespace(status_code=200, json=lambda: record)

    def wait(api):
        if outcome == 'unconfirmed' and len(reads_after_submit) >= 2:
            raise TimeoutError('Review verification deadline elapsed')

    def azure(command, values, words):
        if words[:2] == ['functionapp', 'restart']:
            restarts.append(words)
        return 'test-build'

    client = ReviewClient('https://example.invalid/api', key='test', session=SimpleNamespace(request=request))
    blob = SimpleNamespace(download_blob=lambda: SimpleNamespace(readall=lambda: b'{"amount": 7}'),
                           get_blob_properties=lambda: SimpleNamespace(
                               metadata={'case_id': 'other' if outcome == 'wrong_gold' else 'case'}))
    monkeypatch.setattr(smoke, 'clients', lambda args: (client, SimpleNamespace(get_blob_client=lambda *a: blob)))
    monkeypatch.setattr(smoke, 'azure', azure)
    monkeypatch.setattr(smoke, 'bounded_wait', wait)
    if outcome == 'matched':
        assert smoke.run(args) == 0
    else:
        with pytest.raises((RuntimeError, TimeoutError)):
            smoke.run(args)
    report = json.loads(args.report.read_text())
    entry = report['commands'][-1]
    assert len(restarts) == len(submitted) == 1
    assert [url for method, url in calls if method == 'POST'] == ['https://example.invalid/api/reviews/case/decision']
    assert reads_after_submit == ['https://example.invalid/api/reviews/case'] * 2
    assert entry['transport_error'] == 'ReadTimeout'
    assert 'http_status' not in entry and 'response_body' not in entry
    if outcome == 'matched':
        assert entry['state'] == 'confirmed_from_case_history' and entry['command_id'] == 'receipt'
        assert submitted[0]['comment'] == report['approval_comment'] and report['approval_comment']
        assert report['state'] == 'complete' and report['gold'] == {'amount': 7}
    else:
        assert report['state'] == 'incomplete'
