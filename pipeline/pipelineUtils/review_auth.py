"""Authorize identities established by App Service Authentication, not body names."""
import base64
import binascii
import json
import os
from urllib.parse import urlsplit


class AuthorizationError(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def mode():
    return os.getenv('REVIEW_AUTH_MODE', 'key').strip().lower()


def authorize(request, action='read'):
    if mode() == 'key':
        # The Function authorization binding enforces the key before invocation.
        return None
    if mode() != 'entra':
        raise AuthorizationError(503, 'REVIEW_AUTH_MODE must be key or entra')
    try:
        encoded = request.headers.get('x-ms-client-principal', '')
        if len(encoded) > 65536:
            raise ValueError('Oversized principal')
        principal = json.loads(base64.b64decode(encoded, validate=True))
        if principal.get('auth_typ') != 'aad':
            raise ValueError('Entra identity required')
        claims = principal['claims']
        actor = next(c['val'] for c in claims if c['typ'] in (
            'oid', 'http://schemas.microsoft.com/identity/claims/objectidentifier'))
        tenant = next(c['val'] for c in claims if c['typ'] in (
            'tid', 'http://schemas.microsoft.com/identity/claims/tenantid'))
        if not actor or tenant != os.environ['AZURE_TENANT_ID']:
            raise ValueError('Unexpected identity tenant')
        role_types = {'roles', 'role', 'http://schemas.microsoft.com/ws/2008/06/identity/claims/role',
                      principal.get('role_typ')}
        roles = {c['val'] for c in claims if c['typ'] in role_types}
    except (ValueError, TypeError, KeyError, StopIteration, UnicodeError, binascii.Error):
        raise AuthorizationError(401, 'Sign in with the configured Entra tenant') from None
    required = {'decision': {'Review.Approver'}, 'retry': {'Review.Operator'},
                'cancel': {'Review.Operator'}}.get(action, {'Review.Approver', 'Review.Operator'})
    if not required.intersection(roles):
        raise AuthorizationError(403, 'The required review role is missing')
    origin = request.headers.get('origin')
    if request.method == 'POST' and origin and urlsplit(origin).netloc != urlsplit(request.url).netloc:
        raise AuthorizationError(403, 'Cross-origin review commands are not accepted')
    return {'actor': actor, 'roles': roles}


def authorize_rules(identity, record):
    if identity is None:
        return
    required = {item['approver_role'] for item in record.get('reasons', []) if item.get('approver_role')}
    if not required.issubset(identity['roles']):
        raise AuthorizationError(403, 'A role required by the captured review rules is missing')
