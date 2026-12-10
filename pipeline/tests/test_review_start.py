import asyncio
import json
from types import SimpleNamespace
from azure.core.exceptions import ResourceExistsError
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
