"""Reusable Durable generators. These helpers do not import a document pipeline."""
from copy import deepcopy
from datetime import timedelta
import hashlib
import json
import re
from azure.durable_functions import RetryOptions
from pipelineUtils.field_diff import corrections

TERMINAL = {'completed', 'rejected', 'cancelled', 'expired'}


class CaseEnded(Exception):
    def __init__(self, status, reason=None, actor=None, command_id=None):
        self.status, self.reason, self.actor, self.command_id = status, reason, actor, command_id
        super().__init__(status)


def command_payload(value):
    # The Python Durable client sends event_data as a JSON string through RPC.
    # Direct REST callers can deliver an object. Normalize this boundary once.
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def begin_review(context, settings=None, subject=None):
    settings = settings or {}
    enabled = bool(settings.get('enabled'))
    return {'enabled': enabled, 'settings': settings, 'rules': settings.get('rules', {}),
            'retry': RetryOptions(5000, 5),
            'cancel': context.wait_for_external_event('ReviewCancel') if enabled else None,
            'written': False,
            'record': {**(subject or {}), 'id': context.instance_id, 'status': 'processing',
                       'created': context.current_utc_datetime.isoformat() if enabled else None, 'revision': 0,
                       'rules_version': settings.get('rules_version'), 'history': [],
                       'approvals': [], 'corrections': []}}


def cancelled(ctl):
    if ctl['enabled'] and ctl['cancel'].is_completed:
        command = command_payload(ctl['cancel'].result)
        raise CaseEnded('cancelled', command.get('reason', 'operator_cancelled'),
                        command.get('actor'), command.get('command_id'))


def save(context, ctl, status, event, command=None, **fields):
    record = ctl['record']
    command = command or {}
    record.update(fields, status=status, updated=context.current_utc_datetime.isoformat())
    retention = ctl['settings'].get('record_retention_seconds', 0)
    if status in TERMINAL and retention > 0:
        record.update(ttl=retention, expires=(context.current_utc_datetime + timedelta(seconds=retention)).isoformat())
    record['revision'] += 1
    entry = {'event': event, 'utc': record['updated']}
    for key in ('actor', 'command_id', 'command_fingerprint', 'comment', 'notification_event'):
        if command.get(key) is not None:
            entry[key] = command[key]
    record['history'].append(entry)
    ctl['written'] = True
    context.set_custom_status({'status': status, 'revision': record['revision'],
                               'step': record.get('failed_step'),
                               'last_command_id': command.get('command_id')})
    yield context.call_activity_with_retry('updateReview', ctl['retry'], deepcopy(record))
    if event in {'opened', 'step_failed', 'reminder', *TERMINAL}:
        yield from notify(context, ctl, 'closed' if event in TERMINAL else event)


def notify(context, ctl, event):
    if not ctl['settings'].get('notify_enabled'):
        return
    # Payload construction is deterministic and contains no service configuration.
    record = ctl['record']
    identifier = hashlib.sha256(f'{record["id"]}:{record["revision"]}:{event}'.encode()).hexdigest()
    payload = {'notification_id': identifier, 'event': event, 'case_id': record['id'],
               'status': record['status'], 'document_name': record.get('document_name'),
               'due': record.get('due'), 'reasons': [
                   {key: reason[key] for key in ('reason', 'rule', 'field', 'op', 'approver_role') if key in reason}
                   for reason in record.get('reasons', [])]}
    try:
        yield context.call_activity_with_retry('notifyReview', ctl['retry'], payload)
    except Exception:
        # Do not copy a transport exception or webhook URL into business history.
        # Each history entry names its notification; the top-level field keeps the latest.
        yield from save(context, ctl, record['status'], 'notification_failed',
                        {'notification_event': event}, notification_event=event)


def next_tick(context, ctl, due):
    hours = min(24, ctl['rules'].get('remind_every_hours', 24))
    return min(due, context.current_utc_datetime + timedelta(hours=hours))


def finish_case(context, ctl, status, command=None, **fields):
    if ctl['written'] or status != 'completed':
        yield from save(context, ctl, status, status, command, **fields)
    else:
        context.set_custom_status({'status': status})


def safe_error(error):
    """One bounded line for reviewers: the exception and message, no traceback or paths."""
    lines = [line.strip() for line in str(error).splitlines() if line.strip()]
    # The Functions worker reports activity failures as 'Exception: <type>: <message>'.
    line = next((line[len('Exception:'):].strip() for line in lines if line.startswith('Exception:')), None)
    if line is None:
        line = lines[0] if lines else ''
        if isinstance(error, BaseException) and type(error) is not Exception:
            line = f'{type(error).__name__}: {line}'.rstrip(': ')
    line = re.sub(r'(?<![\w.])(?:[A-Za-z]:)?[\\/][^\s\'",]*', '<path>', line)
    return line[:300] or type(error).__name__


def wait_for_operator(context, ctl, name, error):
    due = context.current_utc_datetime + timedelta(hours=ctl['rules'].get('operator_wait_hours', 168))
    # The Functions host logs the activity's full exception; the record gets a summary.
    yield from save(context, ctl, 'needs_attention', 'step_failed', failed_step=name,
                    failure={'step': name, 'attempts': 5, 'error': safe_error(error)}, due=due.isoformat())
    action = context.wait_for_external_event('ReviewRetry')
    while context.current_utc_datetime < due:
        cancelled(ctl)
        tick = context.create_timer(next_tick(context, ctl, due))
        yield context.task_any([ctl['cancel'], action, tick])
        if not tick.is_completed:
            tick.cancel()
        cancelled(ctl)
        if context.current_utc_datetime >= due:
            break
        if action.is_completed:
            command = command_payload(action.result)
            if command.get('command_id') and any(x.get('command_id') == command['command_id'] for x in ctl['record']['history']):
                action = context.wait_for_external_event('ReviewRetry')
                continue
            yield from save(context, ctl, 'processing', 'retry', command, failed_step=None)
            return
        yield from save(context, ctl, 'needs_attention', 'reminder')
    raise CaseEnded('expired', 'operator_wait_expired')


def run_step(context, ctl, name, payload, releases=False):
    if not ctl['enabled']:
        return (yield context.call_activity_with_retry(name, ctl['retry'], payload))
    while True:
        cancelled(ctl)
        step = context.call_activity_with_retry(name, ctl['retry'], payload)
        yield context.task_any([ctl['cancel'], step])
        if ctl['cancel'].is_completed:
            # Cancellation does not undo a running activity. Let it settle and
            # prevent the next business step from being scheduled.
            if not step.is_completed:
                try:
                    yield step
                except Exception:
                    pass
            if releases and step.is_completed and not isinstance(step.result, Exception):
                # The release already published; record the cancel as too late.
                yield from save(context, ctl, 'processing', 'cancel_too_late', command_payload(ctl['cancel'].result))
                return step.result
            cancelled(ctl)
        # task_any succeeds even when its winning child failed (SDK1.7).
        if not isinstance(step.result, Exception):
            return step.result
        yield from wait_for_operator(context, ctl, name, step.result)


def review_gate(context, ctl, output, reasons):
    if not ctl['enabled']:
        return {'status': 'off', 'output': output}
    cancelled(ctl)
    if not reasons:
        return {'status': 'approved', 'output': output, 'released_by': 'rule'}
    required = ctl['rules'].get('approvals_required', 1)
    due = context.current_utc_datetime + timedelta(hours=ctl['rules'].get('timeout_hours', 72))
    yield from save(context, ctl, 'awaiting_review', 'opened', reasons=reasons,
                    approvals_required=required, due=due.isoformat())
    proposed = output
    decision = context.wait_for_external_event('ReviewDecision')
    while context.current_utc_datetime < due:
        tick = context.create_timer(next_tick(context, ctl, due))
        yield context.task_any([ctl['cancel'], decision, tick])
        if not tick.is_completed:
            tick.cancel()
        cancelled(ctl)
        if context.current_utc_datetime >= due:
            break
        if not decision.is_completed:
            yield from save(context, ctl, 'awaiting_review', 'reminder')
            continue
        command = command_payload(decision.result)
        # Multiple copies of an in-flight decision can reach the orchestration.
        # A correction may have cleared the original vote from approvals; history persists.
        if command.get('command_fingerprint') and any(
                event.get('command_id') == command['command_id'] for event in ctl['record']['history']):
            decision = context.wait_for_external_event('ReviewDecision')
            continue
        choice = command.get('decision')
        actor = str(command.get('actor') or 'key-caller')
        command['actor'] = actor
        if choice == 'reject':
            yield from finish_case(context, ctl, 'rejected', command)
            return {'status': 'rejected'}
        already = {entry['actor'] for entry in ctl['record']['approvals']}
        if choice != 'approve' or actor in already:
            decision = context.wait_for_external_event('ReviewDecision')
            continue
        candidate = command.get('corrected_output', proposed)
        if not isinstance(candidate, (dict, list)):
            yield from save(context, ctl, 'awaiting_review', 'correction_required', command)
            decision = context.wait_for_external_event('ReviewDecision')
            continue
        if candidate != proposed and ctl['record']['approvals']:
            # Both people must approve the same content revision.
            ctl['record']['approvals'] = []
        if candidate != proposed:
            # Later approvers must see the content their approval would release.
            ctl['record']['proposed_output'], ctl['record']['proposed_by'] = (
                (None, None) if candidate == output else (candidate, actor))
        proposed = candidate
        ctl['record']['corrections'] = corrections(output, proposed)
        ctl['record']['approvals'].append({'actor': actor, 'utc': context.current_utc_datetime.isoformat(),
                                           'command_id': command.get('command_id')})
        approved = len(ctl['record']['approvals']) >= required
        yield from save(context, ctl, 'processing' if approved else 'awaiting_review', 'approved', command)
        if approved:
            return {'status': 'approved', 'output': proposed, 'released_by': 'person'}
        decision = context.wait_for_external_event('ReviewDecision')
    yield from finish_case(context, ctl, 'expired', reason='review_timeout')
    return {'status': 'expired'}
