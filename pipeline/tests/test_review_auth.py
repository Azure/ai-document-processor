import base64
import json
import pytest
import azure.functions as func
from pipelineUtils.review_auth import authorize, authorize_rules, AuthorizationError


def signed(roles=(), actor='signed-actor', tenant='test-tenant', **headers):
    principal = {'auth_typ': 'aad', 'role_typ': 'roles', 'claims': [
        {'typ': 'oid', 'val': actor}, {'typ': 'tid', 'val': tenant},
        *[{'typ': 'roles', 'val': role} for role in roles]]}
    return func.HttpRequest(method='POST', url='https://example.invalid/api/reviews/case/decision',
        body=b'{}', headers={'x-ms-client-principal': base64.b64encode(json.dumps(principal).encode()).decode(), **headers})


@pytest.fixture(autouse=True)
def entra(monkeypatch):
    monkeypatch.setenv('REVIEW_AUTH_MODE', 'entra')
    monkeypatch.setenv('AZURE_TENANT_ID', 'test-tenant')


def test_no_identity_is_401_and_no_role_is_403():
    request = func.HttpRequest(method='GET', url='https://example.invalid/api/reviews', body=b'')
    with pytest.raises(AuthorizationError) as missing:
        authorize(request)
    assert missing.value.status == 401
    with pytest.raises(AuthorizationError) as no_role:
        authorize(signed())
    assert no_role.value.status == 403


@pytest.mark.parametrize('role,action', [('Review.Operator', 'decision'), ('Review.Approver', 'cancel'), ('Review.Approver', 'retry')])
def test_roles_are_separate(role, action):
    with pytest.raises(AuthorizationError) as error:
        authorize(signed([role]), action)
    assert error.value.status == 403


def test_signed_actor_and_per_rule_role():
    identity = authorize(signed(['Review.Approver']), 'decision')
    assert identity['actor'] == 'signed-actor'
    record = {'reasons': [{'approver_role': 'Review.Finance'}]}
    with pytest.raises(AuthorizationError):
        authorize_rules(identity, record)
    identity = authorize(signed(['Review.Approver', 'Review.Finance']), 'decision')
    authorize_rules(identity, record)


def test_wrong_tenant_and_cross_origin_are_refused():
    with pytest.raises(AuthorizationError) as error:
        authorize(signed(['Review.Approver'], tenant='another-tenant'))
    assert error.value.status == 401
    with pytest.raises(AuthorizationError) as error:
        authorize(signed(['Review.Approver'], origin='https://another.invalid'), 'decision')
    assert error.value.status == 403


def test_key_mode_relies_on_function_binding(monkeypatch):
    monkeypatch.setenv('REVIEW_AUTH_MODE', 'key')
    assert authorize(signed()) is None
