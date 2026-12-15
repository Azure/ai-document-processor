import json
import logging
import azure.durable_functions as df
from pipelineUtils.review_store import write_record

bp = df.Blueprint()


@bp.function_name(name='updateReview')
@bp.activity_trigger(input_name='record')
def run(record: dict):
    result = write_record(record)
    event = record['history'][-1]
    log = {'case_id': record['id'], 'event': event['event'], 'status': record['status'],
           'actor': event.get('actor'), 'utc': record['updated'], 'created': record['created']}
    if event['event'] == 'approved':
        log['corrected_fields'] = [item['field'] for item in record.get('corrections', [])]
    logging.info(json.dumps(log))
    if event['event'] == 'retry':
        logging.info('Retry attempt requested for activity %s in case %s', record['failure']['step'], record['id'])
    return result
