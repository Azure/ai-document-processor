"""Noninteractive deployment hooks. Failures are reported; no automatic rollback."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pipeline'))
from pipelineUtils.blob_trigger import blob_trigger_source  # noqa: E402


class Commands:
    def __init__(self, seconds):
        if not 1 <= seconds <= 3600:
            raise ValueError('Hook timeout must be between 1 and 3600 seconds')
        self.deadline = time.monotonic() + seconds

    def run(self, words, secret=False):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Hook deadline elapsed')
        try:
            result = subprocess.run([shutil.which(words[0]) or words[0], *words[1:]], cwd=ROOT,
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=min(remaining, 900))
        except subprocess.TimeoutExpired:
            raise TimeoutError('Hook subprocess timed out; reconcile the operation before retrying') from None
        if result.returncode:
            # Azure can echo a signed webhook URL in its diagnostics.
            detail = '' if secret else (result.stderr or '').strip()
            raise RuntimeError(f'{words[0]} failed with exit {result.returncode}. {detail}')
        return result.stdout


def environment(command, require_outputs=True):
    selected = os.getenv('AZURE_ENV_NAME')
    if not selected:
        raise ValueError('AZURE_ENV_NAME must select an existing environment')
    values = json.loads(command.run(['azd', 'env', 'get-values', '--environment', selected,
                                     '--output', 'json', '--no-prompt'], secret=True))
    if not require_outputs:
        return values
    required = ('AZURE_TENANT_ID', 'AZURE_SUBSCRIPTION_ID', 'AZURE_RESOURCE_GROUP',
                'PROCESSING_FUNCTION_APP_NAME', 'AZURE_STORAGE_ACCOUNT', 'BRONZE_SYSTEM_TOPIC_NAME')
    if any(not values.get(key) for key in required):
        raise ValueError('Required deployment environment outputs are missing')
    for key in ('AZURE_TENANT_ID', 'AZURE_SUBSCRIPTION_ID'):
        if os.getenv(key) and os.environ[key] != values[key]:
            raise ValueError('Environment identity differs from the calling process')
    account = json.loads(command.run(['az', 'account', 'show', '--query', '{tenant:tenantId,id:id}',
                                     '--only-show-errors', '-o', 'json']))
    if account != {'tenant': values['AZURE_TENANT_ID'], 'id': values['AZURE_SUBSCRIPTION_ID']}:
        raise ValueError('Active CLI identity differs from the selected environment')
    return values


def azure(command, values, words, secret=False):
    output = command.run(['az', *words, '--subscription', values['AZURE_SUBSCRIPTION_ID'],
                          '--only-show-errors', '-o', 'json'], secret=secret)
    return json.loads(output) if output.strip() else None


def check_ingestion(command, values):
    settings = azure(command, values, ['functionapp', 'config', 'appsettings', 'list',
        '-g', values['AZURE_RESOURCE_GROUP'], '-n', values['PROCESSING_FUNCTION_APP_NAME'],
        '--query', "[?name=='BLOB_TRIGGER_SOURCE' || name=='FUNCTION_APP_HOST_PLAN' || name=='AZURE_NETWORK_ISOLATION'].{name:name,value:value}"])
    source = blob_trigger_source({item['name']: item['value'] for item in settings})
    print('Live blob trigger source: ' + source, flush=True)
    plan = azure(command, values, ['functionapp', 'show', '-g', values['AZURE_RESOURCE_GROUP'],
        '-n', values['PROCESSING_FUNCTION_APP_NAME'], '--query', 'appServicePlanId'])
    if not isinstance(plan, str) or not plan:
        raise RuntimeError('Live hosting plan is missing; reconcile it before deployment')
    tier = azure(command, values, ['functionapp', 'plan', 'show', '--ids', plan, '--query', 'sku.tier'])
    if not isinstance(tier, str) or not tier:
        raise RuntimeError('Live hosting plan tier is missing; reconcile it before deployment')
    print('Live hosting plan tier: ' + tier, flush=True)
    if tier.lower() not in ('flexconsumption', 'dynamic', 'elasticpremium'):
        always_on = azure(command, values, ['functionapp', 'config', 'show',
            '-g', values['AZURE_RESOURCE_GROUP'], '-n', values['PROCESSING_FUNCTION_APP_NAME'],
            '--query', 'alwaysOn'])
        if always_on is not True:
            raise RuntimeError('Dedicated hosting requires live Always On=true; check configuration and '
                               'organizational automation before retrying. The hook does not change this setting.')
        print('Live Always On: true', flush=True)
    return source


def provision(command, values):
    check_ingestion(command, values)
    from seedAppConfig import seed_from_deployment
    seed_from_deployment(command, values, required=str(values.get('AZURE_NETWORK_ISOLATION', 'false')).lower() == 'true')
    # Preserve an existing live prompt. Provisioning is not a prompt release.
    for name in ('prompts.yaml', 'review.yaml'):
        exists = azure(command, values, ['storage', 'blob', 'exists', '--account-name', values['AZURE_STORAGE_ACCOUNT'],
            '--container-name', 'prompts', '--name', name, '--auth-mode', 'login'])
        if not exists['exists']:
            azure(command, values, ['storage', 'blob', 'upload', '--account-name', values['AZURE_STORAGE_ACCOUNT'],
                '--container-name', 'prompts', '--name', name, '--file', str(ROOT / 'data' / name),
                '--auth-mode', 'login', '--overwrite', 'false'])
        print(f'{name}: existing prompt preserved or initial file uploaded', flush=True)
    return 0


def subscription_target(subscription, values):
    properties = subscription.get('properties', subscription)
    destination = properties.get('destination') or (properties.get('deliveryWithResourceIdentity') or {}).get('destination') or {}
    details = destination.get('properties', destination)
    kind = destination.get('endpointType', '').lower()
    app_id = (f"/subscriptions/{values['AZURE_SUBSCRIPTION_ID']}/resourceGroups/{values['AZURE_RESOURCE_GROUP']}"
              f"/providers/Microsoft.Web/sites/{values['PROCESSING_FUNCTION_APP_NAME']}").lower()
    resource_id = details.get('resourceId', '').lower().rstrip('/')
    if resource_id == app_id or resource_id.startswith(app_id + '/'):
        return 'app' if resource_id == app_id + '/functions/start_orchestrator_on_blob' else 'pipeline'
    if resource_id.endswith('/functions/start_orchestrator_on_blob'):
        return 'pipeline'
    endpoint = details.get('endpointUrl') or details.get('endpointBaseUrl')
    if endpoint:
        try:
            parsed = urlsplit(endpoint)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname:
                raise ValueError('Invalid endpoint')
            hosts = {host.rstrip('.').lower() for host in
                     (values['PROCESSING_FUNCTION_APP_NAME'] + '.azurewebsites.net',
                      urlsplit(values.get('PROCESSING_FUNCTION_URL', '')).hostname) if host}
            handler = [value for key, entries in parse_qs(parsed.query).items() if key.lower() == 'functionname' for value in entries]
            blob_listener = (parsed.path.rstrip('/').lower() == '/runtime/webhooks/blobs'
                and (not handler or any(value.lower() == 'host.functions.start_orchestrator_on_blob' for value in handler)))
            if parsed.hostname.rstrip('.').lower() in hosts:
                return 'app' if blob_listener else 'pipeline'
            # A base URL can hide the function query. Reconcile old blob-webhook
            # destinations rather than silently allowing a second pipeline app.
            if blob_listener:
                return 'pipeline'
        except ValueError:
            raise ValueError('Event Grid destination is malformed; reconcile it before deployment') from None
    elif not kind or kind == 'webhook' or (kind == 'azurefunction' and not resource_id):
        raise ValueError('Event Grid destination details are missing; reconcile them before deployment')
    return 'other'


def build_commit(command):
    """Return the checkout commit, marked when it cannot identify the packaged code."""
    try:
        commit = command.run(['git', 'rev-parse', 'HEAD']).strip()
        dirty = bool(command.run(['git', 'status', '--porcelain', '--untracked-files=no']).strip())
    except (FileNotFoundError, RuntimeError):
        commit, dirty = '', False
    if not re.fullmatch('[0-9a-f]{40}', commit):
        print('Warning: no git commit found; stamping BUILD_COMMIT=unknown', file=sys.stderr, flush=True)
        return 'unknown'
    if dirty:
        print('Warning: checkout has uncommitted changes; stamping BUILD_COMMIT=' + commit + '-dirty',
              file=sys.stderr, flush=True)
        return commit + '-dirty'
    return commit


def deploy(command, values, evaluate=None):
    app, group = values['PROCESSING_FUNCTION_APP_NAME'], values['AZURE_RESOURCE_GROUP']
    source = check_ingestion(command, values)
    # The stamp is informational; never block the Event Grid subscription on git state.
    commit = build_commit(command)
    azure(command, values, ['functionapp', 'config', 'appsettings', 'set', '-g', group, '-n', app,
                           '--settings', 'BUILD_COMMIT=' + commit], secret=True)
    stamp = azure(command, values, ['functionapp', 'config', 'appsettings', 'list', '-g', group, '-n', app,
                                   '--query', "[?name=='BUILD_COMMIT'].value | [0]"])
    if stamp != commit:
        raise RuntimeError('Live BUILD_COMMIT differs from the packaged checkout')
    print('Live BUILD_COMMIT: ' + stamp, flush=True)
    topic = values['BRONZE_SYSTEM_TOPIC_NAME']
    name = values.get('BRONZE_EVENT_SUBSCRIPTION_NAME', 'bronze-blob-trigger')
    subscriptions = azure(command, values, ['eventgrid', 'system-topic', 'event-subscription', 'list',
        '-g', group, '--system-topic-name', topic])
    targets = [(item, subscription_target(item, values)) for item in subscriptions]
    existing = next((item for item, _ in targets if item['name'].lower() == name.lower()), None)
    pipeline = [(item, target) for item, target in targets if target != 'other' or item['name'].lower() == name.lower()]
    if source in ('LogsAndContainerScan', 'PrivateTimerScan'):
        if pipeline:
            raise RuntimeError('Polling must be the sole pipeline bronze listener; reconcile competing Event Grid subscriptions before switching')
        print('Polling blob trigger selected; no Event Grid webhook is created; continuing to evaluation', flush=True)
    elif existing:
        if len(pipeline) != 1 or pipeline[0][1] != 'app':
            raise RuntimeError('Existing Event Grid pipeline destination or duplicate differs; reconcile it before deployment')
        if existing.get('properties', existing).get('provisioningState') != 'Succeeded':
            raise RuntimeError('Existing Event Grid subscription is not Succeeded; reconcile it before retrying')
        print('Event Grid subscription already exists; continuing to evaluation', flush=True)
    else:
        if pipeline:
            raise RuntimeError('Another pipeline Event Grid listener exists; reconcile it and set BRONZE_EVENT_SUBSCRIPTION_NAME before deployment')
        key = azure(command, values, ['functionapp', 'keys', 'list', '-g', group, '-n', app,
                                      '--query', 'systemKeys.blobs_extension'], secret=True)
        if not key:
            raise RuntimeError('Blob extension key is not ready; reconcile deployment before retrying')
        endpoint = f'https://{app}.azurewebsites.net/runtime/webhooks/blobs?functionName=Host.Functions.start_orchestrator_on_blob&code={key}'
        resource = (f"https://management.azure.com/subscriptions/{values['AZURE_SUBSCRIPTION_ID']}"
                    f'/resourceGroups/{group}/providers/Microsoft.EventGrid/systemTopics/{topic}'
                    f'/eventSubscriptions/{name}?api-version=2022-06-15')
        body = {'properties': {
            'destination': {'endpointType': 'WebHook', 'properties': {'endpointUrl': endpoint}},
            'filter': {'includedEventTypes': ['Microsoft.Storage.BlobCreated'],
                       'subjectBeginsWith': '/blobServices/default/containers/bronze/'}}}
        # Keep the signed URL out of Windows batch arguments and command logs.
        with tempfile.TemporaryDirectory(prefix='eventgrid-hook-') as folder:
            request = Path(folder) / 'request.json'
            request.write_text(json.dumps(body), encoding='utf-8')
            created = azure(command, values, ['rest', '--method', 'put', '--url', resource,
                                             '--body', '@' + str(request)], secret=True)
        while isinstance(created, dict) and created.get('properties', {}).get('provisioningState') in ('Creating', 'Updating', 'Accepted', 'Succeeded'):
            remaining = command.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Event Grid creation is unsettled; reconcile the existing resource before retrying')
            if created.get('properties', {}).get('provisioningState') != 'Succeeded':
                time.sleep(min(2, remaining))
            created = azure(command, values, ['rest', '--method', 'get', '--url', resource], secret=True)
            if isinstance(created, dict) and created.get('properties', {}).get('provisioningState') == 'Succeeded':
                break
        if (not isinstance(created, dict)
                or created.get('properties', {}).get('provisioningState') != 'Succeeded'
                or subscription_target(created, values) != 'app'):
            raise RuntimeError('Event Grid creation was not verified; reconcile the existing resource before retrying')
        print('Event Grid subscription created', flush=True)
    if str(values.get('EVAL_ON_DEPLOY', 'false')).lower() != 'true':
        print('Evaluation disabled: EVAL_ON_DEPLOY=false', flush=True)
        return 0
    if evaluate:
        return evaluate(values)
    return evaluate_deployment(command, values, group, app)


def evaluate_deployment(command, values, group, app):
    try:
        import evalGolden
    except ImportError as error:
        raise RuntimeError('Install pipeline/requirements-dev.txt in the hook Python environment') from error
    # EVAL_TIERS (for example core) limits the deploy-time check; unset runs every tier.
    tiers = ['--tiers', values['EVAL_TIERS']] if values.get('EVAL_TIERS') else []
    args = evalGolden.parser().parse_args([
        '--tenant', values['AZURE_TENANT_ID'], '--subscription', values['AZURE_SUBSCRIPTION_ID'],
        '--storage', values['AZURE_STORAGE_ACCOUNT'], '--resource-group', group, '--app', app,
        '--timeout-seconds', str(max(1, min(900, command.deadline - time.monotonic()))),
        '--report', 'eval-reports/post-deploy.json', *tiers])
    return evalGolden.run_eval(args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.epilog = ('Reads the azd environment named by AZURE_ENV_NAME; the azd hooks set it. '
                     'To run a phase by hand, prefer azd hooks run <hook name>.')
    parser.add_argument('phase', choices=('preprovision', 'provision', 'predeploy', 'deploy'),
                        help='provision runs after azd provision; deploy runs after azd deploy')
    parser.add_argument('--timeout-seconds', type=int, default=1800,
                        help='Overall deadline in seconds, 1-3600 (default 1800)')
    args = parser.parse_args()
    command = Commands(args.timeout_seconds)
    values = environment(command, require_outputs=args.phase != 'preprovision')
    if args.phase == 'preprovision':
        print('Configured blob trigger source: ' + blob_trigger_source(values), flush=True)
        return 0
    if args.phase == 'predeploy':
        check_ingestion(command, values)
        return 0
    return (provision if args.phase == 'provision' else deploy)(command, values)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print(f'Deployment check could not run: {type(error).__name__}: {error}', file=sys.stderr)
        sys.exit(2)
