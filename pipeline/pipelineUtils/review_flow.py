"""Reusable Durable generators. These helpers do not import a document pipeline."""
from copy import deepcopy
from datetime import timedelta
import hashlib
import json
import re
from azure.durable_functions import RetryOptions
from pipelineUtils.field_diff import content_fingerprint, corrections

TERMINAL = {'completed', 'rejected', 'cancelled', 'expired'}
# Every review command the API can raise. Order only fixes iteration order.
COMMANDS = ('ReviewCancel', 'ReviewDecision', 'ReviewRetry')
# The phase that can apply each command; outside it the command is recorded as not applied.
APPLIES_IN = {'ReviewDecision': 'gate', 'ReviewRetry': 'operator'}
NOT_APPLIED = {'ReviewDecision': ('decision_not_applied', 'not_awaiting_review'),
               'ReviewRetry': ('retry_not_applied', 'not_needs_attention')}
# Repeated deliveries of one command tolerated before its wait is closed; see collect().
REDELIVERY_LIMIT = 10
# Lifetime of the timer that keeps each repeated wait completable by the host; see wait_for().
GUARD = timedelta(hours=1)


class CaseEnded(Exception):
    def __init__(self, status, reason=None, actor=None, command_id=None, comment=None):
        self.status, self.reason, self.actor, self.command_id = status, reason, actor, command_id
        self.comment = comment
        super().__init__(status)

    @property
    def command(self):
        """The ending command's fields for the closing history entry."""
        return {'actor': self.actor, 'command_id': self.command_id, 'comment': self.comment or None}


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
            # One open wait per command for the whole case, re-opened after each delivery.
            'waits': {name: context.wait_for_external_event(name) for name in COMMANDS} if enabled else {},
            # Delivered commands not yet handled, in arrival order.
            'inbox': [], 'delivered': {}, 'phase': None,
            'written': False,
            'record': {**(subject or {}), 'id': context.instance_id, 'status': 'processing',
                       'created': context.current_utc_datetime.isoformat() if enabled else None, 'revision': 0,
                       'rules_version': settings.get('rules_version'), 'history': [],
                       'approvals': [], 'corrections': []}}


def collect(context, ctl):
    """Move delivered commands into the inbox and re-open the wait that received each one.

    Durable Functions for Python (verified on 1.7.0) gives an event that arrives while no
    wait for its name is open to the next wait created for that name, and to every later
    one as well. A review case therefore never suspends without one open wait per command
    name: every yield goes through wait_for(), which calls this first. Commands are then
    handled from the inbox by the phase they apply to, each exactly once.
    """
    for name in COMMANDS:
        wait = ctl['waits'].get(name)
        if wait is None or not wait.is_completed:
            continue
        command = command_payload(wait.result)
        key = f"{name}:{command.get('command_id') or json.dumps(command, sort_keys=True, default=str)}"
        count = ctl['delivered'][key] = ctl['delivered'].get(key, 0) + 1
        if count > REDELIVERY_LIMIT:
            # Only a redelivery loop repeats one command this often, and a re-opened wait
            # would receive it again at once. Stop listening for this name rather than spin.
            ctl['waits'][name] = None
            continue
        if count == 1:
            ctl['inbox'].append((name, command))
        # Later copies are duplicates of a command already taken (identical requests).
        ctl['waits'][name] = context.wait_for_external_event(name)


def wait_for(context, ctl, task, names=()):
    """Yield until task, a new activity or timer, completes, or a command named in names is in the inbox.

    Each yield includes every open command wait, so a command that arrives while an
    activity or timer is pending still has a waiter.

    Each yield also has to be completable by the Functions host on its own. The host
    receives the orchestrator's actions as a list and awaits them strictly in order;
    it schedules an activity or timer only when it reaches the action that holds it,
    and a WhenAny action completes only through one of its own children. The SDK
    (verified on 1.7.0) puts a task in the action of the first yield that includes it
    and leaves it out of later ones. So the first yield here carries task itself, and
    every later yield, which re-yields task already scheduled, carries a fresh guard
    timer that is cancelled as soon as that yield returns. A cancelled timer completes
    its action on the host, so the host is never left waiting on an action whose only
    new children are command waits while the orchestrator has moved on. Callers pass
    a task not yielded before, and cancel a timer they passed once this returns.
    """
    if not ctl['enabled']:
        try:
            yield task
        except Exception:
            pass
        return task
    first = True
    while True:
        collect(context, ctl)
        if task.is_completed or any(name in names for name, _ in ctl['inbox']):
            return task
        children = [task, *[wait for wait in ctl['waits'].values() if wait is not None]]
        guard = None
        if not first:
            # A guard that fires just ends this round; the loop yields again with a new one.
            guard = context.create_timer(context.current_utc_datetime + GUARD)
            children.append(guard)
        first = False
        yield context.task_any(children)
        stop(guard)


def take(ctl, *names):
    """Remove and return the earliest inbox command with one of these names."""
    for index, (name, command) in enumerate(ctl['inbox']):
        if name in names:
            del ctl['inbox'][index]
            return name, command
    return None, None


def ended_by(command):
    return CaseEnded('cancelled', command.get('reason', 'operator_cancelled'),
                     command.get('actor'), command.get('command_id'), command.get('comment'))


def cancelled(ctl):
    if ctl['enabled']:
        name, command = take(ctl, 'ReviewCancel')
        if name:
            raise ended_by(command)


def stop(timer):
    if timer is not None and not timer.is_completed:
        timer.cancel()


def history_entry(event, utc, command):
    entry = {'event': event, 'utc': utc}
    for key in ('actor', 'command_id', 'command_fingerprint', 'comment', 'notification_event', 'not_applied'):
        if command.get(key) is not None:
            entry[key] = command[key]
    return entry


def record_unusable(ctl, utc):
    """Add history entries for inbox commands the current phase cannot apply."""
    kept = []
    for name, command in ctl['inbox']:
        if name in APPLIES_IN and APPLIES_IN[name] != ctl['phase']:
            event, reason = NOT_APPLIED[name]
            ctl['record']['history'].append(history_entry(event, utc, {**command, 'not_applied': reason}))
        else:
            kept.append((name, command))
    ctl['inbox'] = kept


def save(context, ctl, status, event, command=None, **fields):
    record = ctl['record']
    command = command or {}
    record.update(fields, status=status, updated=context.current_utc_datetime.isoformat())
    retention = ctl['settings'].get('record_retention_seconds', 0)
    if status in TERMINAL and retention > 0:
        record.update(ttl=retention, expires=(context.current_utc_datetime + timedelta(seconds=retention)).isoformat())
    record['revision'] += 1
    record_unusable(ctl, record['updated'])
    record['history'].append(history_entry(event, record['updated'], command))
    ctl['written'] = True
    context.set_custom_status({'status': status, 'revision': record['revision'],
                               'step': record.get('failed_step'),
                               'last_command_id': command.get('command_id')})
    write = yield from call(context, ctl, 'updateReview', deepcopy(record))
    if isinstance(write.result, Exception):
        raise write.result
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
    sent = yield from call(context, ctl, 'notifyReview', payload)
    if isinstance(sent.result, Exception):
        # Do not copy a transport exception or webhook URL into business history.
        # Each history entry names its notification; the top-level field keeps the latest.
        yield from save(context, ctl, record['status'], 'notification_failed',
                        {'notification_event': event}, notification_event=event)


def call(context, ctl, name, payload):
    """Run an activity with ctl['retry'] while command waits stay open; return the last attempt.

    The retries and the pauses between them are scheduled here rather than by the host
    (call_activity_with_retry). The SDK numbers the host's retry timers only when it
    replays their events, while a timer or activity yielded meanwhile is numbered at
    once; the host numbers both in the order it schedules them. A command arriving
    during host-side retries therefore made the two numberings disagree, and the
    activity's completion was matched to the wrong task. Here every timer and activity
    is numbered when it is yielded, in the order the host schedules it.
    """
    retry = ctl['retry']
    pause = timedelta(milliseconds=retry.first_retry_interval_in_milliseconds)
    attempt = 1
    while True:
        task = yield from wait_for(context, ctl, context.call_activity(name, payload))
        if not isinstance(task.result, Exception) or attempt >= retry.max_number_of_attempts:
            return task
        attempt += 1
        timer = context.create_timer(context.current_utc_datetime + pause)
        yield from wait_for(context, ctl, timer)
        stop(timer)


def reminder_interval(ctl):
    return timedelta(hours=min(24, ctl['rules'].get('remind_every_hours', 24)))


def wait_or_remind(context, ctl, due, schedule, names):
    """Wait for a command in names, the next reminder or the deadline, with a new timer each time.

    The timer never outlives this call, so no action is left for the host to wait on
    (see wait_for). schedule['next'] holds the next reminder time, so a stream of
    commands neither postpones reminders nor the deadline. Returns True when a reminder
    is due.
    """
    if context.current_utc_datetime >= schedule['next']:
        while schedule['next'] <= context.current_utc_datetime:
            schedule['next'] += reminder_interval(ctl)
        return True
    tick = context.create_timer(min(schedule['next'], due))
    yield from wait_for(context, ctl, tick, names)
    stop(tick)
    return False


def finish_case(context, ctl, status, command=None, **fields):
    # Commands still waiting are recorded as not applied in the closing write.
    ctl['phase'] = None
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
    # Azure SDK errors put the service's own explanation in a multi-line 'Inner error:' block.
    inner = re.search(r'Inner error:\s*(\{.*)', str(error), re.S)
    detail = ''
    if inner:
        code = re.search(r'"code"\s*:\s*"([^"]*)"', inner.group(1))
        message = re.search(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)"', inner.group(1))
        detail = ' '.join(x for x in (code and f'({code.group(1)})', message and message.group(1)) if x)
        detail = ' '.join(detail.replace('\\n', ' ').split())
    if detail and detail not in line:
        suffix = (' Inner error: ' + detail)[:200]
        line = line[:300 - len(suffix)] + suffix
    line = re.sub(r'(?<![\w.])(?:[A-Za-z]:)?[\\/][^\s\'",]*', '<path>', line)
    return line[:300] or type(error).__name__


def wait_for_operator(context, ctl, name, error):
    due = context.current_utc_datetime + timedelta(hours=ctl['rules'].get('operator_wait_hours', 168))
    # A retry already waiting was sent for an earlier failure; record it before this one opens.
    record_unusable(ctl, context.current_utc_datetime.isoformat())
    ctl['phase'] = 'operator'
    # The Functions host logs the activity's full exception; the record gets a summary.
    yield from save(context, ctl, 'needs_attention', 'step_failed', failed_step=name,
                    failure={'step': name, 'attempts': 5, 'error': safe_error(error)}, due=due.isoformat())
    schedule = {'next': context.current_utc_datetime + reminder_interval(ctl)}
    while True:
        if context.current_utc_datetime >= due:
            cancelled(ctl)
            break
        command_name, command = take(ctl, 'ReviewCancel', 'ReviewRetry')
        if command_name == 'ReviewCancel':
            raise ended_by(command)
        if command_name == 'ReviewRetry':
            ctl['phase'] = None
            yield from save(context, ctl, 'processing', 'retry', command, failed_step=None)
            return
        if (yield from wait_or_remind(context, ctl, due, schedule, ('ReviewCancel', 'ReviewRetry'))):
            yield from save(context, ctl, 'needs_attention', 'reminder')
    raise CaseEnded('expired', 'operator_wait_expired')


def run_step(context, ctl, name, payload, releases=False):
    if not ctl['enabled']:
        return (yield context.call_activity_with_retry(name, ctl['retry'], payload))
    while True:
        cancelled(ctl)
        # Cancellation does not undo a running activity: the step settles before the
        # next business step can be scheduled.
        step = yield from call(context, ctl, name, payload)
        failed = isinstance(step.result, Exception)
        if releases and not failed:
            late, command = take(ctl, 'ReviewCancel')
            if late:
                # The release already published; record the cancel as too late.
                yield from save(context, ctl, 'processing', 'cancel_too_late', command)
            return step.result
        cancelled(ctl)
        if not failed:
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
    ctl['phase'] = 'gate'
    yield from save(context, ctl, 'awaiting_review', 'opened', reasons=reasons,
                    approvals_required=required, due=due.isoformat())
    proposed = output
    schedule = {'next': context.current_utc_datetime + reminder_interval(ctl)}
    while True:
        if context.current_utc_datetime >= due:
            cancelled(ctl)
            break
        command_name, command = take(ctl, 'ReviewCancel', 'ReviewDecision')
        if command_name == 'ReviewCancel':
            raise ended_by(command)
        if command_name is None:
            if (yield from wait_or_remind(context, ctl, due, schedule, ('ReviewCancel', 'ReviewDecision'))):
                yield from save(context, ctl, 'awaiting_review', 'reminder')
            continue
        # Identical requests can deliver one command twice; collect() keeps the first.
        # A correction may have cleared the original vote from approvals; history persists.
        if command.get('command_id') and any(
                entry.get('command_id') == command['command_id'] for entry in ctl['record']['history']):
            continue
        choice = command.get('decision')
        actor = str(command.get('actor') or 'key-caller')
        command['actor'] = actor
        if choice == 'reject':
            yield from finish_case(context, ctl, 'rejected', command)
            return {'status': 'rejected'}
        already = {entry['actor'] for entry in ctl['record']['approvals']}
        # A plain approval counts only for the content its sender was shown (based_on,
        # stamped by the review API); a correction approved meanwhile makes it stale.
        stale = (choice == 'approve' and 'corrected_output' not in command and command.get('based_on') is not None
                 and command['based_on'] != content_fingerprint(ctl['record'].get('proposed_output')))
        if choice != 'approve' or actor in already or stale:
            # The API normally refuses these; concurrent requests can still deliver one.
            reason = ('unknown_decision' if choice != 'approve' else
                      'already_approved_by_actor' if actor in already else 'content_changed')
            yield from save(context, ctl, 'awaiting_review', 'decision_not_applied', {**command, 'not_applied': reason})
            continue
        candidate = command.get('corrected_output', proposed)
        if not isinstance(candidate, (dict, list)):
            yield from save(context, ctl, 'awaiting_review', 'correction_required', command)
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
        if approved:
            # Decisions still waiting can no longer count; this write records them.
            ctl['phase'] = None
        yield from save(context, ctl, 'processing' if approved else 'awaiting_review', 'approved', command)
        if approved:
            return {'status': 'approved', 'output': proposed, 'released_by': 'person'}
    yield from finish_case(context, ctl, 'expired', reason='review_timeout')
    return {'status': 'expired'}
