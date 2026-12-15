"""Run an orchestrator function through the Durable Functions Python SDK's own replay engine.

Each episode rebuilds the orchestration from the full history, exactly as the
Functions host does: a fresh DurableOrchestrationContext and TaskOrchestrationExecutor
replay every recorded event and then process the new ones. The harness plays the
part of the Durable extension: it reads the tasks the orchestrator left open,
decides what happens next (activity results, timers firing, external events) and
appends those events as a new episode.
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


def count_actions(actions, kind):
    total = 0
    for action in actions:
        if action.action_type == kind:
            total += 1
        total += count_actions(getattr(action, 'compound_tasks', None) or [], kind)
    return total


class Replay:
    """One orchestration instance driven episode by episode."""

    def __init__(self, orchestrator, activity, input_=None, instance_id='case-1'):
        self.orchestrator, self.activity, self.instance_id = orchestrator, activity, instance_id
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
        return self.state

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
