# Automatic ingestion with private endpoints

The supported automatic blob-ingestion configurations are:

| Function hosting | Public endpoint | `BLOB_TRIGGER_SOURCE` | Support |
| --- | --- | --- | --- |
| Dedicated or Flex Consumption | Enabled | `EventGrid` (default) | Existing event-driven ingestion |
| Dedicated | Disabled | `LogsAndContainerScan` | Private polling ingestion |
| Dedicated | Disabled | `EventGrid` | Refused: Event Grid cannot reach the app |
| Flex Consumption | Disabled | `PrivateTimerScan` | A monitored timer lists bronze over Private Link |

Event Grid push does not deliver through private endpoints. VNet integration
provides outbound connectivity; it does not provide Event Grid an inbound path.
See the [Event Grid private-endpoint limitation](https://learn.microsoft.com/en-us/azure/event-grid/managed-service-identity#private-endpoints)
and [Flex migration guidance](https://learn.microsoft.com/en-us/azure/azure-functions/migration/migrate-plan-consumption-to-flex).

Start from a clean committed checkout. Install
the [deployment tool prerequisites](evaluation.md) in the Python environment used
by the hooks (`PYTHON`, or `python` on PATH). Use the same environment name, tenant,
subscription and resource group throughout. Stop on any failed command.

Run the evaluation, load-test and other data scripts from a runner that can reach
the private storage: a VNet-connected machine with private DNS resolution, or, for
storage behind a network security perimeter, a path and identity the perimeter
allows. Use the same identity and network path for a trial run and a full run.

### Existing private runner, without a new VM

From an initialized azd environment (with subscription, location, resource group
and `AZURE_PRINCIPAL_ID` set, as in the [README](../README.md#deployment-instructions))
on a runner that already reaches the private services, set the options before
provisioning:

```sh
azd env set AZURE_TENANT_ID <tenant-id> --no-prompt
azd env set AZURE_NETWORK_ISOLATION true --no-prompt
azd env set FUNCTION_APP_HOST_PLAN Dedicated --no-prompt
azd env set BLOB_TRIGGER_SOURCE LogsAndContainerScan --no-prompt
azd env set AZURE_DEPLOY_VM false --no-prompt
azd env set AZURE_DEPLOY_VPN false --no-prompt
# The template requires a VM password even without a VM.
azd env config set infra.parameters.vmUserInitialPassword "<value>" --no-prompt
azd provision --no-prompt
azd deploy --no-prompt
```

The password must be 6-72 characters and contain three of lower case, upper case,
digits and symbols. It is stored only in the local, Git-ignored azd environment.

For private Flex, use `FlexConsumption` and `PrivateTimerScan` in place of
`Dedicated` and `LogsAndContainerScan` in the provisioning steps. Use SKU
`FC1` in a Flex-enabled region with available regional memory quota. Each Flex
worker uses 2,048 MB. The template delegates the integration subnet to
`Microsoft.App/environments` for Flex. The default Dedicated SKU is `S2`; set `FUNCTION_APP_SKU` to change it.
A new jump VM also needs VM-family quota for the selected `vmSize` (eight vCPUs
for the default `Standard_D8s_v5`). Both plans require quota for the selected
model, deployment type and region.

### New jump VM: ARM first, then private hooks and deployment

The initial runner cannot use the new VM before it exists. Provision infrastructure
with Azure CLI from the already authenticated provisioning identity, then run the
data-plane hooks and application deployment inside the VNet. Do not run the first
`azd provision` from an external laptop: its postprovision hook needs private access
and the selected seed identity. A failed hook is not a completed provision.

Prepare a resolved ARM parameter file outside Git and set `ADP_ARM_PARAMETERS` to
its absolute path. **Do not pass `infra/main.parameters.json` to Azure CLI**: its
`${...}` values are azd substitutions, not resolved ARM values. The following example
uses a Key Vault reference for the VM password; the provisioning identity and vault
must meet Microsoft's [template-secret requirements](https://learn.microsoft.com/en-us/azure/azure-resource-manager/templates/key-vault-parameter).
An approved private parameter file with a secure password value is also supported;
never put the password in command-line arguments or output. Replace the uppercase
placeholders with your existing resource group, location and identity details.

```json
{
  "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
  "contentVersion": "1.0.0.0",
  "parameters": {
    "environmentName": {"value": "PRIVATE_ENVIRONMENT"},
    "location": {"value": "FUNCTION_AND_VM_REGION"},
    "deploymentTags": {"value": {}},
    "principalId": {"value": "PROVISIONER_OBJECT_ID"},
    "principalType": {"value": "User"},
    "networkIsolation": {"value": true},
    "functionAppHostPlan": {"value": "Dedicated"},
    "blobTriggerSource": {"value": "LogsAndContainerScan"},
    "deployVM": {"value": true},
    "humanReviewEnabled": {"value": true},
    "vmSourceRepository": {"value": ""},
    "vmSourceCommit": {"value": ""},
    "vmUserInitialPassword": {
      "reference": {
        "keyVault": {"id": "EXISTING_PASSWORD_VAULT_RESOURCE_ID"},
        "secretName": "VM_PASSWORD_SECRET_NAME"
      }
    }
  }
}
```

Set `principalType` to `ServicePrincipal` for an application or managed identity.
Add any intended `functionAppSKU`, VM image parameters, model region, or alternate
app/network options to this same file. It is authoritative for subsequent ARM
reprovisioning: do not substitute `azd provision`, which can reset choices absent
from the azd parameter mappings. No resource-group Contributor role is granted to
the VM. It receives Reader on the group, Website Contributor on its Function app,
Blob Data Contributor on its data account, and Data Owner on its App Configuration
store. These support the private hooks and `azd deploy`, not infrastructure changes.

In PowerShell 7.4 or later, set `AZURE_ENV_NAME`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`,
`AZURE_RESOURCE_GROUP` and `ADP_ARM_PARAMETERS` for the intended deployment. Replace
`YOUR_GITHUB_OWNER` with the owner of the published fork containing this checkout.
The following fills the VM source fields from the current full 40-character commit
and deploys the resolved parameters without invoking azd hooks:

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$env:VM_SOURCE_REPOSITORY = 'YOUR_GITHUB_OWNER/ai-document-processor'
$env:VM_SOURCE_COMMIT = (git rev-parse HEAD).Trim()
if ($env:VM_SOURCE_COMMIT -notmatch '^[0-9a-f]{40}$') { throw 'A full published commit is required' }
$parameters = Get-Content -Raw -LiteralPath $env:ADP_ARM_PARAMETERS | ConvertFrom-Json
if ($parameters.parameters.environmentName.value -ne $env:AZURE_ENV_NAME) { throw 'Environment name differs' }
$parameters.parameters.vmSourceRepository.value = $env:VM_SOURCE_REPOSITORY
$parameters.parameters.vmSourceCommit.value = $env:VM_SOURCE_COMMIT
$parameters | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $env:ADP_ARM_PARAMETERS -Encoding utf8
az deployment group create --subscription $env:AZURE_SUBSCRIPTION_ID --resource-group $env:AZURE_RESOURCE_GROUP --name $env:AZURE_ENV_NAME --template-file infra/main.bicep --parameters "@$env:ADP_ARM_PARAMETERS" --query properties.provisioningState --output tsv --only-show-errors
if ($LASTEXITCODE -ne 0) { throw 'ARM provisioning failed; inspect it before continuing' }
$outputs = az deployment group show --subscription $env:AZURE_SUBSCRIPTION_ID --resource-group $env:AZURE_RESOURCE_GROUP --name $env:AZURE_ENV_NAME --query properties.outputs --output json --only-show-errors | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw 'Could not read deployment outputs' }
$vmManagedIdentityClientId = [string]$outputs.TEST_VM_MANAGED_IDENTITY_CLIENT_ID.value
$parsedClientId = [guid]::Empty
if ([string]::IsNullOrWhiteSpace($vmManagedIdentityClientId) -or -not [guid]::TryParse($vmManagedIdentityClientId, [ref]$parsedClientId)) { throw 'VM managed-identity client ID is missing or invalid' }
$vmManagedIdentityClientId
```

Wait for the ARM deployment, including the VM extension and configuration seed,
to succeed. Retain the returned VM managed-identity client ID. The VM bootstrap
checks out the pinned commit to `C:\github\ai-document-processor` and logs to
`C:\WindowsAzure\Logs\CMFAI_CustomScriptExtension.txt` and
`C:\WindowsAzure\Logs\adp-bootstrap-*`. Sign in through Bastion and work from that
checkout with the same environment name. The bootstrap uses its own SYSTEM
profile; an interactive user must authenticate explicitly rather than inheriting
that profile. Set the same four `AZURE_*` identity/environment values above and
`TEST_VM_MANAGED_IDENTITY_CLIENT_ID` to the returned client ID. Install the pinned
development requirements in the Python environment selected by `PYTHON`.

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
python -m venv .venv
$env:PYTHON = (Resolve-Path .venv/Scripts/python.exe).Path
& $env:PYTHON -m pip install -r pipeline/requirements-dev.txt
if ($LASTEXITCODE -ne 0) { throw 'Deployment dependencies failed to install' }
az login --identity --client-id $env:TEST_VM_MANAGED_IDENTITY_CLIENT_ID --output none
az account set --subscription $env:AZURE_SUBSCRIPTION_ID
azd auth login --managed-identity --client-id $env:TEST_VM_MANAGED_IDENTITY_CLIENT_ID --tenant-id $env:AZURE_TENANT_ID --no-prompt
$environments = azd env list --output json --no-prompt | ConvertFrom-Json
$matchingEnvironments = @($environments | Where-Object { $_.Name -ceq $env:AZURE_ENV_NAME })
if ($matchingEnvironments.Count -gt 1) { throw 'Duplicate environment names' }
if ($matchingEnvironments.Count -eq 1) {
  azd env select $env:AZURE_ENV_NAME --no-prompt
} else {
  azd init --environment $env:AZURE_ENV_NAME --no-prompt
}
if ((azd env get-value AZURE_ENV_NAME --environment $env:AZURE_ENV_NAME --no-prompt).Trim() -cne $env:AZURE_ENV_NAME) { throw 'Selected environment differs' }
$outputs = az deployment group show --subscription $env:AZURE_SUBSCRIPTION_ID --resource-group $env:AZURE_RESOURCE_GROUP --name $env:AZURE_ENV_NAME --query properties.outputs --output json --only-show-errors | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or -not $outputs.PROCESSING_FUNCTION_APP_NAME.value) { throw 'Deployment outputs are missing' }
foreach ($output in $outputs.PSObject.Properties) {
  azd env set ($output.Name.ToUpperInvariant()) ([string]$output.Value.value) --environment $env:AZURE_ENV_NAME --no-prompt
  if ($LASTEXITCODE -ne 0) { throw 'Could not import deployment output' }
}
azd env set AZURE_TENANT_ID $env:AZURE_TENANT_ID --environment $env:AZURE_ENV_NAME --no-prompt
azd env set AZURE_SUBSCRIPTION_ID $env:AZURE_SUBSCRIPTION_ID --environment $env:AZURE_ENV_NAME --no-prompt
azd env set AZURE_RESOURCE_GROUP $env:AZURE_RESOURCE_GROUP --environment $env:AZURE_ENV_NAME --no-prompt
azd env set AZURE_NETWORK_ISOLATION true --environment $env:AZURE_ENV_NAME --no-prompt
$appName = $outputs.PROCESSING_FUNCTION_APP_NAME.value
$ingestion = az functionapp config appsettings list -g $env:AZURE_RESOURCE_GROUP -n $appName --query "[?name=='FUNCTION_APP_HOST_PLAN' || name=='BLOB_TRIGGER_SOURCE'].{name:name,value:value}" -o json | ConvertFrom-Json
if ($ingestion.Count -ne 2) { throw 'Private ingestion settings unavailable' }
foreach ($setting in $ingestion) { azd env set $setting.name $setting.value --environment $env:AZURE_ENV_NAME --no-prompt }
azd hooks run postprovision --environment $env:AZURE_ENV_NAME --no-prompt
if ($LASTEXITCODE -ne 0) { throw 'Private initialization failed; do not deploy' }
azd deploy --environment $env:AZURE_ENV_NAME --no-prompt
```

The loop refreshes local values from the exact ARM deployment, including the app
selected for azd deployment. It does not copy credentials or the private parameter
file to the VM. The ordinary postprovision hook verifies/seeds configuration and
uploads initial prompts; predeploy and postdeploy hooks then run normally. Enable
`EVAL_ON_DEPLOY` as described in [evaluation](evaluation.md) when validating a release.
Neither an ARM success nor a VM installation alone establishes an exercised app.

The VM bootstrap runs unattended as SYSTEM. It does not install GitHub Desktop,
update WSL, or install editor extensions into that account's profile. These tools
are not required for the Windows deployment commands. If needed, install them
separately after signing in as the interactive VM user; their setup is not a
bootstrap prerequisite.

Chocolatey HTTP 503 feed failures receive at most three attempts, ten seconds
apart, within the bootstrap deadline; a zero exit code with that failure is not
accepted. Required commands and Python/azd versions are checked before checkout
and authentication. After a terminal bootstrap failure, inspect its logs and
installed tools before retrying; confirm no installer remains active. Keep the
published source pin and note any manual repair. A manual repair does not change
the failed status of the extension or deployment.

For a terminal package-feed failure with no installer still running, the VM's
existing privileged bootstrap runner can resume only missing required packages.
Set the original tenant/subscription/group/environment and managed-identity client
and principal IDs, plus the full published repair commit in `VM_SOURCE_COMMIT`.
The principal ID is not a deployment output; read it with
`az identity list -g $env:AZURE_RESOURCE_GROUP --query "[?clientId=='$env:TEST_VM_MANAGED_IDENTITY_CLIENT_ID'].principalId" -o tsv`.
This command also resumes the pinned checkout, explicit identity verification,
development dependencies and configuration seed; it skips existing commands and
optional GUI/npm setup. It does not redeploy infrastructure or clear failed ARM
status. After it succeeds, continue the same-environment handoff below and normal
hooks and deployment.

```powershell
$ErrorActionPreference = 'Stop'
if ($env:VM_SOURCE_COMMIT -notmatch '^[0-9a-f]{40}$') { throw 'A full published repair commit is required' }
$recoveryScript = 'C:\WindowsAzure\Logs\adp-bootstrap-recovery.ps1'
Invoke-WebRequest -UseBasicParsing -Uri "https://raw.githubusercontent.com/$env:VM_SOURCE_REPOSITORY/$env:VM_SOURCE_COMMIT/infra/install.ps1" -OutFile $recoveryScript -TimeoutSec 60
& powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $recoveryScript -azureTenantID $env:AZURE_TENANT_ID -azureSubscriptionID $env:AZURE_SUBSCRIPTION_ID -AzureResourceGroupName $env:AZURE_RESOURCE_GROUP -AzdEnvName $env:AZURE_ENV_NAME -ManagedIdentityClientId $env:TEST_VM_MANAGED_IDENTITY_CLIENT_ID -ManagedIdentityPrincipalId $env:TEST_VM_MANAGED_IDENTITY_PRINCIPAL_ID -SourceRepository $env:VM_SOURCE_REPOSITORY -SourceCommit $env:VM_SOURCE_COMMIT -ResumeAfterPackageFailure
if ($LASTEXITCODE -ne 0) { throw 'Scoped bootstrap recovery failed; inspect logs before continuing' }
```

If the failed parent deployment has no outputs, import the needed values from its
successful nested deployments instead. In the same authenticated VM environment,
set `PROCESSING_FUNCTION_APP_NAME` to the exact app from the provisioning record;
do not select an app by shared service tags. After selecting the exact existing azd
environment (or initializing it only when absent) with the commands above,
run this PowerShell 7.4 block instead of the parent-output loop above. It reads only
named non-secret outputs and live ingestion settings; it does not rerun provisioning.

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
function Read-RecoveredOutput($deployment, $output) {
  $result = az deployment group show --subscription $env:AZURE_SUBSCRIPTION_ID --resource-group $env:AZURE_RESOURCE_GROUP --name $deployment --query "{state:properties.provisioningState,value:properties.outputs.$output.value}" --output json --only-show-errors | ConvertFrom-Json
  if ($result.state -ne 'Succeeded' -or -not $result.value) { throw "Required output unavailable: $deployment/$output" }
  return [string]$result.value
}
$values = [ordered]@{
  AZURE_TENANT_ID = $env:AZURE_TENANT_ID
  AZURE_SUBSCRIPTION_ID = $env:AZURE_SUBSCRIPTION_ID
  AZURE_RESOURCE_GROUP = $env:AZURE_RESOURCE_GROUP
  PROCESSING_FUNCTION_APP_NAME = (Read-RecoveredOutput $env:PROCESSING_FUNCTION_APP_NAME 'name')
  AZURE_LOCATION = (Read-RecoveredOutput $env:PROCESSING_FUNCTION_APP_NAME 'location')
  PROCESSING_FUNCTION_URL = ('https://' + (Read-RecoveredOutput $env:PROCESSING_FUNCTION_APP_NAME 'defaultHostname'))
  AZURE_STORAGE_ACCOUNT = (Read-RecoveredOutput 'storage' 'name')
  FUNCTION_STORAGE_ACCOUNT = (Read-RecoveredOutput 'procfuncstorage' 'name')
  BRONZE_SYSTEM_TOPIC_NAME = (Read-RecoveredOutput 'bronzeEventGridTopic' 'name')
  APP_CONFIG_NAME = (Read-RecoveredOutput 'appconfig' 'name')
}
if ($values.PROCESSING_FUNCTION_APP_NAME -ne $env:PROCESSING_FUNCTION_APP_NAME) { throw 'Recovered app differs' }
$values.FUNCTION_APP_NAME = $values.PROCESSING_FUNCTION_APP_NAME
$settings = az functionapp config appsettings list --subscription $env:AZURE_SUBSCRIPTION_ID --resource-group $env:AZURE_RESOURCE_GROUP --name $values.PROCESSING_FUNCTION_APP_NAME --query "[?name=='AZURE_NETWORK_ISOLATION' || name=='FUNCTION_APP_HOST_PLAN' || name=='BLOB_TRIGGER_SOURCE' || name=='DataStorage__accountName'].{name:name,value:value}" --output json --only-show-errors | ConvertFrom-Json
foreach ($setting in $settings) { $values[$setting.name] = $setting.value }
if ($values.AZURE_NETWORK_ISOLATION -ne 'true' -or "$($values.FUNCTION_APP_HOST_PLAN)/$($values.BLOB_TRIGGER_SOURCE)" -notin ('Dedicated/LogsAndContainerScan','FlexConsumption/PrivateTimerScan') -or $values.DataStorage__accountName -ne $values.AZURE_STORAGE_ACCOUNT) { throw 'Live private ingestion settings differ' }
$values.Remove('DataStorage__accountName')
foreach ($entry in $values.GetEnumerator()) {
  azd env set $entry.Key $entry.Value --environment $env:AZURE_ENV_NAME --no-prompt
}
azd hooks run postprovision --environment $env:AZURE_ENV_NAME --no-prompt
azd deploy --environment $env:AZURE_ENV_NAME --no-prompt
```

Keep `PYTHON` set to the pinned development environment and use the explicit
managed-identity authentication shown earlier. The normal hooks still check live
configuration, seed the private store, upload initial prompts, stamp the deployed
commit and evaluate when enabled. Model metadata is read from live configuration;
this recovery does not invent missing parent outputs or change the failed status.

Run deployment hooks and data-plane tools from a host with access to the private
services. The template keeps the Function public endpoint disabled. Startup,
preprovision and predeploy checks reject combinations outside the table at the
top of this page. Direct ARM
deployers must supply the same Bicep parameters and run the hooks; do not bypass
their compatibility check when publishing application code.

Dedicated blob polling reads new or changed blobs over the existing Storage private endpoint and
calls the same handler, review snapshot and case-start logic. It can also discover
existing blobs. Microsoft lists polling latency as up to ten minutes and does not
recommend it for high-scale containers (over 100,000 blobs or over 100 updates per
second). It does not support blob-only or hierarchical-namespace storage accounts.
The template's general-purpose storage account fits this path. Adjust evaluation
timeouts for polling latency. See the [trigger comparison](https://learn.microsoft.com/en-us/azure/azure-functions/storage-considerations#trigger-on-a-blob-container).

Private Flex uses a [monitored Azure Functions timer](https://learn.microsoft.com/azure/azure-functions/functions-bindings-timer)
scheduled once per minute. It lists bronze in pages of 64 and saves its cursor in
`silver/_review-control/flex-scan.json` after dispatching each page. The next
invocation resumes from that cursor. Each sweep uses the storage service clock
so blobs modified during one sweep are eligible again in the next. The initial
sweep includes existing bronze blobs. One timer runs across the scaled instances.
Cold starts and large containers can increase discovery latency. Use immutable
names to preserve every input revision. A blob overwritten or deleted before
discovery cannot be processed as its former version. Repeated discoveries of the
same name and ETag use the same Durable instance. Retain the control blobs for
the lifetime of the input container.

The deployment hook verifies the live source, stamps `BUILD_COMMIT`, and continues
to evaluation when enabled. It creates no Event Grid webhook for polling and
refuses competing pipeline subscriptions on the bronze system topic. Unrelated
subscriptions, including security listeners, remain intact and can coexist.
Detection checks destinations as well as the configured pipeline subscription name.
Drain existing work and reconcile old pipeline subscriptions/listeners before
switching. The hook never deletes a subscription automatically. A Development
host with the production source set to polling registers just one polling listener.

To preserve an existing empty app/plan while creating a separate Dedicated app in
the same environment, set `HOSTING_PLAN_NAME_OVERRIDE` and
`PROCESSING_FUNCTION_APP_NAME_OVERRIDE` to new names before provisioning. If the
original Flex app is still integrated, also set `PRESERVE_FLEX_INTEGRATION=true`:
this keeps its `appServicesSubnet` delegation and puts the Dedicated app on the
existing `appIntSubnet` delegated to `Microsoft.Web/serverFarms`. An alternate app
gets a distinct private endpoint name; the original endpoint is retained. Defaults
are empty and retain the original names. An alternate app gets deterministic,
distinct Functions host and Durable hub IDs, avoiding shared-host-storage state
collisions. The `PROCESSING_FUNCTION_APP_NAME` output selects the exact azd service
resource, so identical service tags do not select the old app. Keep only one active
pipeline bronze listener; a separate hub does not prevent two apps from processing one upload.
Do not change existing host or hub IDs with unfinished work.

To verify automatic ingestion, upload a new blob to `bronze` from within the
private network and check that a new orchestration starts without calling
`/api/client`. With review on, check both rule release and a waiting review, then
restart the app and approve the waiting case under its unchanged instance ID.
Starting a case through the API does not test the upload trigger.

Polling sources read existing blobs as well as new ones: the first poll after
switching to `LogsAndContainerScan` or `PrivateTimerScan` can start work for blobs
already in `bronze`. Move or remove processed inputs first if that is not wanted.

## Measured polling latency and limits

In one measurement, 200 uploads automatically created 200 Durable instances.
The deployment used one Dedicated B1 instance in West US 3,
`LogsAndContainerScan`, eight upload workers, and Durable concurrency limits of
eight activities and ten orchestrators. The model was `gpt-5-mini`, version
`2025-08-07`, GlobalStandard capacity 100 in East US.

Latency is the actual Durable `createdTime` minus the UTC timestamp captured just
after each successful upload acknowledgment. It measures orchestration creation,
not extraction completion or the time the observer first noticed an instance.
Nearest-rank results for all 200 uploads were:

| Statistic | Seconds |
| --- | ---: |
| p50 | 177.313 |
| p95 | 302.829 |
| p99 | 309.907 |
| Maximum | 313.875 |

The median was about 2 minutes 57 seconds; the longest wait was about 5 minutes
14 seconds. There were no unstarted instances, negative timing samples, observed
failed/needs-attention states, or upload/read/run errors. At the final observation,
six instances had completed and 194 were still running, including 28 waiting for
review. This is one 200-document sample of time to start, not a completion or
sustained-load test, and not a latency guarantee.

For workloads that cannot tolerate waits of several minutes, a queue-based path
would need additional implementation: the uploader would enqueue the blob
reference and ETag through the Storage Queue private endpoint, and a queue-triggered
Function would consume it privately. The producer/adapter must handle the gap
between blob upload and enqueue, duplicate delivery, reconciliation and poison
messages. This repository does not implement that path. Microsoft's queue trigger
uses a [configurable idle polling interval](https://learn.microsoft.com/en-us/azure/azure-functions/functions-bindings-storage-queue-trigger#polling-algorithm)
with a one-minute maximum by default; that interval is not an end-to-end latency
guarantee. Event Grid delivery to a broker followed by private Function consumption
still has a [public-IP delivery leg](https://learn.microsoft.com/en-us/azure/event-grid/managed-service-identity#private-endpoints),
so it does not meet a requirement that all ingestion traffic stay in private IP
space. The measured polling path keeps the existing public endpoints disabled.

## Private App Configuration initialization

Complete the private seed before publishing the Function App. The Python
worker reads required configuration while loading its functions. If deployment
succeeds but the function list is empty and health returns HTTP 404, check
that the seed completed for this store under the designated identity. Follow
the verification steps below. When recovering an app that was already
published against an empty store, restart the Function App after the seed
succeeds, then check the function list and health again.

Public stores retain their existing ARM key-value deployment. Private stores omit
those child writes: ARM deployment to a private store requires additional ARM
private-link infrastructure, not just the App Configuration private endpoint.
See [Microsoft's deployment overview](https://learn.microsoft.com/en-us/azure/azure-app-configuration/quickstart-deployment-overview).
The `appconfig` nested deployment instead exposes `privateSeed`, generated from the
same settings and Key Vault reference arrays. It contains reference URIs, never
resolved Key Vault secret values. Do not print or export the output into logs.

The postprovision hook seeds the store from a VNet-connected runner and verifies
every value and content type. The optional VM bootstrap runs the same command
after installing the pinned tool dependencies. With no VM, the provisioning
principal defaults to `AZURE_PRINCIPAL_ID`/`AZURE_PRINCIPAL_TYPE`. With a VM, it
defaults to that VM's managed identity. To use another VNet runner, select
`APP_CONFIG_PROVISIONING_PRINCIPAL_ID` and `APP_CONFIG_PROVISIONING_PRINCIPAL_TYPE`
before provisioning and run the hook as that identity. If a VM is also installed,
its bootstrap will stop at seeding when it is not the selected provisioning
identity; run the seed from the selected runner instead.

For an existing VM bootstrapped from an earlier source commit, check out the new
published commit, install `pipeline/requirements-dev.txt`, and run:

```sh
python scripts/seedAppConfig.py --tenant <tenant-id> --subscription <subscription-id> --resource-group <resource-group> --timeout-seconds 600
```

The tool requires the selected CLI tenant, subscription and provisioning principal,
and private DNS resolution. It retries role-propagation 403 responses for at most
ten minutes; wrong identity or public DNS stops immediately. Writes are idempotent,
preserve tags and Key Vault reference content types, and use ETags for existing
keys. Concurrent edits fail instead of being overwritten; unrelated keys remain.
The template grants the provisioner App Configuration Data Owner on that store and
the runtime identity Data Reader on that store. Incremental ARM deployment does not
remove older role assignments: reconcile any legacy resource-group Data Owner
grants explicitly when upgrading an existing private environment.
For stores deployed with the incorrect runtime Key Vault Secrets Officer assignment,
verify the corrected App Configuration Data Reader grant before removing that exact
obsolete store-scoped assignment.

`ALLOW_STORAGE_KEY_ACCESS` remains `false` by default and now reaches both the data
and Functions host storage accounts. Set it explicitly only when key access is
required; it does not change network access or enable anonymous blob access.
