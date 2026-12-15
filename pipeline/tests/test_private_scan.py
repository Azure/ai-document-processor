import asyncio
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest
from azure.core import MatchConditions

from pipelineUtils import private_scan


class Checkpoint:
    def __init__(self, now):
        self.body = '{}'
        self.version = 1
        self.updated = now

    def download_blob(self):
        data = self.body.encode()
        return SimpleNamespace(readall=lambda: data, properties=SimpleNamespace(
            etag=str(self.version), last_modified=self.updated))

    def upload_blob(self, body, *, overwrite, etag, match_condition):
        assert overwrite and match_condition == MatchConditions.IfNotModified
        assert etag == str(self.version)
        self.body = body
        self.version += 1
        self.updated += timedelta(seconds=1)


def test_scan_checkpoints_complete_pages_and_recovers_after_restart(monkeypatch):
    initial = datetime(2026, 1, 1, tzinfo=timezone.utc)
    marker = Checkpoint(initial)
    bronze = SimpleNamespace(get_blob_client=lambda name: SimpleNamespace(url='https://test.invalid/' + name))
    storage = SimpleNamespace(get_container_client=lambda container: bronze,
                              get_blob_client=lambda container, name: marker)
    scan_inputs = []
    pages = {
        None: ([SimpleNamespace(name='first.pdf', last_modified=initial - timedelta(days=1))], 'next'),
        'next': ([SimpleNamespace(name='second.pdf', last_modified=initial - timedelta(days=1))], None)}
    def list_page(container, cursor):
        scan_inputs.append(cursor)
        return pages[cursor]

    monkeypatch.setattr(private_scan, 'list_page', list_page)
    starts = []
    async def start(client, blob, store, *, deduplicate):
        assert deduplicate and store is storage
        starts.append(blob['name'])
        if starts == ['bronze/first.pdf', 'bronze/second.pdf']:
            raise TimeoutError('injected before durable acknowledgement')
    monkeypatch.setattr(private_scan, 'start_case', start)
    def run():
        asyncio.run(private_scan.scan_bronze(None, storage, lambda blob: blob))
    with pytest.raises(TimeoutError):
        run()
    assert json.loads(marker.body) == {'since': None, 'started': initial.isoformat(), 'cursor': 'next'}
    run()
    assert scan_inputs == [None, 'next', 'next']
    assert json.loads(marker.body) == {'since': initial.isoformat()}
    # Updated after its page had been scanned, plus an upload at the exact boundary.
    pages[None][0][0].last_modified = initial + timedelta(seconds=1)
    pages[None][0].append(SimpleNamespace(name='boundary.pdf', last_modified=initial))
    starts.clear()
    run()
    assert set(starts) == {'bronze/first.pdf', 'bronze/boundary.pdf'}
