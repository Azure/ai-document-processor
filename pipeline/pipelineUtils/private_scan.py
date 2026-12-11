"""Discover private Flex uploads with the existing VNet storage connection."""
import asyncio
from datetime import datetime
import json
import time

from azure.core import MatchConditions
from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError

from pipelineUtils.review_start import start_case


def read_checkpoint(blob):
    try:
        download = blob.download_blob()
    except ResourceNotFoundError as exc:
        if exc.error_code != 'BlobNotFound':
            raise
        try:
            blob.upload_blob('{}', overwrite=False)
        except ResourceExistsError:
            pass
        download = blob.download_blob()
    state = json.loads(download.readall())
    return state, download.properties


def list_page(container, cursor):
    pages = container.list_blobs(results_per_page=64).by_page(continuation_token=cursor)
    return list(next(pages, ())), pages.continuation_token


async def scan_bronze(client, storage, snapshot_input):
    bronze = storage.get_container_client('bronze')
    marker = storage.get_blob_client('silver', '_review-control/flex-scan.json')
    deadline = time.monotonic() + 45

    async def start(item):
        source = bronze.get_blob_client(item.name)
        try:
            captured = await asyncio.to_thread(snapshot_input, {
                'container': 'bronze', 'name': 'bronze/' + item.name, 'uri': source.url})
            await start_case(client, captured, storage, deduplicate=True)
        except ResourceNotFoundError as exc:
            # An evaluator or a producer can remove an input after the list call.
            if exc.error_code != 'BlobNotFound' or await asyncio.to_thread(source.exists):
                raise

    while True:
        state, properties = await asyncio.to_thread(read_checkpoint, marker)
        cursor = state.get('cursor')
        # Use the storage service clock. Overlap the exact boundary; the case
        # ID and persisted source ETag make a replay of the boundary harmless.
        started = state.get('started') or properties.last_modified.isoformat()
        since = datetime.fromisoformat(state['since']) if state.get('since') else None
        items, next_cursor = await asyncio.to_thread(list_page, bronze, cursor)
        changed = [item for item in items if since is None or item.last_modified >= since]
        for i in range(0, len(changed), 8):
            results = await asyncio.gather(*(start(item) for item in changed[i:i + 8]), return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException):
                    raise result
        checkpoint = ({'cursor': next_cursor, 'started': started, 'since': state.get('since')}
                      if next_cursor else {'since': started})
        await asyncio.to_thread(marker.upload_blob, json.dumps(checkpoint), overwrite=True,
                                etag=properties.etag, match_condition=MatchConditions.IfNotModified)
        if not next_cursor or time.monotonic() >= deadline:
            return
