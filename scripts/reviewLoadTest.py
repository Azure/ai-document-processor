"""One load test with a journal (3,000 documents by default). Recover ambiguous approvals within the same reservation."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit
import uuid
import requests
import yaml
from reviewClient import ReviewClient
from deployHooks import Commands, azure
from reviewTestSupport import parser, clients, save, utc, bounded_wait, run_records, coverage
from loadTestJournal import (CaptureSession, Journal, elapsed, exclusive, expected_names, read_resume,
                             summarize_histories)

COUNT = 3000
MAX_COUNT = 10000


def validate_rules(rules):
    if rules.get('mode') != 'always' or rules.get('approvals_required', 1) != 1 or rules.get('timeout_hours', 72) < 2:
        raise ValueError('Load test requires mode always, one approval and at least two hours before expiry')


def run(args):
    with exclusive(args.journal):
        if getattr(args, 'reconcile_histories', False):
            return reconcile_histories(args)
        return run_locked(args)


def history_reader(args):
    key = azure(Commands(120), {'AZURE_SUBSCRIPTION_ID': args.subscription}, ['functionapp', 'keys', 'list',
        '-g', args.resource_group, '-n', args.app, '--query', 'systemKeys.durabletask_extension'], secret=True)
    origin = urlsplit(args.url)

    def read(instance_id):
        response = requests.get(f'{origin.scheme}://{origin.netloc}/runtime/webhooks/durabletask/instances/{instance_id}',
            params={'showHistory': 'true', 'showHistoryOutput': 'false', 'showInput': 'true'},
            headers={'x-functions-key': key}, timeout=30, allow_redirects=False)
        try:
            body = response.json()
        except ValueError:
            body = {}
        return response.status_code, body
    return read


def reconcile_histories(args, read=None):
    """Count failed activity attempts, including record writes, from each reserved case's Durable history."""
    report = json.loads(args.journal.read_text(encoding='utf-8'))
    for key, value in {'url': args.url, 'function_app': args.app, 'resource_group': args.resource_group,
                       'subscription': args.subscription}.items():
        if report.get(key) != value:
            raise ValueError('Reconciliation target differs from the journal: ' + key)
    read = read or history_reader(args)
    folder = args.journal.with_name(args.journal.stem + '-histories')
    folder.mkdir(exist_ok=True)
    observations = {}
    for upload in report.get('uploads', {}).values():
        identifier = upload.get('case_id')
        if not identifier:
            continue
        status, body = read(identifier)
        raw = folder / (identifier + '.json')
        raw.write_text(json.dumps(body, indent=2), encoding='utf-8')
        observations[identifier] = {'http_status': status, 'body': body if isinstance(body, dict) else {},
                                    'raw_file': str(raw)}
    summary = summarize_histories(report, observations)
    report.update(record_write_failed_attempts=summary['record_write_failed_attempts'],
                  record_write_affected_cases=summary['record_write_affected_cases'],
                  history_reconciliation={'utc': utc(), 'history_folder': str(folder), **summary})
    save(args.journal, report)
    print(json.dumps({key: value for key, value in summary.items() if key != 'input_history_mapping'}, indent=2))
    return 0 if not summary['unresolved_history_names'] else 1


def run_locked(args):
    resume = getattr(args, 'resume', False)
    if args.journal.exists() and not resume:
        raise ValueError('Journal exists. Reconcile its blob names and command receipts; do not start a second load run')
    count = getattr(args, 'count', None)
    if count is None:
        count = json.loads(args.journal.read_text(encoding='utf-8')).get('count') if resume else COUNT
    if not isinstance(count, int) or not 1 <= count <= MAX_COUNT:
        raise ValueError(f'Document count must be 1 through {MAX_COUNT}')
    report = read_resume(args, count) if resume else None
    if not 1 <= args.workers <= 16:
        raise ValueError('Approval workers must be 1 through 16')
    if not 1 <= args.timeout_seconds <= 3600:
        raise ValueError('Each load segment must be bounded to 1 through 3600 seconds')
    api, storage = clients(args)
    rules = yaml.safe_load(storage.get_blob_client('prompts', 'review.yaml').download_blob().readall())['review']
    validate_rules(rules)
    live = azure(Commands(120), {'AZURE_SUBSCRIPTION_ID': args.subscription}, [
        'functionapp', 'config', 'appsettings', 'list', '-g', args.resource_group, '-n', args.app,
        '--query', "[?name=='BUILD_COMMIT' || name=='HUMAN_REVIEW_ENABLED' || name=='RELEASE_CONTAINER'].{name:name,value:value}"])
    settings = {item['name']: item['value'] for item in live}
    if not settings.get('BUILD_COMMIT') or settings.get('HUMAN_REVIEW_ENABLED', '').lower() != 'true' or settings.get('RELEASE_CONTAINER', 'gold') != 'gold':
        raise ValueError('Load test requires a live BUILD_COMMIT, review enabled and release container gold')
    if report and report['build_commit'] != settings['BUILD_COMMIT']:
        raise ValueError('Live BUILD_COMMIT changed since the load reservation')
    run_id = report['run_id'] if report else 'load-' + uuid.uuid4().hex[:12]
    prefix = run_id + '/'
    names = expected_names(run_id, count)
    if report is None:
        report = {'schema': 2, 'run_id': run_id, 'utc': utc(), 'count': count, 'state': 'reserved',
                  'url': args.url, 'storage': args.storage, 'names': names, 'uploads': {}, 'approvals': {},
                  'tenant': args.tenant, 'subscription': args.subscription, 'segments': [], 'errors': [],
                  'record_write_failed_attempts': None, 'record_write_affected_cases': None,
                  'build_commit': settings['BUILD_COMMIT'], 'resource_group': args.resource_group, 'function_app': args.app}
        args.journal.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive reservation precedes every upload. A crash leaves enough names to reconcile.
        with args.journal.open('x', encoding='utf-8') as handle:
            json.dump(report, handle, indent=2)
    journal = Journal(args.journal, report)
    segment = {'started_utc': utc(), 'timeout_seconds': args.timeout_seconds, 'resume': resume}
    report['segments'].append(segment)
    api.session = CaptureSession(api.session, journal)
    journal.save()
    try:
        for index, name in enumerate(names, 1):
            if time.monotonic() >= api.deadline:
                raise TimeoutError('Upload deadline elapsed')
            journal.upload(storage, index, name)
            if index % 25 == 0:
                print(f'Uploaded {index}/{count}', flush=True)
        attention = set(report.get('attention_case_ids', []))
        while 'case_ids' not in report:
            listed = time.monotonic()
            records = run_records(api, prefix)
            report['last_list_seconds'] = time.monotonic() - listed
            check = coverage(records, names)
            attention.update(item['id'] for item in records if item['status'] == 'needs_attention')
            report.update(coverage=check, attention_count=len(attention), attention_case_ids=sorted(attention), state='waiting')
            save(args.journal, report)
            print(f"Waiting coverage {check['case_count']}/{count}; attention {len(attention)}", flush=True)
            if check['duplicates']:
                raise RuntimeError('Duplicate cases detected')
            if not check['missing'] and len(records) == count and all(item['status'] == 'awaiting_review' for item in records):
                break
            if any(item['status'] in ('cancelled', 'expired', 'rejected', 'completed') for item in records):
                raise RuntimeError('A case reached an unexpected terminal state before approval')
            bounded_wait(api, 10)
        if 'case_ids' not in report:
            expected = {entry['case_id'] for entry in report['uploads'].values()}
            if {item['id'] for item in records} != expected:
                raise RuntimeError('Review case IDs differ from reserved source ETags')
            report.update(seconds_to_all_waiting=elapsed(report['utc']), case_ids=sorted(expected))
            save(args.journal, report)
        if set(report['case_ids']) != {entry['case_id'] for entry in report['uploads'].values()}:
            raise ValueError('Reserved case IDs changed')
        records = run_records(api, prefix)
        if coverage(records, names)['missing'] or {item['id'] for item in records} != set(report['case_ids']):
            raise RuntimeError('Case coverage changed before approval continuation')
        if getattr(args, 'until_waiting', False):
            if report['approvals'] or any(record['status'] != 'awaiting_review' for record in records):
                raise RuntimeError('Waiting checkpoint requires all original cases open and zero approval attempts')
            report.update(state='awaiting_approvals', waiting_checkpoint_utc=utc())
            print('All reserved cases are waiting. Continue this journal with --resume to submit approvals.')
            return 0
        report.setdefault('approval_started_utc', utc())
        save(args.journal, report)

        def approve(record):
            remaining = api.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Approval segment deadline elapsed before submission')
            client = ReviewClient(args.url, remaining)
            client.session = CaptureSession(client.session, journal)
            if record['id'] not in report['approvals'] and record['status'] != 'awaiting_review':
                raise RuntimeError('Unsubmitted approval is no longer awaiting review')
            journal.approve(client, record)
            # Pending 202 (or legacy 503) is not completion. Poll state, never resend.

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = [pool.submit(approve, record) for record in records]
            for future in as_completed(futures):
                future.result()
        while True:
            completed = run_records(api, prefix)
            attention.update(item['id'] for item in completed if item['status'] == 'needs_attention')
            report['attention_count'] = len(attention)
            report['attention_case_ids'] = sorted(attention)
            report.update(journal.approval_counts())
            save(args.journal, report)
            print(f"Completed {sum(item['status'] == 'completed' for item in completed)}/{count}; attention {len(attention)}", flush=True)
            if len(completed) == count and all(item['status'] == 'completed' for item in completed):
                break
            bounded_wait(api, 10)
        report['decisions_recorded'] = journal.recorded_decisions(completed)
        blobs = list(storage.get_container_client('gold').list_blobs(name_starts_with=prefix, include=['metadata']))
        released = [blob.metadata.get('case_id') for blob in blobs]
        if len(blobs) != count or set(released) != set(report['case_ids']) or len(set(released)) != count:
            raise RuntimeError(f'Gold count or case ID coverage differs from the {count} submitted documents')
        journal.receipt('gold-list', blobs=[{'name': blob.name, 'metadata': blob.metadata, 'etag': blob.etag} for blob in blobs])
        if 'error' in report:
            # An interrupted segment's error stays in 'errors'; it no longer describes the run.
            report['previous_error'] = report.pop('error')
        report.update(state='complete', gold_count=len(blobs), seconds_to_approve_all=elapsed(report['approval_started_utc']),
                      total_seconds=elapsed(report['utc']), finished_utc=utc(), **journal.approval_counts())
        # API records cannot reveal a failed write before the first record. Collect Durable histories separately.
        report['record_write_observation'] = 'UNKNOWN until all reserved Durable histories are reconciled'
        return 0
    except Exception as error:
        error_text = type(error).__name__ + ': ' + str(error)
        report['errors'].append({'utc': utc(), 'error': error_text})
        report.update(state='incomplete', error=error_text, finished_utc=utc(), **journal.approval_counts())
        raise
    finally:
        segment['finished_utc'] = utc()
        save(args.journal, report)
        print(json.dumps({key: value for key, value in report.items() if key not in ('uploads', 'approvals', 'names', 'case_ids')}, indent=2))


if __name__ == '__main__':
    options = parser(__doc__)
    options.add_argument('--journal', type=Path, default=Path('eval-reports/load.json'),
                         help='Journal file recording the run (default eval-reports/load.json)')
    options.add_argument('--resume', action='store_true', help='Reconcile and continue the run recorded in the journal')
    options.add_argument('--until-waiting', action='store_true',
                         help='Stop after verifying every case is waiting, before submitting approvals')
    options.add_argument('--workers', type=int, default=8, help='Parallel approval workers (default 8)')
    options.add_argument('--count', type=int, default=None,
                         help=f'Documents to upload, 1 through {MAX_COUNT} (default {COUNT}). '
                              'With --resume, defaults to the count recorded in the journal.')
    options.add_argument('--reconcile-histories', action='store_true',
                         help='Read each journal case\'s Durable history and record failed activity and record-write '
                              'attempts in the journal. Uploads and approves nothing. Exit 1 if any history is unresolved.')
    options.add_argument('--app', required=True, help='Function app name')
    options.add_argument('--resource-group', required=True, help='Resource group of the function app')
    try:
        sys.exit(run(options.parse_args()))
    except Exception as error:
        print(f'Load test incomplete: {type(error).__name__}: {error}', file=sys.stderr)
        sys.exit(2)
