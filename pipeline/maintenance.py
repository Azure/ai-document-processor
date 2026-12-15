"""Bounded daily cleanup. Only terminal instances older than the retention qualify."""
from datetime import datetime, timedelta, timezone
import json
import logging
import azure.durable_functions as df
from configuration import Configuration

bp = df.Blueprint()
FINISHED = [df.OrchestrationRuntimeStatus.Completed, df.OrchestrationRuntimeStatus.Failed,
            df.OrchestrationRuntimeStatus.Canceled, df.OrchestrationRuntimeStatus.Terminated]


async def cleanup(client, days, now=None, max_batches=20):
    if days == 0:
        return {'purged': [], 'disabled': True}
    if not isinstance(days, int) or days < 1:
        raise ValueError('HISTORY_RETENTION_DAYS must be 0 or a whole number of at least 1')
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    purged = []
    for _ in range(max_batches):
        states = await client.get_status_by(created_time_from=datetime(1970, 1, 1, tzinfo=timezone.utc),
                                            created_time_to=cutoff, runtime_status=FINISHED)
        count = 0
        for state in states:
            # Creation-age filtering alone would purge a recently finished long wait.
            updated = state.last_updated_time
            if not updated or state.runtime_status not in FINISHED:
                continue
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=timezone.utc)
            if updated > cutoff:
                continue
            result = await client.purge_instance_history(state.instance_id)
            if result.instances_deleted:
                purged.append(state.instance_id)
                count += 1
        if not count:
            return {'purged': purged, 'deferred_first_page': len(states)}
    return {'purged': purged, 'batch_limit_reached': True}


@bp.function_name(name='cleanupHistory')
@bp.timer_trigger(schedule='0 0 3 * * *', arg_name='timer', run_on_startup=False, use_monitor=True)
@bp.durable_client_input(client_name='client')
async def run(timer, client):
    days = int(Configuration().get_value('HISTORY_RETENTION_DAYS', '0'))
    result = await cleanup(client, days)
    logging.info(json.dumps({'event': 'history_cleanup', 'purged_count': len(result['purged']),
                             'deferred_first_page': result.get('deferred_first_page', 0),
                             'batch_limit_reached': result.get('batch_limit_reached', False)}))
