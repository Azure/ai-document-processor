"""Send metadata only. Never expose a webhook address in errors or history."""
import os
from urllib.parse import quote
import requests
import azure.durable_functions as df
from configuration import Configuration

bp = df.Blueprint()


def deliver(payload, config=None, post=None):
    config = config or Configuration()
    url = config.get_value('REVIEW_NOTIFY_URL', '')
    if not url:
        return {'sent': False, 'disabled': True}
    if not url.startswith('https://'):
        raise RuntimeError('Notification URL is unavailable or not HTTPS')
    post = post or requests.post
    base = 'https://' + os.getenv('WEBSITE_HOSTNAME', 'localhost') + '/api/'
    identifier = quote(payload['case_id'], safe='')
    body = {**payload, 'links': {'case': base + 'reviews/' + identifier,
                                'page': base + 'review?case=' + identifier}}
    try:
        result = post(url, json=body, headers={'Idempotency-Key': payload['notification_id']},
                      timeout=15, allow_redirects=False)
    except requests.RequestException:
        raise RuntimeError('Notification transport failed') from None
    if not 200 <= result.status_code < 300:
        raise RuntimeError('Notification receiver returned HTTP ' + str(result.status_code))
    return {'sent': True}


@bp.function_name(name='notifyReview')
@bp.activity_trigger(input_name='payload')
def run(payload: dict):
    return deliver(payload)
