"""Review commands under concurrency, replayed by the Durable Functions SDK itself."""
import json
import warnings
import pytest
from durable_replay import Replay
from pipelineUtils import review_flow
from pipelineUtils.review_flow import begin_review, run_step, review_gate, finish_case, CaseEnded

# Bound on new actions in any one episode; a loop that does not suspend exceeds it at once.
MAX_ACTIONS_PER_EPISODE = 12


def flow(rules=None, notify=False):
    rules = {'timeout_hours': 72, **(rules or {})}

    def orchestrator(context):
        ctl = begin_review(context, {'enabled': True, 'rules': rules, 'notify_enabled': notify}, {'title': 'job'})
        try:
            value = yield from run_step(context, ctl, 'extract', {})
            gate = yield from review_gate(context, ctl, value, [{'reason': 'flagged'}])
            if gate['status'] != 'approved':
                return gate['status']
            yield from run_step(context, ctl, 'releaseReview', {'output': gate['output']}, releases=True)
            yield from finish_case(context, ctl, 'completed')
            return 'completed'
        except CaseEnded as ended:
            yield from finish_case(context, ctl, ended.status, ended.command, reason=ended.reason)
            return ended.status
    return orchestrator


class World:
    """Activity results; records every review write."""

    def __init__(self, failures=None):
        self.records, self.failures = [], dict(failures or {})

    def __call__(self, name, payload):
        if self.failures.get(name):
            self.failures[name] -= 1
            raise RuntimeError(f'{name} unavailable')
        if name == 'updateReview':
            self.records.append(payload)
            return {'id': payload['id']}
        if name == 'extract':
            return {'total': 1200}
        return {'released': payload}

    @property
    def record(self):
        return self.records[-1]

    def events(self, *names):
        return [entry for entry in self.record['history'] if not names or entry['event'] in names]


def start(rules=None, failures=None, notify=False):
    world = World(failures)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        replay = Replay(flow(rules, notify), world)
    return replay, world


def approve(actor, command_id, **extra):
    return 'ReviewDecision', {'decision': 'approve', 'actor': actor, 'command_id': command_id, **extra}


def settle(replay):
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        replay.complete_activities()


def deliver(replay, *commands, **options):
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        replay.deliver(*commands, **options)
    settle(replay)


def check_bounded(replay):
    assert replay.error is None
    assert max(replay.actions_per_episode) <= MAX_ACTIONS_PER_EPISODE, replay.actions_per_episode
    # At most a reminder timer and the guard of a repeated wait (see wait_for) per episode.
    assert max(replay.timers_per_episode) <= 2, replay.timers_per_episode
    # No event ever waited for a waiter, so the SDK never queued one for later.
    assert not replay.context.deferred_tasks or all(
        not isinstance(key, str) for key in replay.context.deferred_tasks), replay.context.deferred_tasks


def released(replay):
    return [args for name, args in replay.calls if name == 'releaseReview']


def test_two_approvals_by_one_identity_in_one_batch_then_a_second_approver():
    replay, world = start({'approvals_required': 2})
    settle(replay)
    assert world.record['status'] == 'awaiting_review'
    deliver(replay, approve('one', 'a'), approve('one', 'b'))
    check_bounded(replay)
    assert world.record['status'] == 'awaiting_review'
    assert [a['actor'] for a in world.record['approvals']] == ['one']
    deliver(replay, approve('two', 'c'))
    check_bounded(replay)
    assert replay.done and replay.output == 'completed'
    assert world.record['status'] == 'completed'
    assert [a['actor'] for a in world.record['approvals']] == ['one', 'two']
    skipped = world.events('decision_not_applied')
    assert [(e['command_id'], e['not_applied']) for e in skipped] == [('b', 'already_approved_by_actor')]
    assert [e['command_id'] for e in world.events('approved')] == ['a', 'c']
    assert released(replay) == [{'output': {'total': 1200}}]


def test_two_approvers_in_one_batch_complete_a_two_approval_case():
    replay, world = start({'approvals_required': 2})
    settle(replay)
    deliver(replay, approve('one', 'a'), approve('two', 'b'))
    check_bounded(replay)
    assert replay.output == 'completed'
    assert [a['actor'] for a in world.record['approvals']] == ['one', 'two']
    assert not world.events('decision_not_applied')
    assert released(replay) == [{'output': {'total': 1200}}]


def test_three_required_with_two_in_one_batch():
    replay, world = start({'approvals_required': 3})
    settle(replay)
    deliver(replay, approve('one', 'a'), approve('two', 'b'))
    check_bounded(replay)
    assert world.record['status'] == 'awaiting_review'
    assert len(world.record['approvals']) == 2
    deliver(replay, approve('three', 'c'))
    check_bounded(replay)
    assert replay.output == 'completed'
    assert [a['actor'] for a in world.record['approvals']] == ['one', 'two', 'three']


def test_approval_beyond_the_required_count_is_recorded_as_not_applied():
    replay, world = start({'approvals_required': 2})
    settle(replay)
    deliver(replay, approve('one', 'a'), approve('two', 'b'), approve('three', 'c'))
    check_bounded(replay)
    assert replay.output == 'completed'
    assert [a['actor'] for a in world.record['approvals']] == ['one', 'two']
    assert [(e['command_id'], e['not_applied']) for e in world.events('decision_not_applied')] == [
        ('c', 'not_awaiting_review')]


def test_approve_then_cancel_in_one_batch_cancels_before_release():
    replay, world = start()
    settle(replay)
    deliver(replay, approve('one', 'a'), ('ReviewCancel', {'actor': 'operator', 'command_id': 'x'}))
    check_bounded(replay)
    assert replay.output == 'cancelled'
    assert released(replay) == []
    assert [e['event'] for e in world.events()][-2:] == ['approved', 'cancelled']
    assert world.events('cancelled')[0]['command_id'] == 'x'


def test_cancel_then_approve_in_one_batch_ends_cancelled_without_the_approval():
    replay, world = start()
    settle(replay)
    deliver(replay, ('ReviewCancel', {'actor': 'operator', 'command_id': 'x'}), approve('one', 'a'))
    check_bounded(replay)
    assert replay.output == 'cancelled'
    assert released(replay) == []
    assert world.record['approvals'] == []
    # The approval reached the case after its closing write began: the terminal status
    # is the answer for a client polling for it.
    assert 'a' not in [e.get('command_id') for e in world.events()]


def test_commands_arriving_during_a_write_are_handled_in_arrival_order():
    replay, world = start({'approvals_required': 2})
    settle(replay)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        replay.deliver(approve('one', 'a'))
        # A second approval and a cancel arrive while the first approval is being written.
        replay.deliver(approve('two', 'b'), ('ReviewCancel', {'actor': 'operator', 'command_id': 'x'}))
    settle(replay)
    check_bounded(replay)
    # The approval completes the review; the cancel then stops the release.
    assert replay.output == 'cancelled'
    assert [a['actor'] for a in world.record['approvals']] == ['one', 'two']
    assert [e['event'] for e in world.events()][-3:] == ['approved', 'approved', 'cancelled']
    assert released(replay) == []


def test_two_retries_in_one_batch_retry_once():
    replay, world = start(failures={'extract': 5})
    settle(replay)
    assert world.record['status'] == 'needs_attention'
    retry = lambda command_id: ('ReviewRetry', {'actor': 'operator', 'command_id': command_id})  # noqa: E731
    deliver(replay, retry('r1'), retry('r2'))
    check_bounded(replay)
    assert world.record['status'] == 'awaiting_review'
    assert [name for name, _ in replay.calls].count('extract') == 6
    assert [e['command_id'] for e in world.events('retry')] == ['r1']
    assert [(e['command_id'], e['not_applied']) for e in world.events('retry_not_applied')] == [
        ('r2', 'not_needs_attention')]
    deliver(replay, approve('one', 'a'))
    assert replay.output == 'completed'


def test_decision_while_the_release_runs_is_recorded_and_the_case_completes():
    replay, world = start()
    settle(replay)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        replay.deliver(approve('one', 'a'))
        # Complete only the review write, so the release is running.
        replay.complete_activities(skip=('releaseReview',))
    assert [name for _, name, _ in replay.pending()[0]] == ['releaseReview']
    deliver(replay, approve('two', 'b'))
    check_bounded(replay)
    assert replay.output == 'completed'
    assert [a['actor'] for a in world.record['approvals']] == ['one']
    assert [(e['command_id'], e['not_applied']) for e in world.events('decision_not_applied')] == [
        ('b', 'not_awaiting_review')]
    assert released(replay) == [{'output': {'total': 1200}}]


def test_cancel_while_the_release_runs_is_recorded_as_too_late():
    replay, world = start()
    settle(replay)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        replay.deliver(approve('one', 'a'))
        replay.complete_activities(skip=('releaseReview',))
    deliver(replay, ('ReviewCancel', {'actor': 'operator', 'command_id': 'x'}), with_activities=True)
    check_bounded(replay)
    assert replay.output == 'completed'
    assert [e['event'] for e in world.events()][-2:] == ['cancel_too_late', 'completed']


def test_decisions_during_the_opening_notification_retries_are_all_handled():
    # Commands can arrive after the record says awaiting_review but before the gate waits.
    replay, world = start({'approvals_required': 2}, failures={'notifyReview': 2}, notify=True)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        while not any(name == 'notifyReview' for _, name, _ in replay.pending()[0]):
            replay.episode(replay.activity_events())
        replay.deliver(approve('one', 'a'), with_activities=True)
        replay.deliver(approve('one', 'b'), with_activities=True)
    settle(replay)
    check_bounded(replay)
    assert [a['actor'] for a in world.record['approvals']] == ['one']
    assert [e['command_id'] for e in world.events('decision_not_applied')] == ['b']
    deliver(replay, approve('two', 'c'))
    check_bounded(replay)
    assert replay.output == 'completed'


def test_identical_command_delivered_twice_counts_once():
    replay, world = start({'approvals_required': 2})
    settle(replay)
    deliver(replay, approve('one', 'a'), approve('one', 'a'))
    check_bounded(replay)
    assert [a['actor'] for a in world.record['approvals']] == ['one']
    assert [e.get('command_id') for e in world.events()].count('a') == 1
    deliver(replay, approve('two', 'b'))
    assert replay.output == 'completed'


def test_reminders_and_expiry_still_use_timers():
    replay, world = start({'timeout_hours': 30, 'remind_every_hours': 24})
    settle(replay)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        replay.fire_next_timer()
        replay.complete_activities()
        assert world.events()[-1]['event'] == 'reminder'
        replay.fire_next_timer()
        replay.complete_activities()
    check_bounded(replay)
    assert replay.output == 'expired'


@pytest.mark.parametrize('commands,status', [
    ([approve('one', 'a')], 'completed'),
    ([('ReviewDecision', {'decision': 'reject', 'actor': 'one', 'command_id': 'a'})], 'rejected'),
    ([('ReviewCancel', {'actor': 'operator', 'command_id': 'x'})], 'cancelled')])
def test_orchestration_ends_when_the_closing_write_completes(commands, status):
    # History reconciliation needs a finished instance as soon as the record is terminal.
    replay, world = start()
    settle(replay)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        replay.deliver(*commands)
        def closing_write_pending():
            return any(name == 'updateReview' and json.loads(payload)['status'] == status
                       for _, name, payload in replay.pending()[0])
        while not closing_write_pending():
            replay.episode(replay.activity_events())
        assert not replay.done
        # The episode that completes the closing write also completes the orchestration.
        replay.episode(replay.activity_events())
    assert replay.done and replay.output == status
    assert world.record['status'] == status


class RedeliveringContext:
    """A context whose waits all return one command at once, as a redelivery loop would."""

    instance_id = 'case-1'

    def __init__(self):
        self.created = 0

    def wait_for_external_event(self, name):
        self.created += 1
        command = {'decision': 'approve', 'actor': 'one', 'command_id': 'a'} if name == 'ReviewDecision' else None
        return type('Wait', (), {'is_completed': command is not None, 'result': command})()


def test_repeated_redelivery_closes_the_wait_instead_of_looping():
    context = RedeliveringContext()
    ctl = {'enabled': True, 'inbox': [], 'delivered': {}, 'phase': 'gate',
           'waits': {name: context.wait_for_external_event(name) for name in review_flow.COMMANDS}}
    for _ in range(review_flow.REDELIVERY_LIMIT + 5):
        review_flow.collect(context, ctl)
    assert ctl['waits']['ReviewDecision'] is None
    assert ctl['inbox'] == [('ReviewDecision', {'decision': 'approve', 'actor': 'one', 'command_id': 'a'})]
    assert context.created == 3 + review_flow.REDELIVERY_LIMIT


@pytest.mark.parametrize('version', ['1.7.0'])
def test_the_sdk_version_these_tests_replay_with_is_the_pinned_one(version):
    from importlib.metadata import version as installed
    from pathlib import Path
    pinned = [line for line in (Path(__file__).resolve().parents[1] / 'requirements.txt').read_text().splitlines()
              if line.startswith('azure-functions-durable')]
    assert pinned == [f'azure-functions-durable=={version}']
    assert installed('azure-functions-durable') == version


def test_cancel_and_retry_comments_are_kept_in_history():
    replay, world = start(failures={'extract': 5})
    settle(replay)
    deliver(replay, ('ReviewRetry', {'actor': 'operator', 'command_id': 'r1', 'comment': 'quota restored'}))
    deliver(replay, ('ReviewCancel', {'actor': 'operator', 'command_id': 'x', 'reason': 'duplicate',
                                      'comment': 'sent twice by the supplier'}))
    assert replay.output == 'cancelled'
    assert world.events('retry')[0]['comment'] == 'quota restored'
    cancelled = world.events('cancelled')[0]
    assert (cancelled['actor'], cancelled['command_id'], cancelled['comment']) == (
        'operator', 'x', 'sent twice by the supplier')
    assert world.record['reason'] == 'duplicate'


def test_cancel_without_a_comment_adds_no_comment_field():
    replay, world = start()
    settle(replay)
    deliver(replay, ('ReviewCancel', {'actor': 'operator', 'command_id': 'x', 'comment': ''}))
    assert 'comment' not in world.events('cancelled')[0]


# The host model in durable_replay raises HostParked in any of these if an action can
# be left incomplete while later work waits behind it: the case would stall with no error.

def test_first_of_two_approvals_is_written_without_waiting_for_a_reminder():
    replay, world = start({'approvals_required': 2})
    settle(replay)
    deliver(replay, approve('one', 'a'))
    check_bounded(replay)
    assert [a['actor'] for a in world.record['approvals']] == ['one']
    assert world.record['status'] == 'awaiting_review'
    deliver(replay, approve('two', 'b'))
    assert replay.output == 'completed'


def test_a_command_arriving_during_a_save_does_not_hold_back_the_next_step():
    replay, world = start()
    settle(replay)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        replay.deliver(approve('one', 'a'))
        assert [name for _, name, _ in replay.pending()[0]] == ['updateReview']
        # A second decision arrives while the approval is being written.
        replay.deliver(approve('two', 'b'))
    settle(replay)
    check_bounded(replay)
    assert replay.output == 'completed'
    assert [(e['command_id'], e['not_applied']) for e in world.events('decision_not_applied')] == [
        ('b', 'not_awaiting_review')]


def test_a_command_the_gate_ignores_while_the_reminder_is_pending_does_not_stall_it():
    replay, world = start()
    settle(replay)
    # A retry outside needs_attention does not end the wait; the gate waits again.
    deliver(replay, ('ReviewRetry', {'actor': 'operator', 'command_id': 'r'}))
    deliver(replay, ('ReviewRetry', {'actor': 'operator', 'command_id': 'r'}))
    deliver(replay, approve('one', 'a'))
    check_bounded(replay)
    assert replay.output == 'completed'
    assert [(e['command_id'], e['not_applied']) for e in world.events('retry_not_applied')] == [
        ('r', 'not_needs_attention')]


def test_commands_do_not_postpone_the_reminder_or_the_deadline():
    from datetime import datetime, timedelta
    replay, world = start({'approvals_required': 3, 'timeout_hours': 30, 'remind_every_hours': 24})
    settle(replay)
    opened = datetime.fromisoformat(world.events('opened')[0]['utc'])
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        # Approvals arrive during the first day; each one ends the current reminder timer.
        for actor in ('one', 'two'):
            replay.episode([replay.raised(*approve(actor, actor))], advance=timedelta(hours=6))
            replay.complete_activities()
        replay.fire_next_timer()
        replay.complete_activities()
        reminder = datetime.fromisoformat(world.events('reminder')[0]['utc'])
        assert timedelta(hours=24) <= reminder - opened < timedelta(hours=24, seconds=10)
        replay.fire_next_timer()
        replay.complete_activities()
    check_bounded(replay)
    assert replay.output == 'expired'
    assert len(world.events('reminder')) == 1
    closed = datetime.fromisoformat(world.record['updated'])
    assert timedelta(hours=30) <= closed - opened < timedelta(hours=30, seconds=10)


def test_correction_race_releases_only_content_two_people_approved():
    from pipelineUtils.field_diff import content_fingerprint
    replay, world = start({'approvals_required': 2})
    settle(replay)
    # A correction and a plain approval of the model output arrive together.
    deliver(replay, approve('one', 'a', corrected_output={'total': 1300}),
            approve('two', 'b', based_on=content_fingerprint(None)))
    check_bounded(replay)
    assert [(e['command_id'], e['not_applied']) for e in world.events('decision_not_applied')] == [('b', 'content_changed')]
    assert world.record['status'] == 'awaiting_review'
    assert [a['actor'] for a in world.record['approvals']] == ['one']
    deliver(replay, approve('two', 'c', based_on=content_fingerprint(world.record['proposed_output'])))
    check_bounded(replay)
    assert replay.output == 'completed'
    assert released(replay) == [{'output': {'total': 1300}}]
    assert [a['actor'] for a in world.record['approvals']] == ['one', 'two']
