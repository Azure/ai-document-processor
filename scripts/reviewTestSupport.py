"""Explicit CLI identity and durable local journals for live review checks."""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import time
from reviewClient import ReviewClient, verify_cli


def parser(description):
    result = argparse.ArgumentParser(description=description)
    for name, env, text in (('url', 'REVIEW_URL', 'Review API base URL ending in /api'),
                            ('tenant', 'AZURE_TENANT_ID', 'Expected Azure CLI tenant ID'),
                            ('subscription', 'AZURE_SUBSCRIPTION_ID', 'Expected Azure CLI subscription ID'),
                            ('storage', 'AZURE_STORAGE_ACCOUNT', 'Data storage account name')):
        result.add_argument('--' + name, default=os.getenv(env), required=not bool(os.getenv(env)),
                            help=f'{text}. Defaults to ${env}; required when that is unset.')
    result.add_argument('--timeout-seconds', type=int, default=3600,
                        help='Overall deadline in seconds (default 3600)')
    result.epilog = ('Authenticate the review API with exactly one of the FUNCTION_KEY or '
                     'REVIEW_ACCESS_TOKEN environment variables.')
    return result


def clients(args):
    from azure.identity import AzureCliCredential
    from azure.storage.blob import BlobServiceClient
    verify_cli(args.tenant, args.subscription)
    api = ReviewClient(args.url, args.timeout_seconds)
    storage = BlobServiceClient(f'https://{args.storage}.blob.core.windows.net',
        credential=AzureCliCredential(subscription=args.subscription, process_timeout=90),
        connection_timeout=15, read_timeout=30, retry_total=0)
    return api, storage


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8') as handle:
        handle.write(json.dumps(data, indent=2) + '\n')
        handle.flush()
        os.fsync(handle.fileno())
    # On Windows a reader can briefly prevent atomic replacement of either file.
    for attempt in range(7):
        try:
            temporary.replace(path)
            return
        except PermissionError as error:
            if getattr(error, 'winerror', None) not in (5, 32, 33) or attempt == 6:
                raise
            time.sleep(0.05 * 2**attempt)


def bounded_wait(api, seconds=3):
    remaining = api.deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError('Review verification deadline elapsed')
    time.sleep(min(seconds, remaining))


def run_records(api, prefix, statuses=('awaiting_review', 'needs_attention', 'processing', 'completed', 'cancelled', 'expired', 'rejected')):
    found = {}
    for status in statuses:
        for record in api.records(status):
            if record.get('document_name', '').startswith(prefix):
                found[record['id']] = record
    return list(found.values())


def coverage(records, names):
    by_name = {name: [] for name in names}
    for record in records:
        if record.get('document_name') in by_name:
            by_name[record['document_name']].append(record['id'])
    return {'missing': [name for name, ids in by_name.items() if not ids],
            'duplicates': {name: ids for name, ids in by_name.items() if len(ids) != 1 and ids},
            'case_count': len({record['id'] for record in records})}
