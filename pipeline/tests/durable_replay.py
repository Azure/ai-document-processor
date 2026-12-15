"""Run an orchestrator function through the Durable Functions Python SDK's own replay engine.

Each episode rebuilds the orchestration from the full history, exactly as the
Functions host does: a fresh DurableOrchestrationContext and TaskOrchestrationExecutor
replay every recorded event and then process the new ones. The harness plays the
part of the Durable extension: it reads the tasks the orchestrator left open,
decides what happens next (activity results, timers firing, external events) and
appends those events as a new episode.

After every episode the harness also models the host side of the out-of-process
protocol (Durable extension, replay schema V2): the extension receives the whole
action list and awaits the top-level actions strictly in order. It schedules an
activity or timer only when it reaches the action that contains it, and a WhenAny
action completes only through one of its own children. The SDK leaves a task out
of a compound action once it was part of an earlier one, so an orchestrator can
move on while the host is still parked on an earlier action. If that earlier
action can never complete, the host never schedules the later work: the case
stalls with no error. The host also numbers the timers of its own retries
(call_activity_with_retry) when it schedules them, while the SDK numbers them when
it replays their events; a retry still running in an earlier action while later
actions hold timers or activities lets the two numberings disagree. See
host_parked() and HostParked.
"""
from datetime import datetime, timedelta, timezone
import json
from azure.durable_functions.models.DurableOrchestrationContext import DurableOrchestrationContext
from azure.durable_functions.models.TaskOrchestrationExecutor import TaskOrchestrationExecutor
from azure.durable_functions.models.Task import RetryAbleTask, TaskState
from azure.durable_functions.models.actions.ActionType import ActionType
from azure.durable_functions.models.actions.CallActivityAction import CallActivityAction
from azure.durable_functions.models.actions.CallActivityWithRetryAction import CallActivityWithRetryAction
from azure.durable_functions.models.actions.CreateTimerAction import CreateTimerAction
from azure.durable_functions.models.actions.WaitForExternalEventAction import WaitForExternalEventAction
from azure.durable_functions.models.history.HistoryEventType import HistoryEventType as Event
from azure.durable_functions.models.utils.df_serialization import df_dumps

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


class HostParked(AssertionError):
    """The host is parked on an action while later work it would schedule waits behind it."""


def count_actions(actions, kind):
    total = 0
    for action in actions:
        if action.action_type == kind:
            total += 1
        total += count_actions(getattr(action, 'compound_tasks', None) or [], kind)
    return total


class Replay:
    """One orchestration instance driven episode by episode."""

    def __init__(self, orchestrator, activity, input_=None, instance_id='case-1', check_host=True):
        self.orchestrator, self.activity, self.instance_id = orchestrator, activity, instance_id
        self.check_host, self.tasks = check_host, {}
        self.input = json.dumps(input_ if input_ is not None else {})
        self.now = START
        self.history = [self.event(Event.ORCHESTRATOR_STARTED),
                        self.event(Event.EXECUTION_STARTED, Name='flow', Input=self.input, Version='')]
        self.episodes, self.calls, self.actions_per_episode, self.timers_per_episode = 0, [], [], []
        self.state, self.context = None, None
        self.run()

    def event(self, kind, **fields):
        return {'EventType': int(kind), 'EventId': -1, 'IsPlayed': False,
                'Timestamp': self.now.isoformat(), **fields}

    def run(self):
        """Replay the whole history with a fresh context, as each host invocation does."""
        previous = len(self.context._actions[0]) if self.context else 0
        previous_timers = count_actions(self.context._actions[0], ActionType.CREATE_TIMER) if self.context else 0
        for item in self.history:
            item['IsPlayed'] = True
        # Events of the episode being processed are new.
        last = max(i for i, item in enumerate(self.history) if item['EventType'] == Event.ORCHESTRATOR_STARTED)
        for item in self.history[last:]:
            item['IsPlayed'] = False
        self.context = DurableOrchestrationContext(
            history=self.history, instanceId=self.instance_id, isReplaying=False,
            parentInstanceId=None, input=self.input, upperSchemaVersion=1)
        self.tasks = {}
        generate = self.context._generate_task

        def track(*args, **kwargs):
            # Remember which task backs each action, to read its state when modelling the host.
            task = generate(*args, **kwargs)
            leaf = task.children[0] if isinstance(task, RetryAbleTask) else task
            self.tasks[id(leaf.action_repr)] = task
            return task
        self.context._generate_task = track
        executor = TaskOrchestrationExecutor()
        try:
            self.state = json.loads(executor.execute(self.context, self.context.histories, self.orchestrator))
        except Exception as error:
            # The SDK raises when the orchestrator function failed.
            self.state = {'isDone': False, 'error': str(error)}
        actions = self.context._actions[0]
        self.actions_per_episode.append(len(actions) - previous)
        self.timers_per_episode.append(count_actions(actions, ActionType.CREATE_TIMER) - previous_timers)
        self.episodes += 1
        if self.check_host and not self.state.get('error'):
            parked = self.host_parked()
            if parked:
                raise HostParked(parked)
        return self.state

    def action_done(self, action):
        """Whether the host would see this action as complete, given the history so far."""
        children = getattr(action, 'compound_tasks', None)
        if action.action_type == ActionType.WHEN_ANY:
            return any(self.action_done(child) for child in children)
        if action.action_type == ActionType.WHEN_ALL:
            return all(self.action_done(child) for child in children)
        if isinstance(action, CreateTimerAction) and action.is_cancelled:
            return True
        task = self.tasks.get(id(action))
        return task is not None and task.state is not TaskState.RUNNING

    def leaves(self, action):
        children = getattr(action, 'compound_tasks', None)
        if children is None:
            return [action]
        return [leaf for child in children for leaf in self.leaves(child)]

    def pending_leaves(self, action, kinds):
        """Leaf actions of these kinds that have not completed (a cancelled timer counts as completed)."""
        children = getattr(action, 'compound_tasks', None)
        if children is not None:
            return [leaf for child in children for leaf in self.pending_leaves(child, kinds)]
        return [action] if isinstance(action, kinds) and not self.action_done(action) else []

    def host_position(self):
        """Index of the first top-level action the host is still awaiting, or None if none."""
        actions = self.context._actions[0]
        return next((i for i, action in enumerate(actions) if not self.action_done(action)), None)

    def host_parked(self):
        """Describe a state in which the host cannot reach work the orchestrator is waiting for.

        The host may lag behind the orchestrator, but only on an action it can finish by
        itself: one holding an activity or a timer that will complete. It must never be
        parked on an action that only a command could complete while later actions wait,
        and the orchestrator must never wait on an activity the host has not reached.
        When the orchestration has returned, the host must be able to finish every action.
        """
        actions = self.context._actions[0]
        position = self.host_position()
        if position is None:
            return None
        if self.done:
            return f'orchestration returned while the host is parked on action {position} of {len(actions)}'
        activities = (CallActivityAction, CallActivityWithRetryAction)
        later = actions[position + 1:]
        retrying = [i for i, action in enumerate(actions) if self.pending_leaves(action, (CallActivityWithRetryAction,))]
        numbered = [i for i, action in enumerate(actions)
                    if any(isinstance(leaf, (*activities, CreateTimerAction)) for leaf in self.leaves(action))]
        if retrying and any(i > retrying[0] for i in numbered):
            # The host numbers its retry timers when it schedules them; the SDK numbers them
            # when it replays their events, after anything yielded in between.
            return (f'host-side retry in action {retrying[0]} while later actions hold timers or activities '
                    f'the host would number differently (episode {self.episodes})')
        unreached = [position + 1 + i for i, action in enumerate(later) if self.pending_leaves(action, activities)]
        if unreached:
            return (f'host parked on action {position}; activities in actions {unreached} are not scheduled '
                    f'(episode {self.episodes})')
        if later and not self.pending_leaves(actions[position], (*activities, CreateTimerAction)):
            return (f'host parked on action {position}, which only a command can complete, with '
                    f'{len(later)} later actions (episode {self.episodes})')
        return None

    @property
    def done(self):
        return bool(self.state.get('isDone'))

    @property
    def output(self):
        return self.state.get('output')

    @property
    def error(self):
        return self.state.get('error')

    def open_tasks(self):
        found = []
        for value in self.context.open_tasks.values():
            for task in (value if isinstance(value, list) else [value]):
                if task.state is TaskState.RUNNING:
                    found.append(task)
        return found

    def pending(self):
        """Classify the open tasks: activities, timers and external-event waits."""
        activities, timers, waits = [], [], []
        for task in self.open_tasks():
            action = task._get_action()
            parent = task.parent
            if isinstance(action, (CallActivityAction, CallActivityWithRetryAction)):
                activities.append((task.id, action.function_name, action.input_))
            elif isinstance(action, CreateTimerAction):
                timers.append((task.id, action.fire_at))
            elif isinstance(action, WaitForExternalEventAction):
                waits.append(task.id)
            elif isinstance(parent, RetryAbleTask) and parent.is_waiting_on_timer:
                timers.append((task.id, self.now + timedelta(seconds=5)))
            elif isinstance(parent, RetryAbleTask):
                retried = parent.actions
                activities.append((task.id, retried.function_name, retried.input_))
        return sorted(activities), sorted(timers, key=lambda x: (x[1], x[0])), waits

    def episode(self, events, advance=timedelta(seconds=1)):
        """Append one episode with the given new events and replay."""
        assert not self.done and not self.error, self.error
        self.now += advance
        self.history.append(self.event(Event.ORCHESTRATOR_STARTED))
        self.history.extend(events)
        self.history.append(self.event(Event.ORCHESTRATOR_COMPLETED))
        return self.run()

    def activity_events(self, only=None, skip=()):
        events = []
        for task_id, name, payload in self.pending()[0]:
            if name in skip or (only and name not in only):
                continue
            arguments = json.loads(payload) if isinstance(payload, str) else payload
            self.calls.append((name, arguments))
            try:
                result = self.activity(name, arguments)
            except Exception as error:
                events.append(self.event(Event.TASK_FAILED, TaskScheduledId=task_id,
                                         Reason=f"Activity function '{name}' failed: {error}", Details=''))
                continue
            events.append(self.event(Event.TASK_COMPLETED, TaskScheduledId=task_id, Result=df_dumps(result)))
        return events

    def raised(self, name, body):
        # The Python Durable client sends the event body as a JSON string.
        return self.event(Event.EVENT_RAISED, Name=name, Input=json.dumps(json.dumps(body)))

    def complete_activities(self, skip=(), limit=200):
        """Complete open activities, one episode at a time, until none are left to run."""
        for _ in range(limit):
            if self.done or self.error:
                return
            events = self.activity_events(skip=skip)
            if not events:
                timers = [t for t in self.pending()[1] if t[1] <= self.now + timedelta(seconds=5)]
                if not timers:
                    return
                # Retry back-off timers fire on their own.
                self.now = max(self.now, timers[0][1])
                self.episode([self.event(Event.TIMER_FIRED, TimerId=timers[0][0], FireAt=timers[0][1].isoformat())])
                continue
            self.episode(events)
        raise AssertionError('activities did not settle')

    def deliver(self, *commands, with_activities=False, skip=()):
        """Deliver commands in one episode, optionally with completions of the running activities."""
        events = [self.raised(name, body) for name, body in commands]
        if with_activities:
            events.extend(self.activity_events(skip=skip))
        self.episode(events)

    def fire_next_timer(self):
        timers = self.pending()[1]
        assert timers, 'no timer is open'
        task_id, fire_at = timers[0]
        self.now = max(self.now, fire_at)
        self.episode([self.event(Event.TIMER_FIRED, TimerId=task_id, FireAt=fire_at.isoformat())], advance=timedelta(0))
