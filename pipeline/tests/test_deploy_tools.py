import json
import os
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace
import pytest
from deployHooks import Commands, deploy, provision
from exportReviewedCases import export
from reviewTestSupport import coverage
from reviewLoadTest import validate_rules
from pipelineUtils.blob_trigger import blob_trigger_source


class HookCommands:
    def __init__(self, existing=True, succeeded=True, source='EventGrid', plan='Dedicated', isolated=False):
        self.calls = []
        self.deadline = time.monotonic() + 30
        self.registration = {'properties': {'provisioningState': 'Succeeded', 'destination': {
            'endpointType': 'WebHook', 'properties': {
                'endpointBaseUrl': 'https://synthetic-app.azurewebsites.net/runtime/webhooks/blobs'}}}}
        self.plan_id = '/subscriptions/synthetic-subscription/resourceGroups/synthetic-group/providers/Microsoft.Web/serverfarms/synthetic-plan'
        self.tier = 'FlexConsumption' if plan == 'FlexConsumption' else 'Basic'
        self.always_on = True
        self.existing, self.succeeded = existing, succeeded
        self.subscriptions = [{'name': 'bronze-blob-trigger', 'provisioningState': 'Succeeded' if succeeded else 'Failed',
            'destination': {'endpointType': 'WebHook', 'endpointBaseUrl':
                            'https://synthetic-app.azurewebsites.net/runtime/webhooks/blobs'}}] if existing else []
        self.ingestion = {'BLOB_TRIGGER_SOURCE': source, 'FUNCTION_APP_HOST_PLAN': plan,
                          'AZURE_NETWORK_ISOLATION': str(isolated).lower()}

    def run(self, words, secret=False):
        self.calls.append((words, secret))
        if words[:2] == ['git', 'rev-parse']:
            return 'a' * 40
        if words[0] == 'git':
            return ''
        assert '--subscription' in words
        if words[1:3] == ['functionapp', 'show']:
            return json.dumps(self.plan_id)
        if words[1:4] == ['functionapp', 'plan', 'show']:
            assert words[words.index('--ids') + 1] == self.plan_id
            return json.dumps(self.tier)
        if words[1:4] == ['functionapp', 'config', 'show']:
            return json.dumps(self.always_on)
        if words[1:4] == ['functionapp', 'config', 'appsettings']:
            if words[4] == 'list' and 'BLOB_TRIGGER_SOURCE' in words[words.index('--query') + 1]:
                return json.dumps([{'name': key, 'value': value} for key, value in self.ingestion.items()])
            return json.dumps('a' * 40) if words[4] == 'list' else '{}'
        if words[1:5] == ['eventgrid', 'system-topic', 'event-subscription', 'list']:
            return json.dumps(self.subscriptions)
        if words[1:4] == ['functionapp', 'keys', 'list']:
            assert secret
            return json.dumps('synthetic-secret')
        if words[1:4] == ['storage', 'blob', 'exists']:
            return json.dumps({'exists': True})
        if words[1] == 'rest':
            assert secret
            return json.dumps(self.registration)
        return '{}'


VALUES = {'AZURE_SUBSCRIPTION_ID': 'synthetic-subscription', 'PROCESSING_FUNCTION_APP_NAME': 'synthetic-app',
          'AZURE_RESOURCE_GROUP': 'synthetic-group', 'BRONZE_SYSTEM_TOPIC_NAME': 'synthetic-topic',
          'AZURE_STORAGE_ACCOUNT': 'syntheticstorage', 'EVAL_ON_DEPLOY': 'true'}


@pytest.mark.parametrize('always_on', [False, None, 'true'])
@pytest.mark.parametrize('phase', [provision, deploy])
def test_dedicated_always_on_drift_stops_before_writes_or_evaluation(always_on, phase):
    command = HookCommands(plan='FlexConsumption')
    command.tier = 'Basic'  # The actual plan, not an app setting, determines the requirement.
    command.always_on = always_on
    with pytest.raises(RuntimeError, match='requires live Always On=true'):
        if phase == deploy:
            phase(command, VALUES, lambda _: pytest.fail('must not evaluate'))
        else:
            phase(command, VALUES)
    assert not any(word in words for words, _ in command.calls for word in ('set', 'create', 'put', 'upload'))


@pytest.mark.parametrize('tier', ['FlexConsumption', 'Dynamic', 'ElasticPremium'])
def test_platform_activated_plans_do_not_require_always_on(tier):
    command = HookCommands()
    command.tier, command.always_on = tier, False
    assert deploy(command, VALUES, lambda _: 0) == 0
    assert not any(words[1:4] == ['functionapp', 'config', 'show'] for words, _ in command.calls)


@pytest.mark.parametrize('missing', ['plan_id', 'tier'])
def test_unreadable_live_hosting_plan_stops_before_deployment_changes(missing):
    command = HookCommands()
    setattr(command, missing, None)
    with pytest.raises(RuntimeError, match='Live hosting plan'):
        deploy(command, VALUES, lambda _: pytest.fail('must not evaluate'))
    assert not any(word in words for words, _ in command.calls for word in ('set', 'create', 'put', 'upload'))


def test_azd_parameter_names_are_declared_in_the_template():
    root = Path(__file__).resolve().parents[2]
    declared = set(re.findall(r'^param\s+(\w+)\s', (root / 'infra/main.bicep').read_text(), re.MULTILINE))
    supplied = set(json.loads((root / 'infra/main.parameters.json').read_text())['parameters'])
    assert supplied <= declared, 'Undeclared ARM parameters: ' + str(sorted(supplied - declared))


def test_vm_antimalware_follows_its_documented_environment_variable():
    root = Path(__file__).resolve().parents[2]
    parameters = json.loads((root / 'infra/main.parameters.json').read_text())['parameters']
    assert parameters['vmAntiMalware'] == {'value': '${AZURE_VM_ANTIMALWARE=true}'}
    assert json.loads((root / 'infra/main.json').read_bytes())['parameters']['vmAntiMalware']['defaultValue'] is True


def test_shell_scripts_passing_resource_ids_disable_git_bash_path_conversion():
    root = Path(__file__).resolve().parents[2]
    checked = []
    for script in sorted(root.glob('**/*.sh')):
        if '.git' in script.parts or 'node_modules' in script.parts:
            continue
        lines = script.read_text(encoding='utf-8').splitlines()
        uses = [i for i, line in enumerate(lines)
                if re.search(r'--(scope|ids)\b', line) and not line.lstrip().startswith(('#', 'echo'))]
        if not uses:
            continue
        checked.append(script.name)
        exported = [i for i, line in enumerate(lines) if line.strip() == 'export MSYS_NO_PATHCONV=1']
        assert exported and exported[0] < uses[0], script.relative_to(root)
    assert 'check-asp-quota.sh' in checked


def test_dedicated_plan_size_follows_its_environment_variable():
    root = Path(__file__).resolve().parents[2]
    parameters = json.loads((root / 'infra/main.parameters.json').read_text())['parameters']
    assert parameters['functionAppSKU'] == {'value': '${FUNCTION_APP_SKU=}'}
    template = json.loads((root / 'infra/main.json').read_bytes())
    assert template['parameters']['functionAppSKU']['defaultValue'] == ''
    # Empty keeps S2 on Dedicated; Flex Consumption always uses FC1.
    assert template['variables']['functionAppPlanSku'] == (
        "[if(equals(parameters('functionAppHostPlan'), 'FlexConsumption'), 'FC1', "
        "if(empty(parameters('functionAppSKU')), 'S2', parameters('functionAppSKU')))]")
    assert template['resources']['hostingPlan']['properties']['parameters']['sku']['value']['name'] == (
        "[variables('functionAppPlanSku')]")


@pytest.mark.parametrize('module,account', [('storagePe', 'storage'), ('procStoragePe', 'procFuncStorage')])
def test_private_endpoint_writes_on_each_storage_account_are_serial(module, account):
    compiled = Path(__file__).resolve().parents[2] / 'infra/main.json'
    outer = json.loads(compiled.read_bytes())['resources'][module]
    assert {account, 'blobDnsZone', 'tableDnsZone', 'queueDnsZone', 'fileDnsZone'} <= set(outer['dependsOn'])
    endpoints = {entry['properties']['parameters']['groupIds']['value'][0]: entry
                 for entry in outer['properties']['template']['resources']}
    assert set(endpoints) == {'blob', 'table', 'queue', 'file'}
    for before, after in [('blob', 'table'), ('table', 'queue'), ('queue', 'file')]:
        name_expression = endpoints[before]['name'][1:-1]
        dependency = f"[resourceId('Microsoft.Resources/deployments', {name_expression})]"
        assert dependency in endpoints[after]['dependsOn']


def arm_value(expression, parameters):
    """Evaluate the small ARM expression subset the Cosmos module compiles to."""
    tokens = re.findall(r"'(?:[^']|'')*'|-?\d+|\w+|[()\[\],.]", expression[1:-1])
    position = 0

    def take():
        nonlocal position
        position += 1
        return tokens[position - 1]

    def term():
        token = take()
        if token.startswith("'"):
            value = token[1:-1].replace("''", "'")
        elif re.fullmatch(r'-?\d+', token):
            value = int(token)
        else:
            assert take() == '('
            args = []
            while tokens[position] != ')':
                args.append(term())
                if tokens[position] == ',':
                    take()
            take()
            value = {'createObject': lambda *a: dict(zip(a[::2], a[1::2])), 'createArray': lambda *a: list(a),
                     'shallowMerge': lambda items: {k: v for item in items for k, v in item.items()},
                     'if': lambda c, a, b: a if c else b, 'true': lambda: True, 'false': lambda: False,
                     'parameters': lambda name: parameters[name],
                     'variables': lambda name: {'variable': name}}[token](*args)
        while position < len(tokens) and tokens[position] == '[':
            take()
            term()
            assert take() == ']'
            value = 'indexed'
        return value

    return term()


def cosmos_resources(enabled):
    compiled = json.loads((Path(__file__).resolve().parents[2] / 'infra/main.json').read_bytes())
    module = compiled['resources']['cosmos']['properties']
    template = module['template']
    parameters = {name: spec.get('defaultValue') for name, spec in template['parameters'].items()}
    parameters.update(analyticalStorage=enabled, conversationContainerName='conversations',
                      datasourcesContainerName='datasources', publicNetworkAccess='Enabled', systemManagedFailover=True)
    resources = template['resources'].values() if isinstance(template['resources'], dict) else template['resources']
    account = next(r for r in resources if r['type'] == 'Microsoft.DocumentDB/databaseAccounts' and 'properties' in r)
    containers = [r['properties']['resource'] for r in resources
                  if r['type'] == 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers']
    return module, arm_value(account['properties'], parameters), [arm_value(c, parameters) for c in containers]


def test_cosmos_analytical_storage_is_off_by_default():
    root = Path(__file__).resolve().parents[2]
    module, account, containers = cosmos_resources(False)
    assert module['parameters']['analyticalStorage']['value'] == "[parameters('cosmosAnalyticalStorage')]"
    assert json.loads((root / 'infra/main.json').read_bytes())['parameters']['cosmosAnalyticalStorage']['defaultValue'] is False
    assert json.loads((root / 'infra/main.parameters.json').read_text())['parameters']['cosmosAnalyticalStorage'] == {
        'value': '${COSMOS_ANALYTICAL_STORAGE=false}'}
    # Azure rejects enabling analytical storage when it creates an account.
    assert 'enableAnalyticalStorage' not in account
    assert len(containers) == 2 and not any('analyticalStorageTtl' in c for c in containers)


def test_cosmos_analytical_storage_opt_in_matches_upstream_values():
    _, account, containers = cosmos_resources(True)
    assert account['enableAnalyticalStorage'] is True
    assert [c['analyticalStorageTtl'] for c in containers] == [-1, -1]


@pytest.mark.parametrize('exit_code', [0, 1, 2])
@pytest.mark.parametrize('existing', [True, False])
def test_each_deploy_runs_eval_and_preserves_its_exit_status(existing, exit_code):
    command = HookCommands(existing=existing)
    calls = []
    assert deploy(command, VALUES, lambda values: calls.append(values) or exit_code) == exit_code
    assert calls == [VALUES]
    assert sum('put' in words for words, _ in command.calls) == (0 if existing else 1)


class RegistrationCommands(HookCommands):
    def __init__(self, replies):
        super().__init__(existing=False)
        self.replies = iter(replies)
        self.requests = []

    def run(self, words, secret=False):
        if words[:2] != ['az', 'rest']:
            return super().run(words, secret=secret)
        self.calls.append((words, secret))
        assert secret and '--subscription' in words
        assert not any('synthetic-secret' in word or '&code=' in word for word in words)
        assert words[words.index('--url') + 1] == (
            'https://management.azure.com/subscriptions/synthetic-subscription/resourceGroups/synthetic-group/'
            'providers/Microsoft.EventGrid/systemTopics/synthetic-topic/'
            'eventSubscriptions/bronze-blob-trigger?api-version=2022-06-15')
        if words[words.index('--method') + 1] == 'put':
            request = Path(words[words.index('--body') + 1].removeprefix('@'))
            self.requests.append(request)
            assert json.loads(request.read_text(encoding='utf-8')) == {'properties': {
                'destination': {'endpointType': 'WebHook', 'properties': {'endpointUrl':
                    'https://synthetic-app.azurewebsites.net/runtime/webhooks/blobs'
                    '?functionName=Host.Functions.start_orchestrator_on_blob&code=synthetic-secret'}},
                'filter': {'includedEventTypes': ['Microsoft.Storage.BlobCreated'],
                           'subjectBeginsWith': '/blobServices/default/containers/bronze/'}}}
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        if reply is None or reply == '':
            return json.dumps(reply) if reply is None else ''
        resource = json.loads(json.dumps(self.registration))
        resource['properties']['provisioningState'] = reply
        if reply == 'wrong-target':
            resource['properties']['provisioningState'] = 'Succeeded'
            resource['properties']['destination']['properties']['endpointBaseUrl'] = (
                'https://other-app.azurewebsites.net/runtime/webhooks/blobs')
        return json.dumps(resource)


@pytest.mark.parametrize('replies,expected_error,methods', [
    (['Succeeded', 'Succeeded'], None, ['put', 'get']),
    (['Creating', 'Updating', 'Succeeded'], None, ['put', 'get', 'get']),
    (['Accepted', 'Succeeded'], None, ['put', 'get']),
    (['Failed'], RuntimeError, ['put']),
    ([None], RuntimeError, ['put']),
    ([''], RuntimeError, ['put']),
    (['Succeeded', 'Failed'], RuntimeError, ['put', 'get']),
    (['Succeeded', 'wrong-target'], RuntimeError, ['put', 'get']),
    (['Creating', None], RuntimeError, ['put', 'get']),
    ([RuntimeError('az failed with exit 42')], RuntimeError, ['put']),
    (['Creating', RuntimeError('GET returned 404')], RuntimeError, ['put', 'get']),
])
def test_registration_requires_terminal_readback_without_repeating_put(replies, expected_error, methods, monkeypatch, capsys):
    monkeypatch.setattr('deployHooks.time.sleep', lambda _: None)
    command = RegistrationCommands(replies)
    evaluations = []
    evaluate = lambda _: evaluations.append(True) or 0
    if expected_error:
        with pytest.raises(expected_error) as failure:
            deploy(command, VALUES, evaluate)
        assert 'synthetic-secret' not in str(failure.value)
    else:
        assert deploy(command, VALUES, evaluate) == 0
    assert [words[words.index('--method') + 1] for words, _ in command.calls if words[1] == 'rest'] == methods
    assert len(command.requests) == 1
    assert all(not request.parent.exists() for request in command.requests)
    assert evaluations == ([] if expected_error else [True])
    output = capsys.readouterr()
    assert ('Event Grid subscription created' in output.out) == (expected_error is None)
    assert 'synthetic-secret' not in output.out + output.err


def test_registration_deadline_preserves_unsettled_outcome_without_retry(monkeypatch, capsys):
    clock = [100.0]
    monkeypatch.setattr('deployHooks.time.monotonic', lambda: clock[0])
    monkeypatch.setattr('deployHooks.time.sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    command = RegistrationCommands(['Creating', 'Creating'])
    command.deadline = 101.0
    with pytest.raises(TimeoutError, match='unsettled; reconcile'):
        deploy(command, VALUES, lambda _: pytest.fail('must not evaluate'))
    assert [words[words.index('--method') + 1] for words, _ in command.calls if words[1] == 'rest'] == ['put', 'get']
    assert len(command.requests) == 1 and not command.requests[0].parent.exists()
    assert 'Event Grid subscription created' not in capsys.readouterr().out


@pytest.mark.parametrize('exit_code', [0, 42])
def test_registration_body_file_survives_real_cli_shim_without_second_command(exit_code, monkeypatch, tmp_path, capsys):
    # On Windows this exercises the real .cmd parsing boundary, without Azure or credentials.
    shim = tmp_path / ('az.cmd' if os.name == 'nt' else 'az')
    capture = tmp_path / 'capture.py'
    receipt = tmp_path / 'arguments.jsonl'
    second = tmp_path / 'second-command.txt'
    body_root = tmp_path / 'request files'
    body_root.mkdir()
    monkeypatch.setattr('deployHooks.tempfile.tempdir', str(body_root))
    capture.write_text(
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "body = None\n"
        "if '--body' in args:\n"
        "    body = json.loads(pathlib.Path(args[args.index('--body') + 1][1:]).read_text(encoding='utf-8'))\n"
        "with open(os.environ['HOOK_RECEIPT'], 'a', encoding='utf-8') as output:\n"
        "    output.write(json.dumps({'args': args, 'body': body}) + '\\n')\n"
        "if os.environ['HOOK_EXIT'] != '0':\n"
        "    print('synthetic-secret', file=sys.stderr)\n"
        "else:\n"
        "    print(json.dumps({'properties': {'provisioningState': 'Succeeded', 'destination': {"
        "'endpointType': 'WebHook', 'properties': {'endpointBaseUrl': "
        "'https://synthetic-app.azurewebsites.net/runtime/webhooks/blobs'}}}}))\n"
        "sys.exit(int(os.environ['HOOK_EXIT']))\n", encoding='utf-8')
    if os.name == 'nt':
        shim.write_text(f'@"{sys.executable}" "{capture}" %*\n', encoding='utf-8')
        (tmp_path / 'code.cmd').write_text('@echo invoked>"%HOOK_SECOND%"\n@exit /b 0\n', encoding='utf-8')
    else:
        shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{capture}" "$@"\n', encoding='utf-8')
        shim.chmod(0o700)
    monkeypatch.setenv('HOOK_RECEIPT', str(receipt))
    monkeypatch.setenv('HOOK_SECOND', str(second))
    monkeypatch.setenv('HOOK_EXIT', str(exit_code))
    monkeypatch.setenv('PATH', str(tmp_path) + os.pathsep + os.environ.get('PATH', ''))
    monkeypatch.setattr('deployHooks.ROOT', tmp_path)
    monkeypatch.setattr('deployHooks.shutil.which', lambda name: str(shim) if name == 'az' else None)

    class ShimCommands(HookCommands):
        def run(self, words, secret=False):
            if words[:2] == ['az', 'rest']:
                return Commands.run(self, words, secret=secret)
            return super().run(words, secret=secret)

    command = ShimCommands(existing=False)
    if exit_code:
        with pytest.raises(RuntimeError, match='az failed with exit 42') as failure:
            deploy(command, VALUES, lambda _: pytest.fail('must not evaluate'))
        assert 'synthetic-secret' not in str(failure.value)
    else:
        assert deploy(command, VALUES, lambda _: 0) == 0
    rows = [json.loads(line) for line in receipt.read_text(encoding='utf-8').splitlines()]
    assert len(rows) == (1 if exit_code else 2)
    assert not second.exists()
    for row in rows:
        assert row['args'][-5:] == ['--subscription', 'synthetic-subscription', '--only-show-errors', '-o', 'json']
        assert not any('synthetic-secret' in word or '&code=' in word for word in row['args'])
    assert rows[0]['body']['properties']['destination']['properties']['endpointUrl'].endswith('&code=synthetic-secret')
    request = Path(rows[0]['args'][rows[0]['args'].index('--body') + 1][1:])
    assert not request.parent.exists()
    output = capsys.readouterr()
    assert 'synthetic-secret' not in output.out + output.err
    assert ('Event Grid subscription created' in output.out) == (exit_code == 0)


def test_failed_existing_subscription_stops_without_recreating_or_evaluating():
    command = HookCommands(succeeded=False)
    with pytest.raises(RuntimeError, match='reconcile'):
        deploy(command, VALUES, lambda _: pytest.fail('must not evaluate'))
    assert not any('create' in words or 'put' in words for words, _ in command.calls)


@pytest.mark.parametrize('exit_code', [0, 1, 2])
def test_private_polling_deploy_still_stamps_and_runs_eval_without_a_webhook(exit_code):
    command = HookCommands(existing=False, source='LogsAndContainerScan', isolated=True)
    assert deploy(command, VALUES, lambda _: exit_code) == exit_code
    assert any('BUILD_COMMIT=' + 'a' * 40 in words for words, _ in command.calls)
    assert not any('keys' in words or 'create' in words or 'put' in words for words, _ in command.calls)


def test_polling_refuses_a_competing_eventgrid_listener():
    command = HookCommands(source='LogsAndContainerScan', isolated=True)
    with pytest.raises(RuntimeError, match='sole pipeline bronze listener'):
        deploy(command, VALUES, lambda _: pytest.fail('must reconcile old listener first'))
    assert not any('delete' in words for words, _ in command.calls)


SECURITY_DESTINATION = {'endpointType': 'WebHook', 'endpointBaseUrl':
                        'https://synthetic.storageav.azure.com:5142/EventCapture/synthetic'}


@pytest.mark.parametrize('source,existing,creates', [('EventGrid', False, 1), ('EventGrid', True, 0), ('LogsAndContainerScan', False, 0)])
@pytest.mark.parametrize('arm_shape', [False, True])
def test_unrelated_security_subscription_coexists_without_mutation(source, existing, creates, arm_shape):
    command = HookCommands(existing=existing, source=source, isolated=source == 'LogsAndContainerScan')
    properties = {'provisioningState': 'Succeeded', 'destination':
                  {'endpointType': 'WebHook', 'properties': {'endpointBaseUrl': SECURITY_DESTINATION['endpointBaseUrl']}} if arm_shape else SECURITY_DESTINATION}
    subscription = {'name': 'StorageAntimalwareSubscription', **({'properties': properties} if arm_shape else properties)}
    command.subscriptions.append(subscription)
    assert deploy(command, VALUES, lambda _: 7) == 7
    assert command.subscriptions[-1] == subscription
    assert sum('put' in words for words, _ in command.calls) == creates
    assert not any('delete' in words or 'update' in words for words, _ in command.calls)


APP_FUNCTION_ID = ('/subscriptions/synthetic-subscription/resourceGroups/synthetic-group/'
                   'providers/Microsoft.Web/sites/synthetic-app/functions/start_orchestrator_on_blob')


@pytest.mark.parametrize('properties', [
    {'destination': {'endpointType': 'WebHook', 'endpointBaseUrl': 'https://synthetic-app.azurewebsites.net/runtime/webhooks/blobs'}},
    {'destination': {'endpointType': 'WebHook', 'properties': {'endpointUrl':
        'https://SYNTHETIC-APP.azurewebsites.net:443/runtime/webhooks/blobs?functionName=Host.Functions.start_orchestrator_on_blob&code=SECRET'}}},
    {'destination': {'endpointType': 'AzureFunction', 'resourceId': APP_FUNCTION_ID.upper()}},
    {'deliveryWithResourceIdentity': {'destination': {'endpointType': 'AzureFunction', 'properties': {'resourceId': APP_FUNCTION_ID}}}},
    {'destination': {'endpointType': 'WebHook', 'endpointBaseUrl': 'https://old-app.azurewebsites.net/runtime/webhooks/blobs'}},
    {'destination': {'endpointType': 'WebHook', 'endpointUrl': 'https://synthetic-app.azurewebsites.net/api/other?code=SECRET'}},
])
@pytest.mark.parametrize('source', ['EventGrid', 'LogsAndContainerScan'])
def test_unexpected_subscription_name_cannot_hide_pipeline_destination(properties, source, capsys):
    command = HookCommands(existing=False, source=source, isolated=source == 'LogsAndContainerScan')
    command.subscriptions = [{'name': 'StorageAntimalwareSubscription', 'properties': {'provisioningState': 'Succeeded', **properties}}]
    with pytest.raises(RuntimeError, match='reconcile') as failure:
        deploy(command, VALUES, lambda _: pytest.fail('must reconcile pipeline listener'))
    assert 'SECRET' not in str(failure.value) + capsys.readouterr().out
    assert not any('keys' in words or 'create' in words or 'put' in words or 'delete' in words
                   for words, _ in command.calls)


def test_existing_owned_subscription_does_not_hide_second_pipeline_listener():
    command = HookCommands()
    command.subscriptions.append({**command.subscriptions[0], 'name': 'second-pipeline'})
    with pytest.raises(RuntimeError, match='duplicate'):
        deploy(command, VALUES, lambda _: pytest.fail('duplicate must not pass'))


def test_owned_subscription_name_must_point_to_the_expected_app():
    command = HookCommands()
    command.subscriptions[0]['destination'] = SECURITY_DESTINATION
    with pytest.raises(RuntimeError, match='destination'):
        deploy(command, VALUES, lambda _: pytest.fail('a matching name is insufficient'))
    assert not any('create' in words or 'put' in words or 'delete' in words for words, _ in command.calls)


def test_missing_webhook_destination_cannot_be_assumed_unrelated():
    command = HookCommands(existing=False)
    command.subscriptions = [{'name': 'unknown', 'destination': {'endpointType': 'WebHook'}}]
    with pytest.raises(ValueError, match='destination details are missing'):
        deploy(command, VALUES, lambda _: pytest.fail('unverifiable destination'))


@pytest.mark.parametrize('settings', [
    {'BLOB_TRIGGER_SOURCE': 'typo'},
    {'FUNCTION_APP_HOST_PLAN': 'Dedicated', 'FUNCTION_APP_SKU': 'FC1'},
    {'BLOB_TRIGGER_SOURCE': 'LogsAndContainerScan', 'FUNCTION_APP_HOST_PLAN': 'FlexConsumption'},
    {'AZURE_NETWORK_ISOLATION': 'true', 'FUNCTION_APP_HOST_PLAN': 'FlexConsumption'},
    {'AZURE_NETWORK_ISOLATION': 'true', 'FUNCTION_APP_HOST_PLAN': 'Dedicated'},
    {'PRESERVE_FLEX_INTEGRATION': 'true', 'FUNCTION_APP_HOST_PLAN': 'Dedicated'},
    {'PRESERVE_FLEX_INTEGRATION': 'true', 'FUNCTION_APP_HOST_PLAN': 'FlexConsumption',
     'HOSTING_PLAN_NAME_OVERRIDE': 'alternate', 'PROCESSING_FUNCTION_APP_NAME_OVERRIDE': 'alternate'},
])
def test_unsupported_ingestion_fails_clearly(settings):
    with pytest.raises(ValueError):
        blob_trigger_source(settings)


def test_private_flex_deploy_refuses_before_stamping_or_webhook_creation():
    command = HookCommands(plan='FlexConsumption', isolated=True)
    with pytest.raises(ValueError, match='Private automatic blob ingestion requires'):
        deploy(command, VALUES, lambda _: pytest.fail('unsupported configuration'))
    assert not any('set' in words or 'create' in words or 'put' in words for words, _ in command.calls)


def test_provision_preserves_existing_prompts():
    command = HookCommands()
    assert provision(command, VALUES) == 0
    assert not any('upload' in words for words, _ in command.calls)


def test_secret_subprocess_timeout_does_not_print_arguments(monkeypatch):
    import subprocess
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(['az', '--endpoint', 'https://synthetic.invalid/?code=SECRET'], 1)
    monkeypatch.setattr(subprocess, 'run', timeout)
    with pytest.raises(TimeoutError) as error:
        Commands(10).run(['az', '--endpoint', 'https://synthetic.invalid/?code=SECRET'], secret=True)
    assert 'SECRET' not in str(error.value)


def test_console_bound_hook_commands_keep_stdin_closed_and_secrets_captured(capsys):
    import sys
    command = Commands(10)
    assert command.run([sys.executable, '-c',
        "import sys; print('closed' if sys.stdin.read() == '' else 'open')"]).strip() == 'closed'
    with pytest.raises(RuntimeError) as error:
        command.run([sys.executable, '-c',
            "import sys; print('SECRET'); print('SECRET', file=sys.stderr); sys.exit(1)"], secret=True)
    captured = capsys.readouterr()
    assert 'SECRET' not in str(error.value) + captured.out + captured.err


def test_load_coverage_reports_missing_and_duplicate_documents():
    records = [{'id': 'one', 'document_name': 'a'}, {'id': 'two', 'document_name': 'a'}]
    assert coverage(records, ['a', 'b']) == {'missing': ['b'], 'duplicates': {'a': ['one', 'two']}, 'case_count': 2}
    with pytest.raises(ValueError, match='always'):
        validate_rules({'mode': 'rules'})
    with pytest.raises(ValueError, match='one approval'):
        validate_rules({'mode': 'always', 'approvals_required': 2})
    validate_rules({'mode': 'always', 'approvals_required': 1, 'timeout_hours': 2})


def test_export_writes_only_person_approved_pairs_and_reports_changed_sources(tmp_path):
    records = [
        {'id': 'one', 'released_by': 'person', 'approvals': [{}], 'document_name': 'a.pdf',
         'gold_container': 'gold', 'gold_path': 'a-output.json'},
        {'id': 'two', 'released_by': 'rule'},
        {'id': 'three', 'released_by': 'person', 'approvals': [{}], 'document_name': 'b.pdf'},
    ]
    api = SimpleNamespace(records=lambda _: iter(records), request=lambda method, path:
        SimpleNamespace(status_code=409 if 'three' in path else 200, content=b'synthetic-pdf'))
    storage = SimpleNamespace(get_blob_client=lambda *args: SimpleNamespace(download_blob=lambda:
        SimpleNamespace(readall=lambda: b'{"total": 12}')))
    assert export(api, storage, tmp_path) == 2
    assert json.loads((tmp_path / 'one.expected.json').read_text()) == {'total': 12}
    assert (tmp_path / 'one.pdf').read_bytes() == b'synthetic-pdf'
    assert not (tmp_path / 'two.expected.json').exists()
    assert not (tmp_path / 'three.pdf').exists()
    assert json.loads((tmp_path / 'export-report.json').read_text())['failed'][0]['case_id'] == 'three'

def test_flex_private_timer_deploy_stamps_and_evaluates_without_eventgrid():
    command = HookCommands(plan='FlexConsumption', source='PrivateTimerScan', isolated=True, existing=False)
    assert deploy(command, VALUES, lambda _: 7) == 7
    assert not any('put' in words or 'keys' in words for words, _ in command.calls)


@pytest.mark.parametrize('git, expected', [
    ({'status': ' M data/prompts.yaml'}, 'a' * 40 + '-dirty'),
    ({'missing': True}, 'unknown'),
    ({'rev': 'fatal: not a git repository'}, 'unknown'),
])
def test_dirty_or_missing_checkout_still_creates_the_subscription(git, expected, capsys):
    class GitState(HookCommands):
        def run(self, words, secret=False):
            if words[0] == 'git':
                self.calls.append((words, secret))
                if git.get('missing'):
                    raise FileNotFoundError('git')
                return git.get('rev', 'a' * 40) if words[1] == 'rev-parse' else git.get('status', '')
            if words[1:5] == ['functionapp', 'config', 'appsettings', 'list'] and 'BUILD_COMMIT' in words[words.index('--query') + 1]:
                self.calls.append((words, secret))
                return json.dumps(expected)
            return super().run(words, secret=secret)

    command = GitState(existing=False)
    assert deploy(command, VALUES, lambda _: 0) == 0
    assert any('BUILD_COMMIT=' + expected in words for words, _ in command.calls)
    assert any(words[1] == 'rest' and 'put' in words for words, _ in command.calls)
    output = capsys.readouterr()
    assert 'Event Grid subscription created' in output.out
    assert 'Warning' in output.err and expected in output.err


@pytest.mark.parametrize('existing,expected', [('2025-04-01-preview', '2025-04-01-preview'), (None, None)])
def test_configure_pipeline_keeps_an_existing_openai_api_version(monkeypatch, existing, expected):
    import configurePipeline
    deployed = []

    def run(words, **kwargs):
        if words[1:3] == ['account', 'show']:
            out = {'id': 'synthetic-subscription', 'tenant': 'synthetic-tenant'}
        elif words[1:4] == ['functionapp', 'config', 'appsettings']:
            out = [{'name': 'OTHER', 'value': 'x'}] + (
                [{'name': 'OPENAI_API_VERSION', 'value': existing}] if existing else [])
        else:
            parameters = words[words.index('--parameters') + 1][1:]
            deployed.append(json.loads(Path(parameters).read_text())['parameters'])
            out = {'state': 'Succeeded'}
        return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr='')

    monkeypatch.setattr(configurePipeline.subprocess, 'run', run)
    monkeypatch.setattr(sys, 'argv', ['configurePipeline.py', '--subscription', 'synthetic-subscription',
        '--tenant', 'synthetic-tenant', '--resource-group', 'group', '--app', 'app', '--build-commit', 'abc'])
    configurePipeline.main()
    assert deployed[0].get('openaiApiVersion', {}).get('value') == expected


def test_fc1_is_accepted_only_for_flex_consumption():
    assert blob_trigger_source({'FUNCTION_APP_HOST_PLAN': 'FlexConsumption', 'FUNCTION_APP_SKU': 'FC1'}) == 'EventGrid'
    assert blob_trigger_source({'FUNCTION_APP_HOST_PLAN': 'Dedicated', 'FUNCTION_APP_SKU': 'S2'}) == 'EventGrid'
    with pytest.raises(ValueError, match='FUNCTION_APP_SKU FC1 is the Flex Consumption plan'):
        blob_trigger_source({'FUNCTION_APP_HOST_PLAN': 'Dedicated', 'FUNCTION_APP_SKU': 'fc1'})


def test_speech_can_read_audio_from_the_data_account():
    template = json.loads((Path(__file__).resolve().parents[2] / 'infra/main.json').read_bytes())
    foundry = template['resources']['aiFoundry']['properties']
    assert foundry['parameters']['allowedFqdnList']['value'] == [
        "[format('{0}.blob.{1}', variables('storageAccountName'), environment().suffixes.storage)]"]
    inner = foundry['template']['resources']
    account = (inner['account'] if isinstance(inner, dict) else
               next(r for r in inner if r.get('name', '').startswith("[take('avm.res.cognitive-services.account")))
    account_parameters = account['properties']['parameters']
    # Outbound access stays restricted; only the listed hosts are reachable.
    assert account_parameters['restrictOutboundNetworkAccess']['value'] is True
    assert account_parameters['allowedFqdnList']['value'] == "[parameters('allowedFqdnList')]"
    storage = template['resources']['storage']
    assert 'aiFoundry' in storage['dependsOn']
    assert {
        'principalId': "[reference('aiFoundry').outputs.principalId.value]",
        'roleDefinitionId': "[subscriptionResourceId('Microsoft.Authorization/roleDefinitions', "
                            "variables('roles').storage.storageBlobDataReader)]",
        'principalType': 'ServicePrincipal'} in storage['properties']['parameters']['roleAssignments']['value']
