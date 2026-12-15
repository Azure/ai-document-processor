"""Exercise an existing synthetic review case; save every response before proceeding."""
import json
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4
import requests
from deployHooks import Commands, azure
from reviewTestSupport import parser, clients, save, utc, bounded_wait

STOP_OBSERVATION_SECONDS = 300


def run(args):
    if args.report.exists():
        raise ValueError('Report already exists; reconcile that case instead of repeating commands')
    api, storage = clients(args)
    before = api.get('reviews/' + args.case)
    required = 'needs_attention' if args.check == 'retry' else 'awaiting_review'
    if before['status'] != required:
        raise ValueError('Case must start in ' + required)
    report = {'utc': utc(), 'check': args.check, 'case_id': args.case, 'before': before, 'commands': []}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open('x', encoding='utf-8') as handle:
        json.dump(report, handle, indent=2)
    values = {'AZURE_SUBSCRIPTION_ID': args.subscription}
    command = Commands(min(args.timeout_seconds, 3600))

    def effect(label, action):
        entry = {'action': label, 'utc': utc(), 'state': 'submitting'}
        report['commands'].append(entry)
        save(args.report, report)
        result = action()
        entry.update(state='acknowledged', finished_utc=utc())
        save(args.report, report)
        return result

    def post(route, body, expected):
        try:
            response = effect(route, lambda: api.request('POST', 'reviews/' + args.case + '/' + route, body))
        except requests.ReadTimeout:
            if args.check != 'restart' or route != 'decision':
                raise
            report['commands'][-1].update(state='response_unknown', transport_error='ReadTimeout')
            save(args.report, report)
            print('Approval response timed out. Reading the same case without resending.', flush=True)
            return
        report['commands'][-1]['http_status'] = response.status_code
        report['commands'][-1]['response_body'] = response.text
        save(args.report, report)
        if response.status_code != expected:
            raise RuntimeError(f'{route} returned {response.status_code}, expected {expected}; reconcile before retry')
        if response.status_code == 202 and response.json().get('confirmation') == 'pending':
            receipt = response.json()
            report['commands'][-1]['state'] = 'accepted_pending_confirmation'
            save(args.report, report)
            print('Command accepted for processing; reading the case for confirmation. No POST retry.', flush=True)
            api.wait_for_command(args.case, receipt['command_id'])
            report['commands'][-1]['state'] = 'confirmation_observed'
            save(args.report, report)

    try:
        report['build_commit'] = azure(command, values, ['functionapp', 'config', 'appsettings', 'list',
            '-g', args.resource_group, '-n', args.app, '--query', "[?name=='BUILD_COMMIT'].value | [0]"])
        if args.check == 'restart':
            # 'az functionapp restart' can leave a Flex Consumption worker running, so stop,
            # observe the stop (a stopped app answers 403), then start.
            effect('stop app', lambda: azure(command, values, ['functionapp', 'stop',
                '-g', args.resource_group, '-n', args.app]))
            stopped_by = min(api.deadline, time.monotonic() + STOP_OBSERVATION_SECONDS)
            while True:
                try:
                    if api.request('GET', 'reviews/' + args.case).status_code == 403:
                        report['stop_observed_utc'] = utc()
                        save(args.report, report)
                        break
                except requests.RequestException:
                    pass
                if time.monotonic() >= stopped_by:
                    break
                time.sleep(min(3, max(0, stopped_by - time.monotonic())))
            effect('start app', lambda: azure(command, values, ['functionapp', 'start',
                '-g', args.resource_group, '-n', args.app]))
            if 'stop_observed_utc' not in report:
                raise RuntimeError('The app was not observed stopping; the restart was not verified')
            # Readiness is read-only and bounded. Never resend a mutation on HTTP uncertainty.
            while True:
                try:
                    if api.get('reviews/' + args.case)['status'] == 'awaiting_review':
                        break
                except (RuntimeError, requests.RequestException):
                    pass
                bounded_wait(api)
        body = {'decision': 'approve', 'actor': 'synthetic-smoke-reviewer'}
        if args.check == 'restart':
            # The server records comments in approval history, including in Entra mode.
            body['comment'] = report['approval_comment'] = 'restart-smoke-' + uuid4().hex
        if args.check == 'correction':
            if not args.corrected:
                raise ValueError('--corrected must name the complete corrected JSON output')
            body['corrected_output'] = json.loads(args.corrected.read_text(encoding='utf-8'))
        elif before.get('content_fingerprint'):
            # A plain approval names the content this check read, as API clients should.
            body['based_on'] = before['content_fingerprint']
        if args.check == 'retry':
            if before.get('failed_step') != 'releaseReview' or not args.repair_container:
                raise ValueError('Retry check needs a releaseReview fault and --repair-container')
            configured = azure(command, values, ['functionapp', 'config', 'appsettings', 'list',
                '-g', args.resource_group, '-n', args.app, '--query', "[?name=='RELEASE_CONTAINER'].value | [0]"])
            if configured != args.repair_container:
                raise ValueError('Repair container must equal the current configured release container')
            effect('create missing release container', lambda: storage.create_container(args.repair_container))
            post('retry', {'actor': 'synthetic-smoke-operator'}, 202)
        elif args.check == 'cancel':
            post('cancel', {'actor': 'synthetic-smoke-operator', 'reason': 'synthetic test'}, 202)
            post('decision', body, 409)
        else:
            post('decision', body, 202)
        expected = 'cancelled' if args.check == 'cancel' else 'completed'
        entry = report['commands'][-1]
        missing_response = entry['state'] == 'response_unknown'
        while True:
            try:
                after = api.get('reviews/' + args.case)
            except (requests.Timeout, requests.ConnectionError):
                if not missing_response:
                    raise
                bounded_wait(api)
                continue
            if after['status'] == expected:
                break
            if after['status'] in ('rejected', 'expired', 'cancelled', 'needs_attention'):
                raise RuntimeError('Unexpected status ' + after['status'])
            bounded_wait(api)
        report['after'] = after
        if after['id'] != before['id']:
            raise RuntimeError('The case identifier changed')
        if missing_response:
            approvals = after.get('approvals', [])
            events = [item for item in after.get('history', []) if item.get('event') == 'approved']
            if (after['id'] != args.case or len(approvals) != 1 or len(events) != 1
                    or events[0].get('comment') != report['approval_comment']
                    or not events[0].get('command_id') or events[0]['command_id'] != approvals[0].get('command_id')):
                raise RuntimeError('Could not match the timed-out approval to this case history; do not resend')
            entry.update(state='confirmed_from_case_history', command_id=events[0]['command_id'], finished_utc=utc())
            save(args.report, report)
        if args.check == 'cancel':
            # The new review flow uses the same output path in silver and gold.
            if storage.get_blob_client(args.gold_container, before['silver_path']).exists():
                raise RuntimeError('Cancelled case has a gold blob')
        else:
            gold = storage.get_blob_client(after['gold_container'], after['gold_path'])
            report['gold'] = json.loads(gold.download_blob().readall())
            if gold.get_blob_properties().metadata.get('case_id') != args.case:
                raise RuntimeError('Gold metadata has a different case identifier')
            if args.check == 'correction':
                original = json.loads(storage.get_blob_client(before['silver_container'], before['silver_path']).download_blob().readall())
                if report['gold'] != body['corrected_output'] or original != before['model_output'] or not after['corrections']:
                    raise RuntimeError('Correction or original-output preservation check failed')
        if args.check == 'retry':
            # Durable history is separate from business history and proves which activities ran.
            key = azure(command, values, ['functionapp', 'keys', 'list', '-g', args.resource_group,
                '-n', args.app, '--query', 'systemKeys.durabletask_extension'], secret=True)
            origin = urlsplit(args.url)
            response = requests.get(f'{origin.scheme}://{origin.netloc}/runtime/webhooks/durabletask/instances/{args.case}',
                params={'showHistory': 'true', 'showHistoryOutput': 'false'}, headers={'x-functions-key': key},
                timeout=min(30, max(1, api.deadline - time.monotonic())), allow_redirects=False)
            if response.status_code != 200:
                raise RuntimeError('Durable history returned HTTP ' + str(response.status_code))
            history = response.json()
            report['durable_history'] = history
            events = history.get('historyEvents', history.get('history', []))
            counts = {name: sum(event.get('FunctionName') == name and event.get('EventType') == 'TaskCompleted'
                               for event in events) for name in ('runDocIntel', 'callAoai')}
            report['activity_completions'] = counts
            if counts != {'runDocIntel': 1, 'callAoai': 1}:
                raise RuntimeError('Extraction and model must each complete exactly once')
        report.update(state='complete', finished_utc=utc())
        print(json.dumps(report, indent=2))
        return 0
    except Exception as error:
        report.update(state='incomplete', error=type(error).__name__ + ': ' + str(error))
        raise
    finally:
        save(args.report, report)


if __name__ == '__main__':
    options = parser(__doc__)
    options.add_argument('--case', required=True, help='ID of an existing synthetic review case')
    options.add_argument('--check', choices=('restart', 'correction', 'retry', 'cancel'), required=True,
                         help='Check to run against the case')
    options.add_argument('--app', required=True, help='Function app name')
    options.add_argument('--resource-group', required=True, help='Resource group of the function app')
    options.add_argument('--corrected', type=Path, help='JSON file with the corrected output (correction check)')
    options.add_argument('--repair-container',
                         help='Missing release container to create before retrying (retry check)')
    options.add_argument('--gold-container', default='gold', help='Release container (default gold)')
    options.add_argument('--report', type=Path, required=True, help='New report file; an existing file is refused')
    try:
        sys.exit(run(options.parse_args()))
    except Exception as error:
        print(f'Smoke check incomplete: {type(error).__name__}: {error}', file=sys.stderr)
        sys.exit(2)
