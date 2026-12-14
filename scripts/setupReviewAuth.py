"""Create an owned Entra review application and publish its azd configuration."""
import argparse
import datetime as dt
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlencode
import uuid


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name, text in (('tenant', 'Expected Azure CLI tenant ID'),
                       ('subscription', 'Expected Azure CLI subscription ID'),
                       ('environment', 'azd environment that receives REVIEW_AUTH_CLIENT_ID'),
                       ('hostname', 'Function app host name, from the PROCESSING_FUNCTION_URL output')):
        p.add_argument('--' + name, required=True, help=text)
    p.add_argument('--state', type=Path, default=Path('.review-auth/state.json'),
                   help='Local state file used to resume an interrupted run (default .review-auth/state.json)')
    p.add_argument('--vault', help='Key Vault for the optional browser sign-in secret, which expires after 30 days')
    p.add_argument('--role', action='append', default=[], help='Additional per-rule role, for example Review.Finance')
    args = p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9.-]+', args.hostname):
        p.error('hostname must be a DNS name')
    roles = sorted({'Review.Approver', 'Review.Operator', *args.role})
    if any(not re.fullmatch(r'Review\.[A-Za-z0-9_]{1,60}', role) for role in roles):
        p.error('Each role must have the form Review.Name')

    def az(*words):
        scope_flags = [] if words[:2] == ('account', 'show') else ['--subscription', args.subscription]
        result = subprocess.run([shutil.which('az') or 'az', *words, *scope_flags,
                                 '--only-show-errors', '-o', 'json'], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=180)
        if result.returncode:
            raise RuntimeError(f'Azure CLI failed ({result.returncode}): {result.stderr.strip()}')
        return json.loads(result.stdout) if result.stdout.strip() else None

    account = az('account', 'show', '--query', '{id:id,tenant:tenantId}')
    if account != {'id': args.subscription, 'tenant': args.tenant}:
        raise ValueError('The active CLI identity does not match tenant/subscription')
    scope = {key: getattr(args, key) for key in ('tenant', 'subscription', 'environment', 'hostname', 'vault')}
    if args.state.exists():
        state = json.loads(args.state.read_text())
        if state['scope'] != scope or sorted(state['roles']) != roles:
            raise ValueError('State belongs to another scope or role set; inspect it before proceeding')
    else:
        state = {'scope': scope, 'display_name': 'Document Review ' + uuid.uuid4().hex[:12],
                 'roles': {role: str(uuid.uuid4()) for role in roles}, 'effects': []}
    args.state.parent.mkdir(parents=True, exist_ok=True)

    def save():
        temporary = args.state.with_suffix('.tmp')
        temporary.write_text(json.dumps(state, indent=2))
        temporary.replace(args.state)

    def reserve(action):
        effect = {'action': action, 'utc': dt.datetime.now(dt.timezone.utc).isoformat(), 'state': 'reserved'}
        state['effects'].append(effect)
        save()
        return effect

    def done(effect):
        effect['state'] = 'complete'
        save()

    def graph(method, path, body=None):
        words = ['rest', '--method', method, '--url', 'https://graph.microsoft.com/v1.0/' + path]
        with tempfile.TemporaryDirectory(prefix='review-auth-') as directory:
            if body is not None:
                file = Path(directory) / 'body.json'
                file.write_text(json.dumps(body))
                words += ['--headers', 'Content-Type=application/json', '--body', '@' + str(file)]
            return az(*words)

    if not state.get('application'):
        # A timeout after submission must be reconciled by this unique reserved name.
        matches = graph('GET', 'applications?' + urlencode({'$filter': "displayName eq '" + state['display_name'] + "'"}))['value']
        if len(matches) > 1:
            raise RuntimeError('Multiple registrations match the reserved name; manual reconciliation is required')
        if matches:
            application = matches[0]
        else:
            effect = reserve('create-application')
            application = graph('POST', 'applications', {'displayName': state['display_name'],
                'signInAudience': 'AzureADMyOrg', 'api': {'requestedAccessTokenVersion': 2},
                'web': {'redirectUris': ['https://' + args.hostname + '/.auth/login/aad/callback'],
                        'implicitGrantSettings': {'enableIdTokenIssuance': True}},
                'appRoles': [{'id': identifier, 'value': role, 'displayName': role,
                              'description': role + ' access to document review', 'isEnabled': True,
                              'allowedMemberTypes': ['User', 'Application']} for role, identifier in state['roles'].items()]})
            state['application'] = {'id': application['id'], 'appId': application['appId']}
            done(effect)
        state['application'] = {'id': application['id'], 'appId': application['appId']}
        save()
    application = state['application']
    if not state.get('audience_configured'):
        effect = reserve('set-api-audience')
        graph('PATCH', 'applications/' + application['id'], {'identifierUris': ['api://' + application['appId']]})
        state['audience_configured'] = True
        done(effect)
    if not state.get('service_principal'):
        matches = graph('GET', 'servicePrincipals?' + urlencode({'$filter': "appId eq '" + application['appId'] + "'"}))['value']
        if matches:
            state['service_principal'] = matches[0]['id']
            save()
        else:
            effect = reserve('create-service-principal')
            state['service_principal'] = graph('POST', 'servicePrincipals', {'appId': application['appId']})['id']
            done(effect)
    if args.vault and not state.get('secret_uri'):
        if any(e['action'] == 'create-browser-secret' for e in state['effects']):
            raise RuntimeError('A browser-secret operation was interrupted. Reconcile its owned credential and vault entry before retrying.')
        effect = reserve('create-browser-secret')
        expiry = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30)
        secret = graph('POST', 'applications/' + application['id'] + '/addPassword', {
            'passwordCredential': {'displayName': 'Review browser sign-in', 'endDateTime': expiry.isoformat()}})
        state['credential_id'] = secret['keyId']
        save()
        from azure.identity import AzureCliCredential
        from azure.keyvault.secrets import SecretClient
        vault = SecretClient('https://' + args.vault + '.vault.azure.net',
                             AzureCliCredential(tenant_id=args.tenant, process_timeout=90),
                             connection_timeout=20, read_timeout=30)
        saved = vault.set_secret('review-auth-' + application['appId'], secret['secretText'], expires_on=expiry)
        state['secret_uri'] = saved.id
        state['secret_expiry'] = expiry.isoformat()
        del secret
        done(effect)
    if not state.get('environment_published'):
        effect = reserve('publish-environment')
        values = {'REVIEW_AUTH_CLIENT_ID': application['appId']}
        if state.get('secret_uri'):
            values['REVIEW_AUTH_SECRET_URI'] = state['secret_uri']
        for key, value in values.items():
            subprocess.run([shutil.which('azd') or 'azd', 'env', 'set', key, value,
                            '--environment', args.environment, '--no-prompt'], stdin=subprocess.DEVNULL,
                           check=True, timeout=120)
        state['environment_published'] = True
        done(effect)
    print(json.dumps({'application_id': application['appId'], 'service_principal': state['service_principal'],
                      'roles': state['roles'], 'browser_sign_in': bool(state.get('secret_uri')),
                      'secret_expiry': state.get('secret_expiry'), 'state_file': str(args.state)}, indent=2))


if __name__ == '__main__':
    main()
