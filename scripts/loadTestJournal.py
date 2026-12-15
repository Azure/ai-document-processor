"""Reconcile one reserved load run without overwriting inputs or repeating decisions."""
from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import threading
import uuid

import requests
from azure.core import MatchConditions
from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError
from makeSampleInvoices import make_invoice
from reviewTestSupport import save, utc


@contextmanager
def exclusive(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + '.lock').open('a+b') as handle:
        if os.fstat(handle.fileno()).st_size == 0:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def expected_names(run_id, count):
    if not run_id.startswith('load-') or len(run_id) != 17 or any(c not in '0123456789abcdef' for c in run_id[5:]):
        raise ValueError('Invalid reserved load prefix')
    return [f'{run_id}/{run_id}-{index:03d}.pdf' for index in range(1, count + 1)]


def read_resume(args, count):
    report = json.loads(args.journal.read_text(encoding='utf-8'))
    if report.get('schema') != 2 or report.get('count') != count:
        raise ValueError('Journal schema/count cannot be resumed automatically')
    if report.get('names') != expected_names(report['run_id'], count):
        raise ValueError('Reserved names changed; refusing continuation')
    for key, value in {'url': args.url, 'storage': args.storage, 'function_app': args.app,
                       'resource_group': args.resource_group, 'tenant': args.tenant,
                       'subscription': args.subscription}.items():
        if report.get(key) != value:
            raise ValueError('Continuation target differs: ' + key)
    if set(report.get('uploads', {})) - set(report['names']):
        raise ValueError('Journal contains an unreserved upload')
    return report


def case_id(name, etag):
    return hashlib.sha256(json.dumps(('bronze', name, etag), separators=(',', ':')).encode()).hexdigest()


def elapsed(start):
    return (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(start)).total_seconds()


class Journal:
    def __init__(self, path, report):
        self.path, self.report = path, report
        self.lock = threading.RLock()
        self.raw = path.parent / (report['run_id'] + '-receipts')
        self.raw.mkdir(exist_ok=True)

    def save(self):
        with self.lock:
            save(self.path, self.report)

    def receipt(self, action, **data):
        path = self.raw / (uuid.uuid4().hex + '.json')
        with path.open('x', encoding='utf-8') as handle:
            json.dump({'utc': utc(), 'action': action, **data}, handle, indent=2, default=str)
        return str(path)

    def error(self, action, error, **data):
        response = getattr(error, 'response', None)
        detail = {'error': type(error).__name__ + ': ' + str(error)}
        if response is not None:
            detail.update(http_status=response.status_code, headers=dict(response.headers), body=response.text())
        return self.receipt(action, **data, **detail)

    def upload(self, storage, index, name):
        if name not in self.report['names']:
            raise ValueError('Upload outside reserved names')
        local = self.path.parent / self.report['run_id']
        source = local / Path(name).name
        entry = self.report['uploads'].get(name)
        if entry is None:
            if not source.exists():
                make_invoice(local, index, self.report['run_id'])
            entry = {'state': 'prepared', 'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}
            self.report['uploads'][name] = entry
            self.save()
        if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != entry['sha256']:
            raise ValueError('Original load input missing or changed: ' + name)
        blob = storage.get_blob_client('bronze', name)

        def reconcile():
            properties = blob.get_blob_properties()
            body = blob.download_blob(etag=properties.etag, match_condition=MatchConditions.IfNotModified).readall()
            observed_hash = hashlib.sha256(body).hexdigest()
            self.receipt('upload-readback', name=name, etag=properties.etag, sha256=observed_hash)
            if observed_hash != entry['sha256'] or (entry.get('etag') and entry['etag'] != properties.etag):
                raise ValueError('Reserved blob bytes or ETag changed: ' + name)
            identifier = case_id(name, properties.etag)
            if (entry['state'] == 'acknowledged' and entry.get('etag') == properties.etag
                    and entry.get('case_id') == identifier):
                return
            entry.update(state='acknowledged', etag=properties.etag, case_id=identifier, utc=utc())
            self.save()

        if entry['state'] != 'prepared':
            try:
                reconcile()
                return
            except ResourceNotFoundError:
                self.receipt('upload-absent', name=name)
                if entry.get('etag'):
                    raise ValueError('Previously acknowledged input was removed: ' + name)
                # A confirmed absence permits only conditional creation of the original bytes.
            except Exception as error:
                self.error('upload-read-error', error, name=name)
                raise
        entry['state'] = 'submitting'
        self.save()
        try:
            with source.open('rb') as content:
                result = blob.upload_blob(content, overwrite=False)
            self.receipt('upload-response', name=name, response=result)
            entry.update(state='acknowledged', etag=result['etag'], case_id=case_id(name, result['etag']), utc=utc())
            self.save()
        except ResourceExistsError:
            # The previous request may have completed after its reply was lost.
            reconcile()
        except Exception as error:
            self.error('upload-error', error, name=name)
            raise

    @staticmethod
    def matches_decision(entry, event):
        if entry.get('requested_command_id') or entry.get('command_id'):
            return event.get('command_id') == (entry.get('requested_command_id') or entry['command_id'])
        if 'reference' in entry:
            return event.get('comment') == entry['reference']
        # Earlier load journals submitted this actor with an empty comment.
        return event.get('actor') == 'synthetic-load-reviewer' and not event.get('comment')

    def recorded_decisions(self, records):
        seen = set()
        for record in records:
            entry = self.report['approvals'][record['id']]
            votes = record['approvals']
            events = [event for event in record['history'] if event['event'] == 'approved']
            if (record.get('released_by') != 'person' or len(votes) != 1 or len(events) != 1
                    or not votes[0].get('command_id') or votes[0]['command_id'] != events[0].get('command_id')
                    or votes[0]['command_id'] in seen or not self.matches_decision(entry, events[0])):
                raise ValueError('Expected one recorded load decision for case ' + record['id'])
            seen.add(votes[0]['command_id'])
        return len(seen)

    def confirmed_approval(self, client, name, upload, entry):
        identifier = upload['case_id']
        live = client.get('reviews/' + identifier)
        if (live['id'] != identifier or live['document_name'] != name
                or live['source_etag'] != upload['etag'] or live.get('approvals_required') != 1):
            raise ValueError('Approval recovery requires the original single-approval case')
        votes = {vote['command_id'] for vote in live['approvals']}
        for event in live['history']:
            if event['event'] != 'approved' or event.get('command_id') not in votes:
                continue
            matches = self.matches_decision(entry, event)
            if matches:
                with self.lock:
                    entry.update(state='confirmed', command_id=event['command_id'])
                    self.save()
                return True
        if live['status'] != 'awaiting_review' or votes:
            raise RuntimeError('Original load approval cannot be confirmed for ' + identifier)
        return False

    def approve(self, client, record):
        identifier = record['id']
        name = record['document_name']
        upload = self.report['uploads'].get(name)
        if not upload or upload.get('case_id') != identifier or name not in self.report['names']:
            raise ValueError('Approval outside reserved cases')
        path = f'reviews/{identifier}'
        with self.lock:
            entry = self.report['approvals'].get(identifier)
            continuing = entry is not None
            if entry is None:
                if (record.get('status') != 'awaiting_review' or record.get('approvals_required') != 1
                        or record.get('source_etag') != upload['etag'] or record.get('approvals') != []):
                    raise ValueError('Expected an unapproved single-approval case for the reserved upload')
                # Persist the wire ID before sending, including on a process crash.
                entry = {'state': 'submitting', 'utc': utc(), 'requested_command_id': str(uuid.uuid4())}
                self.report['approvals'][identifier] = entry
                try:
                    self.save()
                except OSError:
                    del self.report['approvals'][identifier]
                    raise
        if entry.get('http_status') in (202, 503) or entry['state'] == 'confirmed':
            return
        if entry.get('http_status') not in (None, 409):
            raise RuntimeError('Prior approval returned HTTP ' + str(entry['http_status']))
        # Cases come from the listing, which has no content_fingerprint, so no based_on is
        # sent; the API stamps the content on offer, and these cases are never corrected.
        body = {'decision': 'approve', 'actor': 'synthetic-load-reviewer'}
        if 'requested_command_id' in entry:
            body['command_id'] = entry['requested_command_id']
        elif 'reference' in entry:
            body['comment'] = entry['reference']

        # A late first request can race the repeat. This specific workflow
        # consumes only one approval before leaving its single-review gate.
        if continuing and self.confirmed_approval(client, name, upload, entry):
            return
        attempts = 1 if continuing else 2
        for attempt in range(1, attempts + 1):
            try:
                response = client.request('POST', path + '/decision', body)
                break
            except (requests.Timeout, requests.ConnectionError, TimeoutError) as error:
                self.receipt('approval-error', case_id=identifier, error=type(error).__name__ + ': ' + str(error))
                if self.confirmed_approval(client, name, upload, entry):
                    return
                if attempt == attempts:
                    raise
        try:
            receipt = self.receipt('approval-response', case_id=identifier, http_status=response.status_code,
                                   body=response.text)
            try:
                reply = json.loads(response.text)
            except (ValueError, TypeError):
                reply = {}
            if response.status_code == 202 and 'requested_command_id' in entry and (
                    not isinstance(reply, dict) or reply.get('command_id') != entry['requested_command_id']):
                raise RuntimeError('Approval receipt does not match the submitted command ID')
            with self.lock:
                self.report['approvals'][identifier].update(state='responded', http_status=response.status_code,
                    receipt=receipt, finished_utc=utc(), command_id=reply.get('command_id') if isinstance(reply, dict) else None,
                    pending_confirmation=response.status_code == 202 and isinstance(reply, dict)
                    and reply.get('accepted') is True and reply.get('confirmation') == 'pending')
                self.save()
            if response.status_code == 409 and not self.confirmed_approval(client, name, upload, entry):
                raise RuntimeError('Approval conflicted without a recorded decision for ' + identifier)
            if response.status_code not in (202, 409, 503):
                raise RuntimeError('Approval returned HTTP ' + str(response.status_code))
        except Exception as error:
            self.receipt('approval-error', case_id=identifier, error=type(error).__name__ + ': ' + str(error))
            raise

    def approval_counts(self):
        entries = list(self.report['approvals'].values())
        return {'http_503_responses': sum(item.get('http_status') == 503 for item in entries),
                'pending_confirmation_responses': sum(item.get('pending_confirmation', False) for item in entries),
                'http_response_unknown': sum('http_status' not in item for item in entries)}


class CaptureSession:
    """Keep complete API response bodies without recording authentication headers."""
    def __init__(self, session, journal):
        self.session, self.journal = session, journal

    def request(self, method, url, **kwargs):
        try:
            response = self.session.request(method, url, **kwargs)
        except Exception as error:
            self.journal.receipt('api-error', method=method, url=url,
                                 error=type(error).__name__ + ': ' + str(error))
            raise
        self.journal.receipt('api-response', method=method, url=url, http_status=response.status_code,
                             body=response.text, request_id=response.headers.get('x-ms-request-id'))
        return response


def summarize_histories(report, observations):
    """Count actual failed activity attempts; absent/unreadable histories remain unknown."""
    write_attempts, affected, other_attempts, unknown = 0, set(), 0, []
    failed_instances, mapping = [], []
    for name in report['names']:
        upload = report['uploads'].get(name, {})
        identifier = upload.get('case_id')
        observation = observations.get(identifier, {}) if identifier else {}
        body = observation.get('body', {})
        events = body.get('historyEvents')
        item = {'name': name, 'etag': upload.get('etag'), 'case_id': identifier,
                'history_file': observation.get('raw_file'), 'runtime_status': body.get('runtimeStatus')}
        mapping.append(item)
        source = body.get('input')
        try:
            for _ in range(3):
                if not isinstance(source, str):
                    break
                source = json.loads(source)
        except (ValueError, TypeError):
            source = None
        if (not identifier or observation.get('http_status') != 200 or body.get('instanceId') != identifier
                or not isinstance(events, list) or not any(e.get('EventType') == 'ExecutionStarted' for e in events)
                or not isinstance(source, dict) or source.get('container') != 'bronze'
                or source.get('name') not in (name, 'bronze/' + name) or source.get('source_etag') != upload.get('etag')):
            unknown.append(name)
            continue
        if body.get('runtimeStatus') not in ('Completed', 'Failed', 'Terminated', 'Canceled'):
            unknown.append(name)  # A running history cannot establish final attempt counts.
        elif not any(event.get('EventType') in ('ExecutionCompleted', 'ExecutionTerminated') for event in events):
            unknown.append(name)
        if body.get('runtimeStatus') == 'Failed':
            failed_instances.append(identifier)
        for event in events:
            if event.get('EventType') == 'TaskFailed':
                if event.get('FunctionName') == 'updateReview':
                    write_attempts += 1
                    affected.add(identifier)
                elif event.get('FunctionName'):
                    other_attempts += 1
                else:
                    unknown.append(name)
    return {'record_write_failed_attempts': write_attempts if not unknown else None,
            'record_write_affected_cases': len(affected) if not unknown else None,
            'record_write_failed_attempts_observed': write_attempts,
            'record_write_affected_case_ids_observed': sorted(affected),
            'other_failed_activity_attempts_observed': other_attempts,
            'failed_durable_instance_ids': failed_instances,
            'unresolved_history_names': sorted(set(unknown)), 'input_history_mapping': mapping}
