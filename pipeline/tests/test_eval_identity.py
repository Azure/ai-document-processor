from types import SimpleNamespace

import pytest

import evalGolden


def test_cli_credential_supports_baseline_sdk(monkeypatch):
    import azure.identity
    calls = []

    def baseline_constructor(*, tenant_id, process_timeout):
        calls.append((tenant_id, process_timeout))
        return 'test-credential'

    monkeypatch.setattr(azure.identity, 'AzureCliCredential', baseline_constructor)
    monkeypatch.setattr(evalGolden, 'cli_json', lambda _: {'id': 'test-sub', 'tenantId': 'test-tenant'})
    assert evalGolden.make_credential(SimpleNamespace(subscription='test-sub', tenant='test-tenant')) == 'test-credential'
    assert calls == [('test-tenant', 90)]


@pytest.mark.parametrize('subscription,tenant', [('wrong-sub', 'test-tenant'), ('test-sub', 'wrong-tenant')])
def test_cli_environment_mismatch_stops_before_creating_credential(monkeypatch, subscription, tenant):
    import azure.identity

    def unexpected(**kwargs):
        raise AssertionError('A mismatched identity must not create a credential')

    monkeypatch.setattr(azure.identity, 'AzureCliCredential', unexpected)
    monkeypatch.setattr(evalGolden, 'cli_json', lambda _: {'id': subscription, 'tenantId': tenant})
    with pytest.raises(ValueError, match='differs'):
        evalGolden.make_credential(SimpleNamespace(subscription='test-sub', tenant='test-tenant'))
