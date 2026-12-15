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
    state = {'running': True}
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
        if not state['running']:
            return SimpleNamespace(status_code=403, json=lambda: {})
        record = {'id': 'case', 'status': 'awaiting_review', 'approvals': [], 'history': [],
                  'content_fingerprint': '0123456789abcdef'}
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
        if words[:2] in (['functionapp', 'stop'], ['functionapp', 'start']):
            assert not submitted, 'the app restarts before the approval is submitted'
            restarts.append(words[1])
            state['running'] = words[1] == 'start'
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
    assert restarts == ['stop', 'start'] and len(submitted) == 1
    assert submitted[0]['based_on'] == '0123456789abcdef'
    assert report['stop_observed_utc']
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


def test_restart_fails_and_starts_the_app_when_the_stop_is_not_observed(monkeypatch, tmp_path):
    monkeypatch.delenv('REVIEW_ACCESS_TOKEN', raising=False)
    args = SimpleNamespace(report=tmp_path / 'restart.json', case='case', check='restart',
                           subscription='test', timeout_seconds=90, resource_group='test', app='test')
    commands, posts = [], []

    def request(method, url, **kwargs):
        posts.extend([url] if method == 'POST' else [])
        return SimpleNamespace(status_code=200, json=lambda: {'id': 'case', 'status': 'awaiting_review'})

    def azure(command, values, words):
        commands.append(words[1])
        return 'test-build'

    client = ReviewClient('https://example.invalid/api', key='test', session=SimpleNamespace(request=request))
    monkeypatch.setattr(smoke, 'clients', lambda args: (client, None))
    monkeypatch.setattr(smoke, 'azure', azure)
    monkeypatch.setattr(smoke, 'STOP_OBSERVATION_SECONDS', 0)
    with pytest.raises(RuntimeError, match='not observed stopping'):
        smoke.run(args)
    assert commands == ['config', 'stop', 'start'] and posts == []
    assert json.loads(args.report.read_text())['state'] == 'incomplete'
