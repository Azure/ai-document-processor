import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import pytest
import azure.durable_functions as df
from maintenance import cleanup


def test_cleanup_removes_only_old_finished_instances_and_preserves_waiters():
    now = datetime(2026, 1, 10, tzinfo=timezone.utc)
    old = now - timedelta(days=3)
    states = [SimpleNamespace(instance_id='finished', runtime_status=df.OrchestrationRuntimeStatus.Completed, last_updated_time=old),
              SimpleNamespace(instance_id='waiting', runtime_status=df.OrchestrationRuntimeStatus.Running, last_updated_time=old),
              SimpleNamespace(instance_id='just-finished', runtime_status=df.OrchestrationRuntimeStatus.Completed, last_updated_time=now)]
    class Client:
        async def get_status_by(self, **kwargs):
            assert df.OrchestrationRuntimeStatus.Running not in kwargs['runtime_status']
            return list(states)
        async def purge_instance_history(self, identifier):
            states[:] = [state for state in states if state.instance_id != identifier]
            return SimpleNamespace(instances_deleted=1)
    result = asyncio.run(cleanup(Client(), 1, now))
    assert result['purged'] == ['finished']
    assert {state.instance_id for state in states} == {'waiting', 'just-finished'}


def test_cleanup_off_and_minimum_retention():
    assert asyncio.run(cleanup(None, 0))['disabled']
    with pytest.raises(ValueError, match='HISTORY_RETENTION_DAYS'):
        asyncio.run(cleanup(None, .01))
