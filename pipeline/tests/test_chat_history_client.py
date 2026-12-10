import importlib.util
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from threading import Barrier, Event
from types import ModuleType, SimpleNamespace

import pytest


@pytest.fixture
def history(monkeypatch):
    settings = {'COSMOS_DB_URI': 'https://synthetic.invalid', 'COSMOS_DB_DATABASE_NAME': 'database',
                'COSMOS_DB_CONVERSATION_HISTORY_CONTAINER': 'history'}
    config = SimpleNamespace(credential=object(), get_value=settings.get)
    configuration = ModuleType('configuration')
    configuration.Configuration = lambda: config
    monkeypatch.setitem(sys.modules, 'configuration', configuration)
    monkeypatch.setattr('azure.cosmos.CosmosClient', lambda *args, **kwargs:
                        pytest.fail('Cosmos client must be initialized lazily'))
    spec = importlib.util.spec_from_file_location('chat_history_under_test',
        Path(__file__).resolve().parents[1] / 'pipelineUtils/db.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    written = []
    container = SimpleNamespace(create_item=lambda body: written.append(body) or body)
    database = SimpleNamespace(get_container_client=lambda name: container if name == 'history' else None)
    client = SimpleNamespace(get_database_client=lambda name: database if name == 'database' else None)
    return SimpleNamespace(module=module, config=config, client=client, container=container, written=written)


def test_repeated_messages_reuse_client_and_preserve_history(history, monkeypatch):
    constructions = []

    def construct(url, credential):
        constructions.append((url, credential))
        return history.client

    monkeypatch.setattr(history.module, 'CosmosClient', construct)
    assert constructions == []
    for role in ('system', 'user', 'assistant'):
        usage = {'prompt_tokens': 10, 'completion_tokens': 4, 'total_tokens': 14, 'model': 'synthetic'}
        result = history.module.save_chat_message('case', role, role + ' content', usage if role == 'assistant' else None)
        assert result is history.written[-1]
    assert constructions == [('https://synthetic.invalid', history.config.credential)]
    assert [item['role'] for item in history.written] == ['system', 'user', 'assistant']
    assert all(item['conversationId'] == 'case' and item['content'] == item['role'] + ' content'
               and item['timestamp'].endswith('Z') for item in history.written)
    assert len({item['id'] for item in history.written}) == 3
    assert 'model' not in history.written[0]
    assert {key: history.written[-1][key] for key in ('promptTokens', 'completionTokens', 'totalTokens', 'model')} == {
        'promptTokens': 10, 'completionTokens': 4, 'totalTokens': 14, 'model': 'synthetic'}


@pytest.mark.parametrize('fail_first', [False, True])
def test_concurrent_first_use_serializes_initialization_and_recovers_from_failure(history, monkeypatch, fail_first):
    start = Barrier(8)
    constructing, release = Event(), Event()
    constructions = []
    failure = RuntimeError('synthetic initialization failure')

    def construct(url, credential):
        constructions.append((url, credential))
        if len(constructions) == 1:
            constructing.set()
            assert release.wait(5), 'test did not release constructor'
            if fail_first:
                raise failure
        return history.client

    def save(index):
        start.wait(timeout=5)
        return history.module.save_chat_message(str(index), 'user', 'synthetic')

    monkeypatch.setattr(history.module, 'CosmosClient', construct)
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(save, index) for index in range(8)]
        try:
            assert constructing.wait(5), 'constructor did not start'
        finally:
            release.set()
        errors = []
        for future in futures:
            try:
                future.result(timeout=5)
            except RuntimeError as error:
                errors.append(error)
    assert errors == ([failure] if fail_first else [])
    assert len(constructions) == (2 if fail_first else 1)
    assert len(history.written) == (7 if fail_first else 8)
    history.module.save_chat_message('later', 'assistant', 'synthetic')
    assert len(constructions) == (2 if fail_first else 1)


def test_history_write_failure_still_propagates_without_recreating_client(history, monkeypatch):
    constructions = []
    monkeypatch.setattr(history.module, 'CosmosClient', lambda *args, **kwargs:
                        constructions.append(True) or history.client)
    failure = RuntimeError('synthetic history write failure')

    def fail_write(body):
        raise failure

    monkeypatch.setattr(history.container, 'create_item', fail_write)
    with pytest.raises(RuntimeError) as error:
        history.module.save_chat_message('case', 'assistant', 'synthetic')
    assert error.value is failure
    monkeypatch.setattr(history.container, 'create_item', lambda body: body)
    assert history.module.save_chat_message('case', 'assistant', 'synthetic')['role'] == 'assistant'
    assert len(constructions) == 1
