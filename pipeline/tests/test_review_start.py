import asyncio
import json
from types import SimpleNamespace
from threading import Lock
from azure.core.exceptions import HttpResponseError, ResourceExistsError
from pipelineUtils.review_start import start_case


class Storage:
    def __init__(self):
        self.etag = 'version-1'
        self.index = None
        self.released = 0
    def get_blob_client(self, container, name):
        if container == 'bronze':
            return SimpleNamespace(get_blob_properties=lambda: SimpleNamespace(etag=self.etag))
        assert container == 'silver' and name.startswith('_review-control/')
        def upload(value, overwrite=False, **kwargs):
            if self.index is not None and not overwrite:
                raise ResourceExistsError('exists')
            self.index = value
        def release():
            self.released += 1
        return SimpleNamespace(upload_blob=upload,
            acquire_lease=lambda **kwargs: SimpleNamespace(renew=lambda: None, release=release),
            download_blob=lambda **kwargs: SimpleNamespace(readall=lambda: self.index.encode()))


class Client:
    def __init__(self):
        self.instances, self.starts, self.events = {}, [], []
        self.lose_ack = False
    async def get_status(self, identifier):
        return self.instances.get(identifier)
    async def start_new(self, name, instance_id=None, client_input=None):
        identifier = instance_id or 'random-id'
        self.instances[identifier] = SimpleNamespace(runtime_status=SimpleNamespace(name='Running'))
        self.starts.append((identifier, client_input))
        if self.lose_ack:
            self.lose_ack = False
            raise TimeoutError('Acknowledgement lost after start')
        return identifier
    async def raise_event(self, identifier, name, payload):
        self.events.append((identifier, name, payload))


def blob(policy='supersede'):
    return {'name': 'bronze/file.pdf', 'container': 'bronze', 'review': {
        'enabled': True, 'rules': {'on_new_version': policy}}}


def test_duplicate_event_has_one_case_and_no_second_start():
    storage, client = Storage(), Client()
    first = asyncio.run(start_case(client, blob(), storage))
    assert asyncio.run(start_case(client, blob(), storage)) == first
    assert len(client.starts) == 1 and storage.released == 2


def test_changed_version_supersedes_and_keeps_distinct_output_version():
    storage, client = Storage(), Client()
    first = asyncio.run(start_case(client, blob(), storage))
    storage.etag = 'version-2'
    second = asyncio.run(start_case(client, blob(), storage))
    assert first != second
    assert client.events[0][0:2] == (first, 'ReviewCancel')
    assert client.events[0][2]['reason'] == 'superseded'
    assert client.starts[1][1]['review_version'] == second
    assert client.starts[0][1]['review_version'] is None


def test_lost_start_ack_is_reconciled_without_restarting_instance():
    import pytest
    storage, client = Storage(), Client()
    client.lose_ack = True
    with pytest.raises(TimeoutError):
        asyncio.run(start_case(client, blob(), storage))
    result = asyncio.run(start_case(client, blob(), storage))
    assert len(client.starts) == 1
    assert json.loads(storage.index)['case_id'] == result


def test_keep_both_and_review_off_preserve_their_contracts():
    storage, client = Storage(), Client()
    asyncio.run(start_case(client, blob('keep_both'), storage))
    storage.etag = 'version-2'
    asyncio.run(start_case(client, blob('keep_both'), storage))
    assert client.events == []
    assert asyncio.run(start_case(client, {'review': {'enabled': False}}, None)) == 'random-id'


class EvaluationInput:
    def __init__(self):
        self.lock = Lock()
        self.etag = 'eval-input-v1'

    def get_blob_client(self, container, name):
        assert container == 'bronze' and name == '_eval/run/invoice.pdf'
        return self

    def get_blob_properties(self):
        return SimpleNamespace(etag=self.etag)

    def acquire_lease(self, lease_duration):
        assert lease_duration == 60
        if not self.lock.acquire(blocking=False):
            error = HttpResponseError('Already leased')
            error.status_code = 409
            raise error
        return SimpleNamespace(renew=lambda: None, release=self.lock.release)


def test_evaluation_deduplicates_concurrent_and_late_delivery_for_each_version():
    class SlowClient(Client):
        async def start_new(self, *args, **kwargs):
            await asyncio.sleep(.03)
            return await super().start_new(*args, **kwargs)

    storage, client = EvaluationInput(), SlowClient()
    item = {'name': 'bronze/_eval/run/invoice.pdf', 'container': 'bronze',
            'review': {'evaluation': True, 'enabled': False}}

    async def deliver():
        return await asyncio.gather(start_case(client, item, storage), start_case(client, item, storage))

    first, duplicate = asyncio.run(deliver())
    assert first == duplicate and client.starts == [(first, item)]
    client.instances[first].runtime_status.name = 'Completed'
    assert asyncio.run(start_case(client, item, storage)) == first
    assert len(client.starts) == 1 and not storage.lock.locked()
    storage.etag = 'eval-input-v2'
    replacement = asyncio.run(start_case(client, item, storage))
    assert replacement != first and len(client.starts) == 2


def test_evaluation_recovers_a_lost_start_receipt_without_another_execution():
    import pytest
    storage, client = EvaluationInput(), Client()
    item = {'name': '_eval/run/invoice.pdf', 'container': 'bronze',
            'review': {'evaluation': True, 'enabled': False}}
    client.lose_ack = True
    with pytest.raises(TimeoutError):
        asyncio.run(start_case(client, item, storage))
    assert not storage.lock.locked()
    assert asyncio.run(start_case(client, item, storage)) == client.starts[0][0]
    assert len(client.starts) == 1

def test_private_timer_idempotent_even_with_review_disabled():
    storage, client = Storage(), Client()
    source = {'container': 'bronze', 'name': 'bronze/file.pdf', 'review': {'enabled': False}}
    first = asyncio.run(start_case(client, source, storage, deduplicate=True))
    assert asyncio.run(start_case(client, source, storage, deduplicate=True)) == first
    storage.etag = 'replacement'
    second = asyncio.run(start_case(client, source, storage, deduplicate=True))
    assert second != first
    assert len(client.starts) == 2 and client.events == []
    assert client.starts[-1][1]['review_version'] is None
