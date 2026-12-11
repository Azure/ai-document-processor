from types import SimpleNamespace
import json
import time

import pytest

import evalGolden


@pytest.mark.parametrize('transport', ['sdk', 'cli'])
def test_eval_input_cleanup_retries_a_leased_blob_and_propagates_access_denial(monkeypatch, transport):
    from azure.core.exceptions import HttpResponseError

    def storage_error(code):
        if transport == 'cli':
            return RuntimeError('ErrorCode: ' + code)
        error = HttpResponseError('Storage rejected the delete')
        error.error_code = code
        return error

    sleeps = []
    monkeypatch.setattr(evalGolden.time, 'sleep', sleeps.append)
    attempts = iter([storage_error('LeaseIdMissing'), None, storage_error('AuthorizationFailure')])

    def delete():
        error = next(attempts)
        if error:
            raise error

    evalGolden.delete_eval_input(delete)
    with pytest.raises((HttpResponseError, RuntimeError)):
        evalGolden.delete_eval_input(delete)
    assert sleeps == [1]


def test_eval_input_cleanup_has_a_deadline(monkeypatch):
    times = iter([100, 166])
    monkeypatch.setattr(evalGolden.time, 'monotonic', lambda: next(times))

    def leased():
        raise RuntimeError('ErrorCode: LeaseIdMissing')

    with pytest.raises(RuntimeError, match='LeaseIdMissing'):
        evalGolden.delete_eval_input(leased)


@pytest.mark.parametrize('tool', ['eval', 'review'])
def test_pinned_sdk_binds_cli_subscription_without_unsupported_managed_identity_tenant(monkeypatch, tool):
    import azure.identity._credentials.azure_cli as cli
    import reviewTestSupport
    calls = []

    def token_command(arguments, timeout):
        calls.append((arguments, timeout))
        return json.dumps({'accessToken': 'synthetic-token', 'expires_on': int(time.time()) + 3600})

    monkeypatch.setattr(cli, '_run_command', token_command)
    monkeypatch.setattr(evalGolden, 'cli_json', lambda _: {'id': 'test-sub', 'tenantId': 'test-tenant'})
    args = SimpleNamespace(subscription='test-sub', tenant='test-tenant', storage='synthetic',
                           url='https://synthetic.invalid/api', timeout_seconds=60)
    if tool == 'eval':
        credential = evalGolden.make_credential(args)
    else:
        from azure.storage import blob
        checked = []
        monkeypatch.setattr(reviewTestSupport, 'verify_cli', lambda tenant, subscription: checked.append((tenant, subscription)))
        monkeypatch.setattr(reviewTestSupport, 'ReviewClient', lambda *args: None)
        monkeypatch.setattr(blob, 'BlobServiceClient', lambda url, **kwargs: kwargs['credential'])
        _, credential = reviewTestSupport.clients(args)
        assert checked == [('test-tenant', 'test-sub')]
    assert credential.get_token('https://storage.azure.com/.default').token == 'synthetic-token'
    arguments, timeout = calls[0]
    assert arguments[:2] == ['account', 'get-access-token']
    assert '--tenant' not in arguments
    assert arguments[arguments.index('--subscription') + 1] == 'test-sub'
    assert timeout == 90


@pytest.mark.parametrize('subscription,tenant', [('wrong-sub', 'test-tenant'), ('test-sub', 'wrong-tenant')])
def test_cli_environment_mismatch_stops_before_creating_credential(monkeypatch, subscription, tenant):
    import azure.identity

    def unexpected(**kwargs):
        raise AssertionError('A mismatched identity must not create a credential')

    monkeypatch.setattr(azure.identity, 'AzureCliCredential', unexpected)
    monkeypatch.setattr(evalGolden, 'cli_json', lambda _: {'id': subscription, 'tenantId': tenant})
    with pytest.raises(ValueError, match='differs'):
        evalGolden.make_credential(SimpleNamespace(subscription='test-sub', tenant='test-tenant'))


@pytest.mark.parametrize('app_model', [None, 'app-model'])
def test_evaluation_reads_the_configured_model_without_writing_settings(monkeypatch, app_model):
    calls = []
    def read(arguments):
        calls.append(arguments)
        if arguments[:3] == ['functionapp', 'config', 'appsettings']:
            return [{'name': 'BUILD_COMMIT', 'value': 'a' * 40},
                    {'name': 'APP_CONFIGURATION_URI', 'value': 'https://synthetic.azconfig.io'},
                    *([{'name': 'OPENAI_MODEL', 'value': app_model}] if app_model else [])]
        assert arguments[:3] == ['appconfig', 'kv', 'show']
        assert arguments[arguments.index('--subscription') + 1] == 'test-sub'
        assert arguments[arguments.index('--auth-mode') + 1] == 'login'
        return 'configured-model'
    monkeypatch.setattr(evalGolden, 'cli_json', read)
    result = evalGolden.live_build(SimpleNamespace(app='app', resource_group='group', subscription='test-sub'))
    assert result['OPENAI_MODEL'] == (app_model or 'configured-model')
    assert len(calls) == (1 if app_model else 2)
