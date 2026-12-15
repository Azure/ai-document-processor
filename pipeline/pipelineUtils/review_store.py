"""Cosmos review records with continuation paging and revision-safe writes."""
import base64
from functools import lru_cache
from azure.core import MatchConditions
from azure.cosmos import CosmosClient, exceptions
from configuration import Configuration
from pipelineUtils.review_flow import safe_error


@lru_cache(maxsize=1)
def container():
    config = Configuration()
    client = CosmosClient(config.get_value('COSMOS_DB_URI'), credential=config.credential)
    return client.get_database_client(config.get_value('COSMOS_DB_DATABASE_NAME')).get_container_client(
        config.get_value('COSMOS_DB_REVIEWS_CONTAINER', 'reviews'))


def read_record(case_id):
    try:
        return container().read_item(item=case_id, partition_key=case_id)
    except exceptions.CosmosResourceNotFoundError:
        return None


def write_record(record):
    """Only the updateReview activity calls this function in production."""
    for _ in range(4):
        existing = read_record(record['id'])
        if existing and existing.get('revision', 0) >= record['revision']:
            return {'id': existing['id'], 'revision': existing['revision'], 'status': existing['status']}
        try:
            if existing:
                saved = container().replace_item(item=record['id'], body=record,
                    etag=existing['_etag'], match_condition=MatchConditions.IfNotModified)
            else:
                saved = container().create_item(body=record)
            return {'id': saved['id'], 'revision': saved['revision'], 'status': saved['status']}
        except (exceptions.CosmosResourceExistsError, exceptions.CosmosAccessConditionFailedError):
            continue
    raise RuntimeError('Review record changed concurrently; retry the activity')


def public_record(record):
    result = {key: value for key, value in record.items() if not key.startswith('_')}
    if isinstance(result.get('failure'), dict) and result['failure'].get('error'):
        # Records written before failures were summarized can hold a full traceback.
        result['failure'] = {**result['failure'], 'error': safe_error(result['failure']['error'])}
    return result


def list_records(status='awaiting_review', limit=50, cursor=None):
    token = None
    if cursor:
        if len(cursor) > 65536:
            raise ValueError('Cursor is too long')
        token = base64.urlsafe_b64decode(cursor.encode()).decode()
    query = container().query_items(
        # Python continuation tokens require a streamable cross-partition query.
        # ORDER BY does not support resumable tokens in this SDK.
        query='SELECT * FROM c WHERE c.status = @status',
        parameters=[{'name': '@status', 'value': status}], enable_cross_partition_query=True,
        max_item_count=limit)
    iterator = query.by_page(continuation_token=token)
    try:
        page = list(next(iterator))
    except StopIteration:
        page = []
    except exceptions.CosmosHttpResponseError as error:
        if cursor and error.status_code == 400 and 'invalid continuation token' in str(error).lower():
            raise ValueError('Invalid cursor') from error
        raise
    # The query owns these headers. The iterator can see another request's item ETag.
    following = query.get_response_headers().get('x-ms-continuation')
    return {'items': [public_record(item) for item in page],
            'next_cursor': base64.urlsafe_b64encode(following.encode()).decode() if following else None}
