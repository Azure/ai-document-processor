"""Review API. Decisions are events; the API never writes records."""
import asyncio
import hashlib
import json
import logging
from pathlib import Path, PurePosixPath
import re
from urllib.parse import quote
import azure.functions as func
import azure.durable_functions as df
from azure.core import MatchConditions
from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError
from pipelineUtils import review_store
from pipelineUtils.blob_functions import blob_service_client
from pipelineUtils.field_diff import content_fingerprint
from pipelineUtils.review_auth import authorize, authorize_rules, AuthorizationError, mode
from configuration import Configuration

bp = df.Blueprint()
STATUSES = {'processing', 'awaiting_review', 'needs_attention', 'completed', 'rejected', 'expired', 'cancelled'}
ROUTE_AUTH = func.AuthLevel.ANONYMOUS if mode() == 'entra' else func.AuthLevel.FUNCTION


def response(value, status=200):
    return func.HttpResponse(json.dumps(value), status_code=status, mimetype='application/json')


def identity_or_denial(req, action='read'):
    try:
        return authorize(req, action)
    except AuthorizationError as error:
        return response({'error': str(error)}, error.status)


def case_id(req):
    value = req.route_params.get('id', '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value):
        raise ValueError('Invalid case ID')
    return value


@bp.function_name(name='listReviews')
@bp.route(route='reviews', methods=['GET'], auth_level=ROUTE_AUTH)
async def list_reviews(req: func.HttpRequest):
    identity = identity_or_denial(req)
    if isinstance(identity, func.HttpResponse):
        return identity
    try:
        status = req.params.get('status', 'awaiting_review')
        limit = int(req.params.get('limit', '50'))
        if status not in STATUSES or not 1 <= limit <= 100:
            raise ValueError('Invalid status or limit')
        result = await asyncio.to_thread(review_store.list_records, status, limit, req.params.get('cursor'))
        return response(result)
    except (ValueError, UnicodeError):
        return response({'error': 'Invalid status, limit or cursor'}, 400)


@bp.function_name(name='getReview')
@bp.route(route='reviews/{id}', methods=['GET'], auth_level=ROUTE_AUTH)
async def get_review(req: func.HttpRequest):
    identity = identity_or_denial(req)
    if isinstance(identity, func.HttpResponse):
        return identity
    try:
        identifier = case_id(req)
    except ValueError as error:
        return response({'error': str(error)}, 400)
    record = await asyncio.to_thread(review_store.read_record, identifier)
    if not record:
        return response({'error': 'Review not found'}, 404)
    result = review_store.public_record(record)
    # Send it back as based_on with a plain approval of the content shown here.
    result['content_fingerprint'] = content_fingerprint(record.get('proposed_output'))
    result['model_output'] = None
    if record.get('silver_path'):
        blob = blob_service_client.get_blob_client(record.get('silver_container', 'silver'), record['silver_path'])
        try:
            raw = await asyncio.to_thread(lambda: blob.download_blob().readall())
        except ResourceNotFoundError:
            # A case that failed before writeToBlob has no model output yet.
            return response(result)
        try:
            result['model_output'] = json.loads(raw)
        except (ValueError, UnicodeError):
            result['model_output'] = raw.decode(errors='replace')
    return response(result)


@bp.function_name(name='getReviewDocument')
@bp.route(route='reviews/{id}/document', methods=['GET'], auth_level=ROUTE_AUTH)
async def get_document(req: func.HttpRequest):
    identity = identity_or_denial(req)
    if isinstance(identity, func.HttpResponse):
        return identity
    try:
        identifier = case_id(req)
    except ValueError as error:
        return response({'error': str(error)}, 400)
    record = await asyncio.to_thread(review_store.read_record, identifier)
    if not record:
        return response({'error': 'Review not found'}, 404)
    # The request can select a case, never an arbitrary storage path.
    blob = blob_service_client.get_blob_client(record['container'], record['document_name'])
    properties = await asyncio.to_thread(blob.get_blob_properties)
    if properties.size > 50 * 1024 * 1024:
        return response({'error': 'Document exceeds the 50MB download limit'}, 413)
    try:
        content = await asyncio.to_thread(lambda: blob.download_blob(
            etag=record.get('source_etag') or properties.etag, match_condition=MatchConditions.IfNotModified).readall())
    except ResourceModifiedError:
        return response({'error': 'The source was replaced after this case started'}, 409)
    return func.HttpResponse(content, mimetype=properties.content_settings.content_type or 'application/octet-stream',
        headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(PurePosixPath(record['document_name']).name)})


def command_body(req, action, identifier, identity=None):
    if len(req.get_body()) > 1024 * 1024:
        raise ValueError('Command exceeds 1MB')
    body = req.get_json()
    if not isinstance(body, dict):
        raise ValueError('A JSON object is required')
    actor = identity['actor'] if identity else body.get('actor', 'key-caller')
    if not isinstance(actor, str) or not actor.strip() or len(actor) > 256:
        raise ValueError('A short actor name is required')
    result = {'actor': actor, 'comment': str(body.get('comment', ''))[:2000]}
    if action == 'decision':
        if body.get('decision') not in ('approve', 'reject'):
            raise ValueError('decision must be approve or reject')
        result['decision'] = body['decision']
        if 'corrected_output' in body:
            if not isinstance(body['corrected_output'], (dict, list)):
                raise ValueError('corrected_output must be a JSON object or list')
            result['corrected_output'] = body['corrected_output']
        if 'based_on' in body:
            if not isinstance(body['based_on'], str) or not re.fullmatch(r'[0-9a-f]{16}', body['based_on']):
                raise ValueError('based_on must be the content_fingerprint the case was read with')
            result['based_on'] = body['based_on']
    elif action == 'cancel':
        result['reason'] = str(body.get('reason', 'operator_cancelled'))[:1000]
    canonical = json.dumps([identifier, action, result], sort_keys=True, separators=(',', ':'), allow_nan=False)
    fingerprint = hashlib.sha256(canonical.encode()).hexdigest()
    if 'command_id' in body:
        command_id = body['command_id']
        if action != 'decision' or not isinstance(command_id, str) or not re.fullmatch(
                r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}', command_id):
            raise ValueError('Only decisions accept a command_id, a lowercase UUIDv4')
        result.update(command_id=command_id, command_fingerprint=fingerprint)
    else:
        result['command_id'] = fingerprint
    return result


ENDED = {'completed', 'rejected', 'cancelled', 'expired'}


def ended(record):
    return response({'status': record['status'],
                     'error': f"This case has ended ({record['status']}); the command was not applied"}, 409)


def recorded_receipt(identifier, record, payload):
    for event in (record or {}).get('history', []):
        if event.get('command_id') == payload['command_id']:
            if event.get('command_fingerprint') != payload.get('command_fingerprint'):
                return response({'error': 'Command ID already used for another decision'}, 409)
            receipt = {'id': identifier, 'command_id': payload['command_id'], 'status': record['status'],
                       'accepted': True, 'confirmation': 'recorded'}
            if event.get('not_applied'):
                # Recorded, but the case had already ended or the command could not count.
                receipt.update(applied=False, not_applied=event['not_applied'])
            return response(receipt, 202)
    return None


@bp.function_name(name='reviewCommand')
@bp.route(route='reviews/{id}/{action}', methods=['POST'], auth_level=ROUTE_AUTH)
@bp.durable_client_input(client_name='client')
async def command(req: func.HttpRequest, client):
    action = req.route_params.get('action')
    if action not in ('decision', 'retry', 'cancel'):
        return response({'error': 'Unknown action'}, 404)
    identity = identity_or_denial(req, action)
    if isinstance(identity, func.HttpResponse):
        return identity
    try:
        identifier = case_id(req)
        payload = command_body(req, action, identifier, identity)
    except (ValueError, TypeError) as error:
        return response({'error': str(error)}, 400)
    record = await asyncio.to_thread(review_store.read_record, identifier)
    if action == 'decision':
        if not record:
            return response({'error': 'Review not found'}, 404)
        try:
            authorize_rules(identity, record)
        except AuthorizationError as error:
            return response({'error': str(error)}, error.status)
        if 'command_fingerprint' in payload:
            receipt = recorded_receipt(identifier, record, payload)
            if receipt is not None:
                return receipt
        if record['status'] in ENDED:
            return ended(record)
        if record['status'] != 'awaiting_review':
            return response({'status': record['status'], 'error': 'This case is no longer awaiting review'}, 409)
        if any(x['actor'] == payload['actor'] for x in record.get('approvals', [])):
            return response({'status': record['status'], 'error': 'This identity has already approved this case'}, 409)
        if any(x.get('reason') == 'invalid_json' for x in record.get('reasons', [])) and payload['decision'] == 'approve' and 'corrected_output' not in payload:
            return response({'error': 'Valid corrected_output is required for invalid model JSON'}, 400)
        if 'corrected_output' not in payload and 'based_on' not in payload:
            # Without the caller's own fingerprint, the content on offer now stands for
            # what it was shown; the workflow does not count the approval for other content.
            payload['based_on'] = content_fingerprint(record.get('proposed_output'))
    elif action == 'retry':
        if record and record['status'] in ENDED:
            return ended(record)
        if not record or record['status'] != 'needs_attention':
            return response({'status': record['status'] if record else 'not_found',
                             'error': 'Retry is available only for a case in needs_attention'}, 409)
    elif record and record['status'] in ENDED:
        return ended(record)
    if 'command_fingerprint' not in payload:
        payload['command_id'] = hashlib.sha256((payload['command_id'] + ':' + str(record.get('revision', 0) if record else 0)).encode()).hexdigest()
    state = await client.get_status(identifier, show_input=action == 'cancel' and not record)
    runtime = getattr(getattr(state, 'runtime_status', None), 'name', '').lower()
    if not state or runtime not in ('running', 'pending', 'suspended'):
        return response({'status': record['status'] if record else runtime or 'not_found',
                         'error': 'The case is no longer running; the command was not applied'}, 409)
    if action == 'cancel' and not record:
        original = state.input
        if isinstance(original, str):
            original = json.loads(original)
        if not (original or {}).get('review', {}).get('enabled'):
            return response({'error': 'This instance does not use review control'}, 409)
    try:
        await client.raise_event(identifier, {'decision': 'ReviewDecision', 'retry': 'ReviewRetry', 'cancel': 'ReviewCancel'}[action], payload)
    except Exception:
        return response({'error': 'The instance could not accept the command'}, 409)
    # Submission is accepted, but only the sole writer can confirm the outcome.
    pending = {'id': identifier, 'command_id': payload['command_id'], 'accepted': True,
               'confirmation': 'pending', 'message': 'Command accepted for processing; confirmation pending. Check the case using this command ID; do not resend while pending.'}
    deadline = asyncio.get_running_loop().time() + 15
    while asyncio.get_running_loop().time() < deadline:
        try:
            record = await asyncio.wait_for(asyncio.to_thread(review_store.read_record, identifier),
                                            timeout=max(0, deadline - asyncio.get_running_loop().time()))
        except asyncio.TimeoutError:
            return response(pending, 202)
        except Exception:
            logging.warning('Command confirmation read failed for case %s (command %s)', identifier, payload['command_id'])
            return response(pending, 202)
        receipt = recorded_receipt(identifier, record, payload)
        if receipt is not None:
            return receipt
        if record and record['status'] in ENDED:
            # The closing write is the last record write: a command absent from it never applies.
            return ended(record)
        await asyncio.sleep(min(.2, max(0, deadline - asyncio.get_running_loop().time())))
    return response(pending, 202)


@bp.function_name(name='reviewPage')
@bp.route(route='review', methods=['GET'], auth_level=ROUTE_AUTH)
async def review_page(req: func.HttpRequest):
    if not Configuration().read_env_boolean('REVIEW_PAGE_ENABLED'):
        return response({'error': 'Review page is disabled'}, 404)
    identity = identity_or_denial(req)
    if isinstance(identity, func.HttpResponse):
        return identity
    return func.HttpResponse(Path(__file__).with_name('review_page.html').read_text(encoding='utf-8'),
        mimetype='text/html', headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                                     'Referrer-Policy': 'same-origin', 'X-Frame-Options': 'DENY'})
