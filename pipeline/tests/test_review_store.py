import base64
from types import SimpleNamespace
import pytest
from azure.core import MatchConditions
from azure.cosmos import exceptions
from pipelineUtils import review_store as store


def test_review_system_of_record_write_failure_remains_mandatory(monkeypatch):
    failure = RuntimeError('Review write failed')
    def create(**kwargs):
        raise failure
    monkeypatch.setattr(store, 'read_record', lambda _: None)
    monkeypatch.setattr(store, 'container', lambda: SimpleNamespace(create_item=create))
    with pytest.raises(RuntimeError) as caught:
        store.write_record({'id': 'case', 'revision': 1})
    assert caught.value is failure


def test_write_replay_does_not_overwrite_newer_revision(monkeypatch):
    monkeypatch.setattr(store, 'read_record', lambda _: {'id': 'case', 'revision': 4, 'status': 'completed'})
    monkeypatch.setattr(store, 'container', lambda: (_ for _ in ()).throw(AssertionError('unexpected write')))
    assert store.write_record({'id': 'case', 'revision': 3})['status'] == 'completed'


def test_conditional_write_reconciles_conflict(monkeypatch):
    current = {'id': 'case', 'revision': 1, 'status': 'awaiting_review', '_etag': 'etag-one'}
    attempts = []
    def replace(**kwargs):
        attempts.append(kwargs)
        if len(attempts) == 1:
            current['_etag'] = 'etag-two'
            raise exceptions.CosmosAccessConditionFailedError(status_code=412)
        return kwargs['body']
    monkeypatch.setattr(store, 'read_record', lambda _: current.copy())
    monkeypatch.setattr(store, 'container', lambda: SimpleNamespace(replace_item=replace))
    assert store.write_record({'id': 'case', 'revision': 2, 'status': 'completed'})['revision'] == 2
    assert [x['etag'] for x in attempts] == ['etag-one', 'etag-two']
    assert all(x['match_condition'] == MatchConditions.IfNotModified for x in attempts)


def test_continuation_token_and_page_size_are_preserved(monkeypatch):
    calls = []
    class Pages:
        continuation_token = 'next-token'
        def __next__(self):
            return iter([{'id': 'second-page', '_etag': 'private'}])
    class Query:
        def by_page(self, continuation_token):
            assert continuation_token == 'current-token'
            return Pages()
    def query(**kwargs):
        calls.append(kwargs)
        return Query()
    monkeypatch.setattr(store, 'container', lambda: SimpleNamespace(query_items=query))
    cursor = base64.urlsafe_b64encode(b'current-token').decode()
    result = store.list_records('awaiting_review', 17, cursor)
    assert result['items'] == [{'id': 'second-page'}]
    assert base64.urlsafe_b64decode(result['next_cursor']) == b'next-token'
    assert calls[0]['max_item_count'] == 17
    assert 'ORDER BY' not in calls[0]['query']
    assert calls[0]['parameters'] == [{'name': '@status', 'value': 'awaiting_review'}]
