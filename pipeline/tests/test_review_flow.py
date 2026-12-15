"""Drive the gate from a second, tiny workflow with no document imports."""
from collections import defaultdict, deque
from copy import deepcopy
from datetime import datetime, timezone
import asyncio
import json
import pytest
from azure.durable_functions import DurableOrchestrationClient
from azure.durable_functions.models.utils.df_serialization import df_loads
from pipelineUtils.review_flow import begin_review, run_step, review_gate, finish_case, CaseEnded, TERMINAL


class Task:
    def __init__(self, kind, name=None, payload=None, children=None, due=None):
        self.kind, self.name, self.payload = kind, name, payload
        self.children, self.due = children or [], due
        self.result, self.is_completed, self.was_cancelled = None, False, False

    def complete(self, value):
        self.result, self.is_completed = value, True

    def cancel(self):
        self.was_cancelled = True


class Context:
    instance_id = 'tiny-workflow'

    def __init__(self, responses=None):
        self.current_utc_datetime = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.calls, self.records, self.timers = [], [], []
        self.events = defaultdict(list)
        self.responses = {name: deque(values) for name, values in (responses or {}).items()}
        self.status = None

    def wait_for_external_event(self, name):
        task = Task('event', name)
        self.events[name].append(task)
        return task

    def call_activity_with_retry(self, name, retry, payload):
        assert retry.max_number_of_attempts == 5
        task = Task('activity', name, deepcopy(payload))
        self.calls.append(task)
        return task

    def create_timer(self, due):
        task = Task('timer', due=due)
        self.timers.append(task)
        return task

    def task_any(self, children):
        return Task('any', children=children)

    def set_custom_status(self, status):
        self.status = status


def tiny_workflow(context, rules=None, reasons=None, settings=None):
    ctl = begin_review(context, {'enabled': True, 'rules': rules or {'timeout_hours': .001}, **(settings or {})}, {'title': 'A generic job'})
    try:
        value = yield from run_step(context, ctl, 'first', {'input': 1})
        gate = yield from review_gate(context, ctl, value, [{'reason': 'always'}] if reasons is None else reasons)
        if gate['status'] != 'approved':
            return gate['status']
        yield from run_step(context, ctl, 'publish', {'value': gate['output']}, releases=True)
        yield from finish_case(context, ctl, 'completed')
        return 'completed'
    except CaseEnded as ended:
        yield from finish_case(context, ctl, ended.status,
            {'actor': ended.actor, 'command_id': ended.command_id}, reason=ended.reason)
        return ended.status


def drive(context, signals=(), rules=None, reasons=None, settings=None):
    signals = deque(signals)
    flow = tiny_workflow(context, rules, reasons, settings)
    send, error = None, None
    while True:
        try:
            task = flow.throw(error) if error else flow.send(send)
        except StopIteration as finished:
            assert all(t.is_completed or t.was_cancelled for t in context.timers)
            # One cancel wait for the whole flow; an ended case listens again only after a cancel arrived.
            first_cancel = context.events['ReviewCancel'][0]
            assert len(context.events['ReviewCancel']) == 1 + first_cancel.is_completed
            return finished.value
        error = None
        if task.kind == 'any':
            completed = next((x for x in task.children if x.is_completed), None)
            activity = next((x for x in task.children if x.kind == 'activity' and not x.is_completed), None)
            during = signals and signals[0].get('during') == (activity.name if activity else None) and 'during' in signals[0]
            if completed:
                send = completed
                continue
            if activity and not during:
                selected = activity
            elif not signals and (context.status or {}).get('status') in TERMINAL:
                # The ended case's late-command window closes with no further commands.
                selected = next(x for x in task.children if x.kind == 'timer')
                context.current_utc_datetime = selected.due
                selected.complete(None)
                send = selected
                continue
            else:
                assert signals, 'Workflow unexpectedly kept waiting'
                signal = signals.popleft()
                if signal['event'] == 'timer':
                    selected = next(x for x in task.children if x.kind == 'timer')
                    context.current_utc_datetime = selected.due
                    selected.complete(None)
                else:
                    selected = next(x for x in task.children if x.name == signal['event'])
                    selected.complete(deepcopy(signal.get('body', {})))
                    if 'with' in signal:
                        # A second command delivered in the same batch as this one.
                        other = context.events[signal['with']['event']][-1]
                        other.complete(deepcopy(signal['with'].get('body', {})))
                send = selected
                continue
        else:
            selected = task
        assert selected.kind == 'activity'
        if selected.name == 'updateReview':
            context.records.append(deepcopy(selected.payload))
            result = {'id': selected.payload['id']}
        elif selected.name in context.responses and context.responses[selected.name]:
            result = context.responses[selected.name].popleft()
        else:
            result = {'total': 1200} if selected.name == 'first' else {'published': True}
        selected.complete(result)
        if task.kind == 'any':
            send = selected
        elif isinstance(result, Exception):
            error = result
        else:
            send = result


def decision(actor='one', choice='approve', **extra):
    return {'event': 'ReviewDecision', 'body': {'actor': actor, 'decision': choice, 'command_id': actor + choice, **extra}}


def business(context):
    return [t for t in context.calls if t.name != 'updateReview']


def test_approve_and_single_decision_history():
    context = Context()
    assert drive(context, [decision()]) == 'completed'
    assert [t.name for t in business(context)] == ['first', 'publish']
    assert sum(e['event'] == 'approved' for e in context.records[-1]['history']) == 1


def client_event_payload(body):
    """Exercise the installed SDK serializer, with HTTP replaced by a recorder."""
    client = object.__new__(DurableOrchestrationClient)
    client._function_invocation_id = None
    client._get_raise_event_url = lambda *args: 'https://example.invalid/event'
    wire = {}
    async def post(url, data, **kwargs):
        wire['data'] = data
        return [202, None]
    client._post_async_request = post
    asyncio.run(client.raise_event('tiny-workflow', 'ReviewDecision', body))
    # http_utils posts json=data; the service stores that JSON in event.Input.
    return df_loads(json.dumps(wire['data']))


def test_actual_sdk_encoded_decision_resumes_the_gate():
    command = {'actor': 'sdk-approver', 'decision': 'approve', 'command_id': 'sdk-decision'}
    context = Context()
    assert drive(context, [{'event': 'ReviewDecision', 'body': client_event_payload(command)}]) == 'completed'
    assert context.records[-1]['approvals'][0]['actor'] == 'sdk-approver'
    assert any(x.get('command_id') == 'sdk-decision' for x in context.records[-1]['history'])


def test_sdk_encoded_cancel_keeps_actor_and_command_receipt():
    context = Context()
    command = {'actor': 'sdk-operator', 'command_id': 'sdk-cancel', 'reason': 'Stop'}
    assert drive(context, [{'event': 'ReviewCancel', 'body': client_event_payload(command)}]) == 'cancelled'
    assert context.records[-1]['history'][-1]['command_id'] == 'sdk-cancel'
    assert context.records[-1]['history'][-1]['actor'] == 'sdk-operator'


def test_sdk_encoded_retry_receipt_is_preserved():
    context = Context({'publish': [RuntimeError('missing container'), {'published': True}]})
    command = {'actor': 'sdk-operator', 'command_id': 'sdk-retry'}
    assert drive(context, [decision(), {'event': 'ReviewRetry', 'body': client_event_payload(command)}]) == 'completed'
    assert any(x.get('command_id') == 'sdk-retry' for x in context.records[-1]['history'])


def test_corrected_value_reaches_release_and_original_is_recorded():
    context = Context()
    assert drive(context, [decision(corrected_output={'total': 1100})]) == 'completed'
    assert business(context)[-1].payload == {'value': {'total': 1100}}
    assert context.records[-1]['corrections'] == [{'field': 'total', 'original': 1200, 'corrected': 1100, 'removed': False, 'added': False}]


def test_rejection_does_not_publish():
    context = Context()
    assert drive(context, [decision(choice='reject')]) == 'rejected'
    assert [t.name for t in business(context)] == ['first']


def test_decimal_timeout_expires_without_release():
    context = Context()
    assert drive(context, [{'event': 'timer'}]) == 'expired'
    assert [t.name for t in business(context)] == ['first']


def test_two_people_required_and_duplicate_actor_does_not_count():
    context = Context()
    assert drive(context, [decision(), decision(), decision('two')], {'approvals_required': 2, 'timeout_hours': 1}) == 'completed'
    assert [a['actor'] for a in context.records[-1]['approvals']] == ['one', 'two']
    assert sum(item.get('command_id') == 'oneapprove' for item in context.records[-1]['history']) == 1


def test_replayed_decision_cannot_approve_a_correction_after_its_vote_was_cleared():
    first = decision('one', command_id='first', command_fingerprint='fingerprint-one')
    correction = decision('two', corrected_output={'total': 3}, command_id='correction',
                          command_fingerprint='fingerprint-two')
    third = decision('three', command_id='third', command_fingerprint='fingerprint-three')
    context = Context()
    assert drive(context, [first, correction, first, third],
                 {'approvals_required': 2, 'timeout_hours': 1}) == 'completed'
    record = context.records[-1]
    assert [vote['actor'] for vote in record['approvals']] == ['two', 'three']
    assert [event['command_id'] for event in record['history'] if event['event'] == 'approved'] == [
        'first', 'correction', 'third']


def test_second_person_correction_requires_approval_of_new_revision():
    context = Context()
    assert drive(context, [decision(), decision('two', corrected_output={'total': 3}), decision()],
                 {'approvals_required': 2, 'timeout_hours': 1}) == 'completed'
    assert [a['actor'] for a in context.records[-1]['approvals']] == ['two', 'one']
    assert business(context)[-1].payload['value'] == {'total': 3}


def test_pending_correction_is_recorded_for_the_next_approver():
    context = Context()
    assert drive(context, [decision('one', corrected_output={'total': 3}), decision('two')],
                 {'approvals_required': 2, 'timeout_hours': 1}) == 'completed'
    waiting = next(r for r in context.records if r['status'] == 'awaiting_review' and r['approvals'])
    assert waiting['proposed_output'] == {'total': 3} and waiting['proposed_by'] == 'one'
    assert business(context)[-1].payload['value'] == waiting['proposed_output']


def test_correction_back_to_model_output_clears_the_proposal():
    context = Context()
    assert drive(context, [decision('one', corrected_output={'total': 3}), decision('two', corrected_output={'total': 1200}),
                           decision('one')], {'approvals_required': 2, 'timeout_hours': 1}) == 'completed'
    assert context.records[-1]['proposed_output'] is None and context.records[-1]['proposed_by'] is None


def not_applied(context):
    return [{k: e.get(k) for k in ('event', 'actor', 'command_id', 'not_applied')}
            for e in context.records[-1]['history'] if e['event'].endswith('_not_applied')]


def test_approval_that_loses_a_race_with_cancel_is_recorded_as_not_applied():
    context = Context()
    cancel = {'event': 'ReviewCancel', 'body': {'actor': 'operator', 'command_id': 'stop'}, 'with': decision('two')}
    assert drive(context, [cancel]) == 'cancelled'
    assert [t.name for t in business(context)] == ['first']
    assert context.records[-1]['status'] == 'cancelled' and context.records[-1]['approvals'] == []
    assert not_applied(context) == [{'event': 'decision_not_applied', 'actor': 'two', 'command_id': 'twoapprove',
                                     'not_applied': 'case_ended'}]


def test_decision_after_rejection_is_recorded_as_not_applied():
    context = Context()
    assert drive(context, [decision('one', 'reject'), decision('two')]) == 'rejected'
    assert [t.name for t in business(context)] == ['first']
    assert not_applied(context) == [{'event': 'decision_not_applied', 'actor': 'two', 'command_id': 'twoapprove',
                                     'not_applied': 'case_ended'}]
    assert context.records[-1]['status'] == 'rejected'


def test_cancel_after_completion_is_recorded_as_not_applied():
    context = Context()
    late = {'event': 'ReviewCancel', 'body': {'actor': 'operator', 'command_id': 'late-cancel'}}
    assert drive(context, [decision(), late]) == 'completed'
    assert not_applied(context) == [{'event': 'cancel_not_applied', 'actor': 'operator', 'command_id': 'late-cancel',
                                     'not_applied': 'case_ended'}]
    assert context.records[-1]['status'] == 'completed'


def test_retry_that_loses_a_race_with_cancel_is_recorded_as_not_applied():
    context = Context({'first': [RuntimeError('service unavailable')]})
    retry = {'event': 'ReviewRetry', 'body': {'actor': 'operator', 'command_id': 'retry-1'}}
    assert drive(context, [{'event': 'ReviewCancel', 'body': {'actor': 'operator'}}, retry]) == 'cancelled'
    assert [t.name for t in business(context)] == ['first']
    assert not_applied(context) == [{'event': 'retry_not_applied', 'actor': 'operator', 'command_id': 'retry-1',
                                     'not_applied': 'case_ended'}]
    assert len(context.events['ReviewRetry']) == 2, 'the open retry wait is reused, then reopened'


def test_second_approval_from_the_same_actor_is_recorded_as_not_applied():
    context = Context()
    assert drive(context, [decision(), decision(command_id='again'), decision('two')],
                 {'approvals_required': 2, 'timeout_hours': 1}) == 'completed'
    assert not_applied(context) == [{'event': 'decision_not_applied', 'actor': 'one', 'command_id': 'again',
                                     'not_applied': 'already_approved_by_actor'}]
    assert [a['actor'] for a in context.records[-1]['approvals']] == ['one', 'two']


def test_cancel_waiting_prevents_release():
    context = Context()
    assert drive(context, [{'event': 'ReviewCancel', 'body': {'actor': 'operator', 'command_id': 'cancel'}}]) == 'cancelled'
    assert [t.name for t in business(context)] == ['first']


def test_cancel_during_activity_allows_no_new_business_step():
    context = Context()
    assert drive(context, [{'event': 'ReviewCancel', 'during': 'first', 'body': {'actor': 'operator'}}]) == 'cancelled'
    assert [t.name for t in business(context)] == ['first']
    assert business(context)[0].is_completed


def test_cancel_during_successful_release_completes_and_records_late_cancel():
    context = Context()
    cancel = {'event': 'ReviewCancel', 'during': 'publish', 'body': {'actor': 'operator', 'command_id': 'late'}}
    assert drive(context, [decision(), cancel]) == 'completed'
    assert [t.name for t in business(context)] == ['first', 'publish']
    final = context.records[-1]
    assert final['status'] == 'completed'
    assert not any(r['status'] == 'cancelled' for r in context.records)
    late = [e for e in final['history'] if e['event'] == 'cancel_too_late']
    assert late == [{'event': 'cancel_too_late', 'utc': late[0]['utc'], 'actor': 'operator', 'command_id': 'late'}]


def test_cancel_during_failed_release_still_cancels():
    context = Context({'publish': [RuntimeError('ContainerNotFound')]})
    cancel = {'event': 'ReviewCancel', 'during': 'publish', 'body': {'actor': 'operator'}}
    assert drive(context, [decision(), cancel]) == 'cancelled'
    assert [t.name for t in business(context)] == ['first', 'publish']


WORKER_FAILURE = Exception(
    "Function 'publish' failed with an unhandled exception. \n Microsoft.Azure.WebJobs.Host.FunctionInvocationException: "
    "Exception while executing function: Functions.publish\n ---> RpcException: Result: Failure\n"
    "Exception: KeyError: 'self'\nStack:   File \"/home/site/wwwroot/activities/publish.py\", line 74, in run\n"
    "    raise KeyError('self')\n")


def test_failed_step_records_a_short_error_without_traceback_or_paths():
    context = Context({'publish': [WORKER_FAILURE]})
    assert drive(context, [decision(), {'event': 'ReviewCancel'}]) == 'cancelled'
    failure = next(r['failure'] for r in context.records if r['status'] == 'needs_attention')
    assert failure == {'step': 'publish', 'attempts': 5, 'error': "KeyError: 'self'"}


def test_failure_summary_is_bounded_and_drops_paths():
    from pipelineUtils.review_flow import safe_error
    assert safe_error(RuntimeError('ContainerNotFound')) == 'RuntimeError: ContainerNotFound'
    text = safe_error(OSError("No such file: '/home/site/wwwroot/x.py' or C:\\temp\\y.txt\nTraceback (most recent call last):"))
    assert text == "OSError: No such file: '<path>' or <path>"
    assert len(safe_error(Exception('x' * 5000))) == 300


def test_failed_release_retries_only_that_step():
    context = Context({'publish': [RuntimeError('ContainerNotFound'), {'published': True}]})
    assert drive(context, [decision(), {'event': 'ReviewRetry', 'body': {'actor': 'operator', 'command_id': 'retry'}}]) == 'completed'
    assert [t.name for t in business(context)] == ['first', 'publish', 'publish']
    assert any(r['status'] == 'needs_attention' and r['failure']['step'] == 'publish' for r in context.records)
    assert business(context)[1].payload == business(context)[2].payload


def test_failed_step_then_cancel():
    context = Context({'first': [RuntimeError('service unavailable')]})
    assert drive(context, [{'event': 'ReviewCancel'}]) == 'cancelled'
    assert [t.name for t in business(context)] == ['first']


def test_operator_retry_trace_has_activity_and_case_without_failure_content(monkeypatch, caplog):
    import logging
    from activities import updateReview
    context = Context({'publish': [RuntimeError('ZEBRA-sensitive-error'), {'published': True}]})
    assert drive(context, [decision(), {'event': 'ReviewRetry', 'body': {'actor': 'operator'}}]) == 'completed'
    retry_record = next(record for record in context.records if record['history'][-1]['event'] == 'retry')
    monkeypatch.setattr(updateReview, 'write_record', lambda record: {'id': record['id']})
    with caplog.at_level(logging.INFO):
        updateReview.run.build().get_user_function()(retry_record)
    assert 'Retry attempt requested for activity publish in case tiny-workflow' in caplog.text
    assert 'ZEBRA-sensitive-error' not in caplog.text


def test_failed_step_operator_deadline_expires():
    context = Context({'first': [RuntimeError('service unavailable')]})
    assert drive(context, [{'event': 'timer'}], {'operator_wait_hours': .001}) == 'expired'


def test_clean_case_has_no_record():
    context = Context()
    assert drive(context, reasons=[]) == 'completed'
    assert context.records == []


def test_invalid_json_requires_correction_before_approval():
    context = Context({'first': ['not JSON']})
    assert drive(context, [decision(), decision('two', corrected_output={'total': 1})]) == 'completed'
    assert business(context)[-1].payload['value'] == {'total': 1}


def test_notifications_and_decimal_reminder_never_include_observed_values():
    context = Context()
    reasons = [{'reason': 'rule', 'field': 'marker', 'op': '==', 'value': 'ZEBRA-PRIVATE'}]
    assert drive(context, [{'event': 'timer'}, decision()],
                 {'timeout_hours': 1, 'remind_every_hours': .01}, reasons, {'notify_enabled': True}) == 'completed'
    messages = [task.payload for task in context.calls if task.name == 'notifyReview']
    assert [item['event'] for item in messages] == ['opened', 'reminder', 'closed']
    assert 'ZEBRA-PRIVATE' not in json.dumps(messages)
    assert len({item['notification_id'] for item in messages}) == 3
    assert (context.timers[0].due - datetime(2026, 1, 1, tzinfo=timezone.utc)).total_seconds() == 36


def test_notification_failure_is_recorded_without_blocking_or_leaking_error():
    context = Context({'notifyReview': [RuntimeError('secret webhook URL')]})
    assert drive(context, [decision()], settings={'notify_enabled': True}) == 'completed'
    assert any(item['event'] == 'notification_failed' for item in context.records[-1]['history'])
    assert 'secret webhook URL' not in json.dumps(context.records)


def test_each_notification_failure_names_its_notification():
    context = Context({'notifyReview': [RuntimeError('down'), RuntimeError('down')]})
    assert drive(context, [decision()], settings={'notify_enabled': True}) == 'completed'
    history = context.records[-1]['history']
    failed = [(item['event'], item.get('notification_event')) for item in history if item['event'] == 'notification_failed']
    assert failed == [('notification_failed', 'opened'), ('notification_failed', 'closed')]
    assert history[-1]['event'] == 'notification_failed' and history[-2]['event'] == 'completed'
    assert context.records[-1]['notification_event'] == 'closed'


def test_retention_applies_only_after_case_finishes():
    context = Context()
    assert drive(context, [decision()], settings={'record_retention_seconds': 86400}) == 'completed'
    assert all('ttl' not in record for record in context.records if record['status'] == 'awaiting_review')
    assert context.records[-1]['ttl'] == 86400
    assert context.records[-1]['expires'] == '2026-01-02T00:00:00+00:00'


def test_correction_telemetry_contains_field_names_without_values(monkeypatch, caplog):
    import logging
    from activities import updateReview
    monkeypatch.setattr(updateReview, 'write_record', lambda record: {'id': record['id']})
    record = {'id': 'case', 'status': 'processing', 'created': '2026-01-01T00:00:00Z',
              'updated': '2026-01-01T00:01:00Z', 'history': [{'event': 'approved', 'actor': 'reviewer'}],
              'corrections': [{'field': 'vendor', 'original': 'ZEBRA-sensitive-before', 'corrected': 'ZEBRA-sensitive-after'}]}
    with caplog.at_level(logging.INFO):
        updateReview.run.build().get_user_function()(record)
    assert 'vendor' in caplog.text
    assert 'ZEBRA-sensitive' not in caplog.text
