import json
import azure.durable_functions as df
from azure.storage.blob import ContentSettings
from pipelineUtils.blob_functions import blob_service_client

bp = df.Blueprint()


def release(payload, service=None):
    service = service or blob_service_client
    blob = service.get_blob_client(payload['container'], payload['path'])
    # Stable path and overwrite make a retry after a lost acknowledgement safe.
    # The container must already exist; missing containers are operational faults.
    blob.upload_blob(json.dumps(payload['output'], ensure_ascii=False), overwrite=True,
        content_settings=ContentSettings(content_type='application/json'), metadata={
            'case_id': payload['case_id'], 'released_by': payload['released_by'],
            'rules_version': payload['rules_version'], 'released_at': payload['released_at']})
    return {'container': payload['container'], 'path': payload['path']}


@bp.function_name(name='releaseReview')
@bp.activity_trigger(input_name='payload')
def run(payload: dict):
    return release(payload)
