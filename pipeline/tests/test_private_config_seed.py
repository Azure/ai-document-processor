import base64
from contextlib import nullcontext
from copy import deepcopy
import json
import time
from types import SimpleNamespace

from azure.appconfiguration import ConfigurationSetting
from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError, ResourceNotFoundError
import pytest

from seedAppConfig import seed_from_deployment, seed_settings, validate_seed


VALUES = {'AZURE_SUBSCRIPTION_ID': 'synthetic-subscription', 'AZURE_RESOURCE_GROUP': 'synthetic-group',
          'AZURE_TENANT_ID': 'synthetic-tenant'}
REFERENCE_TYPE = 'application/vnd.microsoft.appconfig.keyvaultref+json;charset=utf-8'
SEED = {'resourceId': '/subscriptions/synthetic-subscription/resourceGroups/synthetic-group/'
                      'providers/Microsoft.AppConfiguration/configurationStores/synthetic-store',
        'endpoint': 'https://synthetic-store.azconfig.io', 'tenantId': 'synthetic-tenant',
        'provisioningPrincipalId': 'synthetic-principal',
        'settings': [{'key': 'MODEL', 'value': 'synthetic-model', 'contentType': ''},
                     {'key': 'SECRET', 'value': '{"uri":"https://synthetic.vault.azure.net/secrets/key"}',
                      'contentType': REFERENCE_TYPE}]}


def credential(principal='synthetic-principal', tenant='synthetic-tenant'):
    encoded = base64.urlsafe_b64encode(json.dumps({'oid': principal, 'tid': tenant}).encode()).decode().rstrip('=')
    return SimpleNamespace(get_token=lambda _: SimpleNamespace(token='header.' + encoded + '.signature'))


def dns(address='10.1.0.5'):
    return lambda *args: [(None, None, None, None, (address, 443))]


def response_error(status):
    error = HttpResponseError(message='private diagnostic')
    error.status_code = status
    return error


def test_seed_checks_exact_scope_identity_and_private_endpoint():
    validate_seed(SEED, VALUES, credential(), dns())


@pytest.mark.parametrize('change', [
    {'endpoint': 'https://unrelated.azconfig.io'},
    {'endpoint': 'http://synthetic-store.azconfig.io'},
    {'resourceId': SEED['resourceId'].replace('synthetic-group', 'other-group')},
    {'tenantId': 'other-tenant'},
    {'provisioningPrincipalId': ''},
])
def test_wrong_store_scope_or_identity_refused_before_network_writes(change):
    with pytest.raises(ValueError):
        validate_seed({**SEED, **change}, VALUES, credential(), dns())


@pytest.mark.parametrize('identity', [credential('other-principal'), credential(tenant='other-tenant')])
def test_wrong_active_identity_fails_before_dns_or_role_retry(identity):
    with pytest.raises(ValueError, match='Active CLI principal'):
        validate_seed(SEED, VALUES, identity, lambda *args: pytest.fail('identity must be checked first'))


@pytest.mark.parametrize('address', ['20.1.2.3', '127.0.0.1', '0.0.0.0', '::1'])
def test_public_or_loopback_dns_is_not_a_private_service(address):
    with pytest.raises(ValueError, match='resolve privately'):
        validate_seed(SEED, VALUES, credential(), dns(address))


class Store:
    def __init__(self):
        self.settings = {'unrelated': ConfigurationSetting(key='unrelated', value='keep')}
        self.writes = []
        self.forbidden = 0
        self.conflict = False

    def get_configuration_setting(self, key):
        if self.forbidden:
            self.forbidden -= 1
            raise response_error(403)
        if key not in self.settings:
            raise ResourceNotFoundError()
        return deepcopy(self.settings[key])

    def add_configuration_setting(self, setting):
        assert setting.key not in self.settings
        self.writes.append(('add', setting.key))
        self.settings[setting.key] = deepcopy(setting)

    def set_configuration_setting(self, setting, match_condition):
        assert match_condition == MatchConditions.IfNotModified
        assert setting.etag == self.settings[setting.key].etag
        if self.conflict:
            raise response_error(412)
        self.writes.append(('set', setting.key))
        self.settings[setting.key] = deepcopy(setting)


def test_seed_is_idempotent_preserves_references_and_does_not_delete_other_settings(capsys):
    store = Store()
    assert seed_settings(store, SEED['settings'], 100, clock=lambda: 0) == 2
    assert seed_settings(store, SEED['settings'], 100, clock=lambda: 0) == 0
    assert store.settings['unrelated'].value == 'keep'
    assert store.settings['SECRET'].value == SEED['settings'][1]['value']
    assert store.settings['SECRET'].content_type == REFERENCE_TYPE
    output = capsys.readouterr().out
    assert 'verified 2 settings' in output
    assert 'vault.azure.net' not in output and 'synthetic-model' not in output


def test_seed_updates_existing_settings_with_etag_and_preserves_tags():
    store = Store()
    store.settings['MODEL'] = ConfigurationSetting(key='MODEL', value='old', tags={'owner': 'keep'}, etag='one')
    assert seed_settings(store, SEED['settings'][:1], 100, clock=lambda: 0) == 1
    assert store.settings['MODEL'].tags == {'owner': 'keep'}
    assert store.writes == [('set', 'MODEL')]


def test_concurrent_change_stops_without_overwriting():
    store = Store()
    store.settings['MODEL'] = ConfigurationSetting(key='MODEL', value='old', etag='one')
    store.conflict = True
    with pytest.raises(HttpResponseError) as error:
        seed_settings(store, SEED['settings'], 100, clock=lambda: 0)
    assert error.value.status_code == 412
    assert store.writes == []


def test_role_propagation_retries_are_bounded():
    store = Store()
    store.forbidden = 100
    now = [0]
    def sleep(seconds):
        now[0] += seconds
    with pytest.raises(TimeoutError):
        seed_settings(store, SEED['settings'], 10, clock=lambda: now[0], sleep=sleep)
    assert now[0] == 10
    assert store.writes == []


def test_role_propagation_can_recover_without_duplicate_writes():
    store = Store()
    store.forbidden = 2
    delays = []
    assert seed_settings(store, SEED['settings'], 100, clock=lambda: 0, sleep=delays.append) == 2
    assert delays == [5, 5]
    assert len(store.writes) == 2


def test_readback_mismatch_fails():
    store = Store()
    store.add_configuration_setting = lambda setting: None
    with pytest.raises(ResourceNotFoundError):
        seed_settings(store, SEED['settings'], 100, clock=lambda: 0)


def test_public_deployment_needs_no_sdk_auth_and_private_missing_output_fails():
    calls = []
    def run(words, secret=False):
        calls.append((words, secret))
        return '{}'
    command = SimpleNamespace(run=run)
    assert seed_from_deployment(command, VALUES) == 0
    assert all(secret for _, secret in calls)
    with pytest.raises(ValueError, match='seed output is missing'):
        seed_from_deployment(command, VALUES, required=True)


def test_seed_sdk_token_is_bound_to_checked_subscription_and_identity(monkeypatch):
    import azure.appconfiguration
    import azure.identity._credentials.azure_cli as cli
    import seedAppConfig
    calls = []
    def token_command(arguments, timeout):
        calls.append((arguments, timeout))
        return json.dumps({'accessToken': credential().get_token('').token, 'expires_on': int(time.time()) + 3600})
    monkeypatch.setattr(cli, '_run_command', token_command)
    monkeypatch.setattr(seedAppConfig, 'validate_seed', lambda seed, values, selected:
                        validate_seed(seed, values, selected, dns()))
    monkeypatch.setattr(azure.appconfiguration, 'AzureAppConfigurationClient', lambda *args, **kwargs: nullcontext(Store()))
    command = SimpleNamespace(deadline=time.monotonic() + 60, run=lambda words, **kwargs:
        json.dumps(SEED if words[1] == 'deployment' else {'tenant': VALUES['AZURE_TENANT_ID'], 'id': VALUES['AZURE_SUBSCRIPTION_ID']}))
    assert seed_from_deployment(command, VALUES, required=True) == 2
    arguments, timeout = calls[0]
    assert '--tenant' not in arguments
    assert arguments[arguments.index('--subscription') + 1] == VALUES['AZURE_SUBSCRIPTION_ID']
    assert timeout == 30
