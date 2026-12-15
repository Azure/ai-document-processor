"""Seed private App Configuration from the deployed template, using the selected CLI identity."""
import argparse
import base64
import ipaddress
import json
import socket
import sys
import time
from urllib.parse import urlparse


def validate_seed(seed, values, credential, resolve=socket.getaddrinfo):
    prefix = (f"/subscriptions/{values['AZURE_SUBSCRIPTION_ID']}/resourceGroups/"
              f"{values['AZURE_RESOURCE_GROUP']}/providers/Microsoft.AppConfiguration/configurationStores/")
    resource_id = seed['resourceId']
    if not resource_id.lower().startswith(prefix.lower()) or '/' in resource_id[len(prefix):]:
        raise ValueError('Seed store differs from the selected subscription/resource group')
    endpoint = urlparse(seed['endpoint'])
    if (endpoint.scheme != 'https' or endpoint.netloc != resource_id[len(prefix):] + '.azconfig.io'
            or endpoint.path not in ('', '/') or endpoint.query or endpoint.fragment):
        raise ValueError('Seed endpoint differs from the selected App Configuration store')
    if seed['tenantId'].lower() != values['AZURE_TENANT_ID'].lower() or not seed['provisioningPrincipalId']:
        raise ValueError('Seed provisioning tenant or principal is missing or differs')
    # This token comes directly from the selected CLI credential; inspect it locally,
    # never log it or resolve Key Vault references into secret values.
    encoded = credential.get_token('https://azconfig.io/.default').token.split('.')[1]
    claims = json.loads(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))
    if (claims.get('tid', '').lower() != seed['tenantId'].lower()
            or claims.get('oid', '').lower() != seed['provisioningPrincipalId'].lower()):
        raise ValueError('Active CLI principal differs from the private store provisioning identity')
    private_ranges = [ipaddress.ip_network(value) for value in
                      ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', 'fc00::/7')]
    addresses = {ipaddress.ip_address(result[4][0]) for result in resolve(endpoint.hostname, 443)}
    if not addresses or any(not any(address in network for network in private_ranges) for address in addresses):
        raise ValueError('App Configuration does not resolve privately; run from the configured VNet')


def seed_settings(client, settings, deadline, clock=time.monotonic, sleep=time.sleep):
    from azure.appconfiguration import ConfigurationSetting
    from azure.core import MatchConditions
    from azure.core.exceptions import HttpResponseError, ResourceNotFoundError

    waiting = False

    def request(operation):
        nonlocal waiting
        while True:
            if clock() >= deadline:
                raise TimeoutError('Private App Configuration seed deadline elapsed')
            try:
                return operation()
            except HttpResponseError as error:
                if error.status_code != 403:
                    raise
                remaining = deadline - clock()
                if remaining <= 0:
                    raise TimeoutError('App Configuration Data Owner role did not propagate before the deadline') from None
                if not waiting:
                    print('Waiting for the selected provisioning identity role to propagate', flush=True)
                    waiting = True
                sleep(min(5, remaining))

    changed = 0
    for item in settings:
        key, value, content_type = item['key'], item['value'], item['contentType']
        try:
            existing = request(lambda: client.get_configuration_setting(key=key))
        except ResourceNotFoundError:
            existing = None
        if existing is None or (existing.value, existing.content_type or '') != (value, content_type):
            desired = ConfigurationSetting(key=key, value=value, content_type=content_type,
                                           tags=existing.tags if existing else {}, etag=existing.etag if existing else None)
            if existing is None:
                request(lambda: client.add_configuration_setting(desired))
            else:
                request(lambda: client.set_configuration_setting(desired, match_condition=MatchConditions.IfNotModified))
            changed += 1
        verified = request(lambda: client.get_configuration_setting(key=key))
        if (verified.value, verified.content_type or '') != (value, content_type):
            raise RuntimeError('App Configuration readback differs; reconcile concurrent configuration changes')
    print(f'Private App Configuration: verified {len(settings)} settings; changed {changed}', flush=True)
    return changed


def seed_from_deployment(command, values, deployment='appconfig', required=False):
    from deployHooks import azure

    seed = azure(command, values, ['deployment', 'group', 'show', '-g', values['AZURE_RESOURCE_GROUP'],
                                  '-n', deployment, '--query', 'properties.outputs.privateSeed.value'], secret=True)
    if not seed:
        if required:
            raise ValueError('Private seed output is missing; deploy the private App Configuration template first')
        return 0
    from azure.appconfiguration import AzureAppConfigurationClient
    from azure.identity import AzureCliCredential

    account = json.loads(command.run(['az', 'account', 'show', '--query', '{tenant:tenantId,id:id}', '-o', 'json']))
    if account != {'tenant': values['AZURE_TENANT_ID'], 'id': values['AZURE_SUBSCRIPTION_ID']}:
        raise ValueError('Active CLI identity differs from the selected environment')
    # Account scope and token claims are checked explicitly, including managed-identity
    # CLI sessions that do not support an additional --tenant token argument.
    credential = AzureCliCredential(subscription=values['AZURE_SUBSCRIPTION_ID'], process_timeout=30)
    try:
        validate_seed(seed, values, credential)
        with AzureAppConfigurationClient(seed['endpoint'], credential, retry_total=0,
                                         connection_timeout=10, read_timeout=30) as client:
            return seed_settings(client, seed['settings'], min(command.deadline, time.monotonic() + 600))
    except (ValueError, TimeoutError, RuntimeError):
        raise
    except Exception as error:
        # SDK/CLI diagnostics may contain configuration values. Keep them out of logs.
        status = getattr(error, 'status_code', None)
        raise RuntimeError(f'Private App Configuration seed failed ({type(error).__name__}, HTTP {status}); '
                           'check private connectivity, role scope, and concurrent edits') from None
    finally:
        credential.close()


def main():
    from deployHooks import Commands

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tenant', required=True, help='Expected Azure CLI tenant ID')
    parser.add_argument('--subscription', required=True, help='Expected Azure CLI subscription ID')
    parser.add_argument('--resource-group', required=True, help='Deployment resource group')
    parser.add_argument('--deployment', default='appconfig',
                        help='Nested deployment that exposes the privateSeed output (default appconfig)')
    parser.add_argument('--timeout-seconds', type=int, default=600, help='Overall deadline in seconds (default 600)')
    args = parser.parse_args()
    command = Commands(args.timeout_seconds)
    values = {'AZURE_TENANT_ID': args.tenant, 'AZURE_SUBSCRIPTION_ID': args.subscription,
              'AZURE_RESOURCE_GROUP': args.resource_group}
    seed_from_deployment(command, values, args.deployment, required=True)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print(f'Private configuration check could not run: {type(error).__name__}: {error}', file=sys.stderr)
        sys.exit(2)
