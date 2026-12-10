"""Serialize starts for one source path without creating clean-case review records."""
import asyncio
import hashlib
import json
from azure.core.exceptions import HttpResponseError, ResourceExistsError

OPEN = {'Running', 'Pending', 'Suspended', 'ContinuedAsNew'}


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, separators=(',', ':')).encode()).hexdigest()


async def start_case(client, blob, storage):
    if not blob.get('review', {}).get('enabled'):
        return await client.start_new('process_blob', client_input=blob)
    container = blob['container']
    name = blob['name'].removeprefix(container + '/')
    source = storage.get_blob_client(container, name)
    index = storage.get_blob_client('silver', '_review-control/' + digest(container, name) + '.json')
    try:
        await asyncio.to_thread(index.upload_blob, '{}', overwrite=False)
    except ResourceExistsError:
        pass
    lease = None
    for attempt in range(20):
        try:
            lease = await asyncio.to_thread(index.acquire_lease, lease_duration=60)
            break
        except HttpResponseError as error:
            if error.status_code != 409 or attempt == 19:
                raise
            await asyncio.sleep(.25)
    try:
        properties = await asyncio.to_thread(source.get_blob_properties)
        etag = properties.etag
        identifier = digest(container, name, etag)
        previous = json.loads(await asyncio.to_thread(lambda: index.download_blob(lease=lease).readall()))
        if previous.get('case_id') == identifier:
            return identifier
        current = await asyncio.wait_for(client.get_status(identifier), timeout=20)
        if not current:
            older = previous.get('case_id')
            if older and blob['review'].get('rules', {}).get('on_new_version', 'supersede') == 'supersede':
                await asyncio.to_thread(lease.renew)
                state = await asyncio.wait_for(client.get_status(older), timeout=20)
                if state and getattr(state.runtime_status, 'name', '') in OPEN:
                    await asyncio.to_thread(lease.renew)
                    await asyncio.wait_for(client.raise_event(older, 'ReviewCancel', {
                        'actor': 'system', 'reason': 'superseded', 'command_id': digest(older, identifier)}), timeout=20)
            await asyncio.to_thread(lease.renew)
            await asyncio.wait_for(client.start_new('process_blob', instance_id=identifier,
                                   client_input={**blob, 'source_etag': etag,
                                                 'review_version': identifier if previous.get('case_id') else None}), timeout=20)
        await asyncio.to_thread(lease.renew)
        await asyncio.to_thread(index.upload_blob, json.dumps({'case_id': identifier, 'source_etag': etag}),
                                overwrite=True, lease=lease)
        return identifier
    finally:
        if lease:
            await asyncio.to_thread(lease.release)
