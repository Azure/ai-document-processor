# Automatic ingestion with private endpoints

The supported automatic blob-ingestion configurations are:

| Function hosting | Public endpoint | `BLOB_TRIGGER_SOURCE` | Support |
| --- | --- | --- | --- |
| Dedicated or Flex Consumption | Enabled | `EventGrid` (default) | Existing event-driven ingestion |
| Dedicated | Disabled | `LogsAndContainerScan` | Supported: private polling ingestion |
| Dedicated | Disabled | `EventGrid` | Refused: Event Grid cannot reach the app |
| Flex Consumption | Disabled | `PrivateTimerScan` | Supported: a monitored timer lists bronze over Private Link |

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
This flow runs on your existing runner, not on a jump VM, and needs an azd that
has `azd env config set`. That command does not exist in azd 1.14.0, the version
the jump VM's bootstrap installs: there it prints the `azd env` help and exits 0
without setting anything.

For private Flex, use `FlexConsumption` and `PrivateTimerScan` in place of
`Dedicated` and `LogsAndContainerScan` in the provisioning steps. Use SKU
`FC1` in a Flex-enabled region with available regional memory quota. Each Flex
worker uses 2,048 MB. The template delegates the integration subnet to
`Microsoft.App/environments` for Flex. The default Dedicated SKU is `S2`; set `FUNCTION_APP_SKU` to change it.
A new jump VM also needs VM-family quota for the selected `vmSize` (eight vCPUs
for the default `Standard_D8s_v5`). Both plans require quota for the selected
model, deployment type and region.

Check quota for your subscription and region before deploying; the regions in
examples are examples, and one may have no quota for a given SKU in your
subscription. A preflight or deployment failure that reports a quota limit of 0
is the symptom. From Bash (Git Bash on Windows), with the `quota` CLI extension:

```sh
./commandUtils/quota/check-asp-quota.sh -l <region> -s <subscription-id>
./commandUtils/quota/check-vm-quota.sh -l <region> -s <subscription-id>
```

The first lists App Service plan SKUs with a non-zero limit, including the chosen
`FUNCTION_APP_SKU` (`S2` by default for Dedicated); the second covers the VM size.

### New jump VM: ARM first, then private hooks and deployment

The initial runner cannot use the new VM before it exists. Provision infrastructure
with Azure CLI from the already authenticated provisioning identity, then run the
data-plane hooks and application deployment inside the VNet. Do not run the first
`azd provision` from an external laptop: its postprovision hook needs private access
and the selected seed identity. A failed hook is not a completed provision.

#### Resource group

Both flows deploy into an existing resource group. Create it first, in the region
you will deploy to:

```sh
az group create --name <resource-group> --location <region> --subscription <subscription-id>
```

#### Key Vault for the VM password

The ARM flow never prompts for a VM password: the parameter file references a
secret in a Key Vault you create beforehand. Use a vault outside the deployment's
resource group (the template creates its own vault, which does not exist yet).
ARM reads the secret through Azure Resource Manager, so the vault needs template
deployment enabled, and the deploying identity needs
`Microsoft.KeyVault/vaults/deploy/action` on it (Owner and Contributor include it;
Key Vault Secrets User alone does not). Whoever writes the secret needs Key Vault
Secrets Officer on an RBAC vault. Its network rules must allow Azure Resource
Manager to read it. See Microsoft's
[template-secret requirements](https://learn.microsoft.com/en-us/azure/azure-resource-manager/templates/key-vault-parameter).

```powershell
$vault = 'YOUR_PASSWORD_VAULT'          # globally unique
$vaultGroup = 'YOUR_PASSWORD_VAULT_GROUP'
az keyvault create --name $vault --resource-group $vaultGroup --location FUNCTION_AND_VM_REGION --enabled-for-template-deployment true --enable-rbac-authorization true --output none
$vaultId = az keyvault show --name $vault --resource-group $vaultGroup --query id -o tsv
# The secret writer: your own object ID here. Allow a few minutes for the role to apply.
az role assignment create --assignee-object-id PROVISIONER_OBJECT_ID --assignee-principal-type User --role 'Key Vault Secrets Officer' --scope $vaultId --output none
# Write the password from a file only you can read, then delete the file.
az keyvault secret set --vault-name $vault --name VM_PASSWORD_SECRET_NAME --file PATH_TO_PASSWORD_FILE --output none
$vaultId   # goes into the parameter file as EXISTING_PASSWORD_VAULT_RESOURCE_ID
```

The password must be 6-72 characters and contain three of lower case, upper case,
digits and symbols. It is the password of the VM user `adp-user` (or `vmUserName`)
for Bastion sign-in. For an existing vault, run
`az keyvault update --name $vault --enabled-for-template-deployment true`.

#### Parameter file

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
    "aoaiLocation": {"value": "MODEL_REGION"},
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

For private Flex Consumption, change these values in the same file. The template
always uses SKU `FC1` for Flex and ignores `functionAppSKU` (see the quota notes
above for FC1):

```json
    "functionAppHostPlan": {"value": "FlexConsumption"},
    "blobTriggerSource": {"value": "PrivateTimerScan"},
```

`aoaiLocation` is the region of the AI Foundry account and its model deployment;
use a region with quota for the model, or the same value as `location`.
Set `principalType` to `ServicePrincipal` for an application or managed identity.
Add any intended `functionAppSKU`, VM image parameters, model region, or alternate
app/network options to this same file. It is authoritative for subsequent ARM
reprovisioning: do not substitute `azd provision`, which can reset choices absent
from the azd parameter mappings. To change a setting or upgrade later, edit this
file and run the same `az deployment group create` command again (see
[Upgrade](#upgrade)). No resource-group Contributor role is granted to
the VM. It receives Reader on the group, Website Contributor on its Function app,
Blob Data Contributor on its data account, and Data Owner on its App Configuration
store. These support the private hooks and `azd deploy`, not infrastructure changes.

#### ARM parameter names for azd settings

Other pages give settings as azd environment variables (`azd env set NAME value`).
In the ARM flow, put the matching parameter in the parameter file instead. This
table is the complete mapping from `infra/main.parameters.json`; parameters not
listed take the template defaults in `infra/main.bicep`. Values are strings in azd
and typed in the parameter file: write `true`, `false` and numbers without quotes.

| azd environment variable | ARM parameter | azd default |
| --- | --- | --- |
| `AZURE_ENV_NAME` | `environmentName` |  |
| `AZURE_LOCATION` | `location` |  |
| `AZURE_PRINCIPAL_ID` | `principalId` |  |
| `AZURE_PRINCIPAL_TYPE` | `principalType` | `User` |
| `APP_CONFIG_PROVISIONING_PRINCIPAL_ID` | `appConfigProvisioningPrincipalId` | empty |
| `APP_CONFIG_PROVISIONING_PRINCIPAL_TYPE` | `appConfigProvisioningPrincipalType` | `User` |
| `AZURE_NETWORK_ISOLATION` | `networkIsolation` |  |
| `FUNCTION_APP_HOST_PLAN` | `functionAppHostPlan` |  |
| `FUNCTION_APP_SKU` | `functionAppSKU` | empty |
| `BLOB_TRIGGER_SOURCE` | `blobTriggerSource` | `EventGrid` |
| `HOSTING_PLAN_NAME_OVERRIDE` | `hostingPlanNameOverride` | empty |
| `PROCESSING_FUNCTION_APP_NAME_OVERRIDE` | `processingFunctionAppNameOverride` | empty |
| `PRESERVE_FLEX_INTEGRATION` | `preserveFlexIntegration` | `false` |
| `ALLOW_STORAGE_KEY_ACCESS` | `allowStorageKeyAccess` | `false` |
| `AI_VISION_ENABLED` | `ai_vision_enabled` |  |
| `AZURE_DEPLOY_VM` | `deployVM` |  |
| `AZURE_DEPLOY_VPN` | `deployVPN` |  |
| `AZURE_VM_SIZE` | `vmSize` |  |
| `AZURE_VM_ANTIMALWARE` | `vmAntiMalware` | `true` |
| `VM_SOURCE_REPOSITORY` | `vmSourceRepository` | `Azure/ai-document-processor` |
| `VM_SOURCE_COMMIT` | `vmSourceCommit` | empty |
| `AOAI_LOCATION` | `aoaiLocation` |  |
| `OPENAI_DEPLOYMENT_CAPACITY` | `openaiDeploymentCapacity` | `100` |
| `AOAI_MULTI_MODAL` | `multiModal` |  |
| `LOG_CONTENT` | `logContent` | `false` |
| `OUTPUT_KEEP_FOLDERS` | `outputKeepFolders` | `false` |
| `REVIEW_AUTH_CLIENT_ID` | `reviewAuthClientId` | empty |
| `REVIEW_AUTH_ALLOWED_CLIENT_IDS` | `reviewAuthAllowedClientIds` | empty |
| `REVIEW_AUTH_SECRET_URI` | `reviewAuthSecretUri` | empty |
| `REVIEW_NOTIFY_SECRET_URI` | `reviewNotifySecretUri` | empty |
| `REVIEW_PAGE_ENABLED` | `reviewPageEnabled` | `false` |
| `HISTORY_RETENTION_DAYS` | `historyRetentionDays` | `0` |
| `REVIEW_RECORD_RETENTION_DAYS` | `reviewRecordRetentionDays` | `0` |
| `FUNCTION_MAXIMUM_INSTANCE_COUNT` | `maximumInstanceCount` | `100` |
| `HUMAN_REVIEW_ENABLED` | `humanReviewEnabled` | `false` |
| `COSMOS_ANALYTICAL_STORAGE` | `cosmosAnalyticalStorage` | `false` |
| `COSMOS_DB_REVIEWS_CONTAINER` | `reviewContainerName` | `reviews` |
| `REVIEW_CONFIG_FILE` | `reviewConfigFile` | `review.yaml` |
| `RELEASE_CONTAINER` | `releaseContainer` | `gold` |

The `AOAI_REUSE` group of variables (`*_REUSE`, `*_NAME`, `*_RESOURCE_GROUP_NAME`)
maps to fields of the single `azureReuseConfig` object; see
`infra/main.parameters.json` for the field names. `vmUserInitialPassword` has no
variable: in the azd flow, on the machine that runs `azd provision`, azd prompts
for it or reads `azd env config set infra.parameters.vmUserInitialPassword`; in the
ARM flow it is the Key Vault reference above, and nothing on the jump VM sets it. `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`,
`AZURE_RESOURCE_GROUP`, `EVAL_ON_DEPLOY`, `EVAL_TIERS` and
`BRONZE_EVENT_SUBSCRIPTION_NAME` are read by the hooks, not the template; set them
in the azd environment on the VM.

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
`C:\WindowsAzure\Logs\adp-bootstrap-*`. Sign in through Bastion (or use
[run commands](#run-the-handoff-without-bastion)) and work from that checkout with
the same environment name. The Bastion user is `adp-user` (or your `vmUserName`)
and the password is the secret in the
[Key Vault for the VM password](#key-vault-for-the-vm-password). The bootstrap
installs PowerShell 7 (`pwsh`). The commands below are written for PowerShell 7.4
or later and are not supported in Windows PowerShell 5.1: run them in a `pwsh`
terminal, or through the run-command launcher below, which starts `pwsh` for
them. The bootstrap uses its own SYSTEM
profile; an interactive user must authenticate explicitly rather than inheriting
that profile. The bootstrap installs the Chocolatey package `azd` 1.14.100, which is
azd 1.14.0 (`azd version` reports 1.14.0). It prints a warning that it is out of
date on every command; the warning is expected and the commands below work with
that version. That version has no `azd env config set`, and none of the VM steps
use it. Set the same four `AZURE_*` identity/environment values above and
`TEST_VM_MANAGED_IDENTITY_CLIENT_ID` to the returned client ID. Install the pinned
development requirements in the Python environment selected by `PYTHON`.

```powershell
$ErrorActionPreference = 'Stop'
# Stop on the first native command that fails; this does not rely on
# $PSNativeCommandUseErrorActionPreference.
function Invoke-Checked([string]$What, [scriptblock]$Command) {
  $result = & $Command
  if ($LASTEXITCODE -ne 0) { throw "$What failed with exit code $LASTEXITCODE" }
  return $result
}
Invoke-Checked 'Creating the Python environment' { python -m venv .venv }
$env:PYTHON = (Resolve-Path .venv/Scripts/python.exe).Path
Invoke-Checked 'Installing deployment dependencies' { & $env:PYTHON -m pip install -r pipeline/requirements-dev.txt }
Invoke-Checked 'az login' { az login --identity --client-id $env:TEST_VM_MANAGED_IDENTITY_CLIENT_ID --output none }
Invoke-Checked 'az account set' { az account set --subscription $env:AZURE_SUBSCRIPTION_ID }
Invoke-Checked 'azd auth login' { azd auth login --managed-identity --client-id $env:TEST_VM_MANAGED_IDENTITY_CLIENT_ID --tenant-id $env:AZURE_TENANT_ID --no-prompt }
$environments = (Invoke-Checked 'azd env list' { azd env list --output json --no-prompt }) -join "`n" | ConvertFrom-Json
$matchingEnvironments = @($environments | Where-Object { $_.Name -ceq $env:AZURE_ENV_NAME })
if ($matchingEnvironments.Count -gt 1) { throw 'Duplicate environment names' }
if ($matchingEnvironments.Count -eq 1) {
  Invoke-Checked 'azd env select' { azd env select $env:AZURE_ENV_NAME --no-prompt }
} else {
  Invoke-Checked 'azd init' { azd init --environment $env:AZURE_ENV_NAME --no-prompt }
}
$selected = Invoke-Checked 'azd env get-value' { azd env get-value AZURE_ENV_NAME --environment $env:AZURE_ENV_NAME --no-prompt }
if (([string]$selected).Trim() -cne $env:AZURE_ENV_NAME) { throw 'Selected environment differs' }
$outputs = (Invoke-Checked 'Reading deployment outputs' { az deployment group show --subscription $env:AZURE_SUBSCRIPTION_ID --resource-group $env:AZURE_RESOURCE_GROUP --name $env:AZURE_ENV_NAME --query properties.outputs --output json --only-show-errors }) -join "`n" | ConvertFrom-Json
if (-not $outputs.PROCESSING_FUNCTION_APP_NAME.value) { throw 'Deployment outputs are missing' }
foreach ($output in $outputs.PSObject.Properties) {
  Invoke-Checked "Importing $($output.Name)" { azd env set ($output.Name.ToUpperInvariant()) ([string]$output.Value.value) --environment $env:AZURE_ENV_NAME --no-prompt }
}
foreach ($name in 'AZURE_TENANT_ID', 'AZURE_SUBSCRIPTION_ID', 'AZURE_RESOURCE_GROUP') {
  Invoke-Checked "Setting $name" { azd env set $name ([Environment]::GetEnvironmentVariable($name)) --environment $env:AZURE_ENV_NAME --no-prompt }
}
Invoke-Checked 'Setting AZURE_NETWORK_ISOLATION' { azd env set AZURE_NETWORK_ISOLATION true --environment $env:AZURE_ENV_NAME --no-prompt }
$appName = $outputs.PROCESSING_FUNCTION_APP_NAME.value
$ingestion = (Invoke-Checked 'Reading ingestion settings' { az functionapp config appsettings list -g $env:AZURE_RESOURCE_GROUP -n $appName --query "[?name=='FUNCTION_APP_HOST_PLAN' || name=='BLOB_TRIGGER_SOURCE'].{name:name,value:value}" -o json }) -join "`n" | ConvertFrom-Json
if (@($ingestion).Count -ne 2) { throw 'Private ingestion settings unavailable' }
foreach ($setting in $ingestion) {
  Invoke-Checked "Setting $($setting.name)" { azd env set $setting.name $setting.value --environment $env:AZURE_ENV_NAME --no-prompt }
}
Invoke-Checked 'Private initialization (postprovision hook); do not deploy' { azd hooks run postprovision --environment $env:AZURE_ENV_NAME --no-prompt }
Invoke-Checked 'azd deploy' { azd deploy --environment $env:AZURE_ENV_NAME --no-prompt }
```

Each native command's exit code is checked, so a failed step, `azd deploy`
included, ends the block with an error and a non-zero exit code. Run it under
`pwsh`: in a `pwsh` terminal on the VM, or from a run command through the launcher
in the next section, never as the run-command script itself.

The loop refreshes local values from the exact ARM deployment, including the app
selected for azd deployment. It does not copy credentials or the private parameter
file to the VM. The ordinary postprovision hook verifies/seeds configuration and
uploads initial prompts; predeploy and postdeploy hooks then run normally. To
evaluate each deployment, set `EVAL_ON_DEPLOY` (and optionally `EVAL_TIERS`) in the
VM's azd environment, where the hooks run, before `azd deploy`; see
[evaluation](evaluation.md):

```powershell
azd env set EVAL_ON_DEPLOY true --environment $env:AZURE_ENV_NAME --no-prompt
azd env set EVAL_TIERS core --environment $env:AZURE_ENV_NAME --no-prompt   # optional; unset runs every tier
```

`azd env get-value` for a name that was never set fails with an error that the
key was not found in the environment values. That only means the value is unset,
and the hooks then use their default (`EVAL_ON_DEPLOY` off, every tier).
Neither an ARM success nor a VM installation alone establishes an exercised app.

#### Run the handoff without Bastion

Instead of signing in through Bastion, you can run the same commands on the VM
with `az vm run-command` from the provisioning machine. They run as SYSTEM, which
suits the managed-identity sign-in above. Use managed run commands
(`az vm run-command create`) with asynchronous execution and a timeout for long
steps such as dependency installation, `azd hooks run postprovision` and
`azd deploy`, then poll for the result; the older `az vm run-command invoke` waits
on the call and is limited to 90 minutes. Put `Set-Location
C:\github\ai-document-processor` and the environment values at the top of each
script, because each run starts a new process. Do not put secrets in the script:
it is stored on the VM resource. The instance view keeps only the last several
kilobytes of output, cut at the start, so write a log file on the VM and read its
tail in a later run command.

Run commands use Windows PowerShell 5.1, not `pwsh`. Under 5.1
`$PSNativeCommandUseErrorActionPreference` has no effect, and `Start-Transcript`
does not record the output of native commands such as `az` and `azd`. So do not
run the handoff block directly as the run-command script: build a short 5.1
launcher that writes it to the VM, runs it under `pwsh`, redirects all of its
output to a log with `*>`, and exits with its exit code. With the handoff commands
(environment values, `Set-Location C:\github\ai-document-processor` and the block
above) in a local `handoff.ps1`:

```powershell
$handoff = Get-Content -Raw -LiteralPath handoff.ps1
if ($handoff -match "(?m)^'@") { throw "handoff.ps1 must not contain a line starting with '@" }
$launcher = @(
  "New-Item -ItemType Directory -Force -Path C:\adp | Out-Null"
  "Set-Content -LiteralPath C:\adp\handoff.ps1 -Encoding UTF8 -Value @'"
  $handoff
  "'@"
  "& 'C:\Program Files\PowerShell\7\pwsh.exe' -NoProfile -NonInteractive -ExecutionPolicy Bypass -File C:\adp\handoff.ps1 *> C:\adp\handoff.log"
  "`$code = `$LASTEXITCODE"
  "Get-Content -LiteralPath C:\adp\handoff.log -Tail 40"
  "exit `$code"
) -join "`r`n"
Set-Content -LiteralPath launcher.ps1 -Value $launcher -Encoding UTF8
```

A failed step then shows as a non-zero exit code in the run command's result,
and `C:\adp\handoff.log` on the VM holds the full output. Because the launcher
runs under Windows PowerShell 5.1, the log also shows anything `pwsh` wrote to
standard error wrapped as `NativeCommandError` entries (for example
`pwsh.exe : fatal: ...`); these wrappers are not failures in themselves, and the
exit code is the thing to trust. Error output from `pwsh` can also leave ANSI
colour codes in the log.

To pass a secret or token to a run command, use `--protected-parameters` rather
than the script text: protected values are not returned when the run command is
read back. Each `name=value` becomes a named script parameter, so the launcher
declares it with `param([string]$ReviewToken)` on its first line and passes it on
(for example `$env:REVIEW_ACCESS_TOKEN = $ReviewToken` before starting `pwsh`).
The value is still visible on your own command line and in its history. Build
the launcher with those two lines added:

```powershell
$handoff = Get-Content -Raw -LiteralPath handoff.ps1
if ($handoff -match "(?m)^'@") { throw "handoff.ps1 must not contain a line starting with '@" }
$launcher = @(
  'param([string]$ReviewToken)'
  "New-Item -ItemType Directory -Force -Path C:\adp | Out-Null"
  "Set-Content -LiteralPath C:\adp\handoff.ps1 -Encoding UTF8 -Value @'"
  $handoff
  "'@"
  "`$env:REVIEW_ACCESS_TOKEN = `$ReviewToken"
  "& 'C:\Program Files\PowerShell\7\pwsh.exe' -NoProfile -NonInteractive -ExecutionPolicy Bypass -File C:\adp\handoff.ps1 *> C:\adp\handoff.log"
  "`$code = `$LASTEXITCODE"
  "Get-Content -LiteralPath C:\adp\handoff.log -Tail 40"
  "exit `$code"
) -join "`r`n"
Set-Content -LiteralPath launcher.ps1 -Value $launcher -Encoding UTF8
```

`pwsh` inherits the environment variable, so `handoff.ps1` reads it as
`$env:REVIEW_ACCESS_TOKEN`. Then create the run command with the value:

```powershell
az vm run-command create -g $env:AZURE_RESOURCE_GROUP --vm-name $vm --location $vmLocation --name adp-token --script '@launcher.ps1' --protected-parameters "ReviewToken=$token" --async-execution true --output none
```

Pass the VM's own region with `--location`: when it differs from the resource
group's, `az vm run-command create` fails with `NotFound` without it.

The VM must be running. On a deallocated VM, run commands (and the ARM update of
its script extension during an upgrade) fail with `Cannot modify extensions in
the VM when the VM is not running`. Start it first with
`az vm start -g <resource-group> -n <vm>`. Subscriptions with automation that
shuts down idle VMs can deallocate it during a long step; if that happens, start
it again and rerun the step.

```powershell
$ErrorActionPreference = 'Stop'
$vm = az vm list -g $env:AZURE_RESOURCE_GROUP --query "[0].name" -o tsv
$vmLocation = az vm show -g $env:AZURE_RESOURCE_GROUP -n $vm --query location -o tsv
az vm run-command create -g $env:AZURE_RESOURCE_GROUP --vm-name $vm --location $vmLocation --name adp-deploy --script '@launcher.ps1' --async-execution true --timeout-in-seconds 7200 --output none
if ($LASTEXITCODE -ne 0) { throw 'Run command was not created' }
do {
    Start-Sleep -Seconds 30
    $view = az vm run-command show -g $env:AZURE_RESOURCE_GROUP --vm-name $vm --name adp-deploy --instance-view --query instanceView -o json | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or -not $view) { throw 'Run command status unavailable' }
} while ($view.executionState -in @('Pending', 'Running'))
$view.executionState; $view.exitCode; $view.output
az vm run-command delete -g $env:AZURE_RESOURCE_GROUP --vm-name $vm --name adp-deploy --yes
if ($view.executionState -ne 'Succeeded' -or $view.exitCode -ne 0) { throw "Run command ended $($view.executionState) with exit code $($view.exitCode)" }
```

Create the run command after building `launcher.ps1` above. A VM keeps at most 25
managed run commands; delete each one when finished.

#### Audio transcription

Audio transcription works on a private installation as shipped. The data storage
account keeps public network access disabled, and Speech batch transcription reads
each audio blob through the account's trusted Azure services exception
(`bypass: AzureServices`) with the AI Services account's managed identity. Keep
that bypass: without it the speech step fails with
`InvalidUri: Authentication failed for recordings URI`. See
[audio troubleshooting](troubleShootingGuide.md#audio-files-fail-with-no-permission-to-access-this-outbound-connection).

#### Notifications

The ARM parameter `reviewNotifySecretUri` (azd `REVIEW_NOTIFY_SECRET_URI`) is a
Key Vault secret URI for the notification webhook address. On a private
installation the template's own vault (`KEY_VAULT_NAME`) has no public access, and
the VM's managed identity cannot write secrets to it by default; only the
deploying identity has Key Vault Administrator there, and it must write from
inside the virtual network. A setup that works without that: keep the secret in a
separate vault that the function app can reach over its network, give the app's
managed identity Key Vault Secrets User on that vault, write the secret there, set
its versionless URI as `reviewNotifySecretUri` in the parameter file and rerun the
deployment. The app must also be able to reach the receiver through the virtual
network's outbound rules.

The role assignment must have taken effect before the app reads the reference. In
one test run the reference stayed unresolved after the setting was applied (the
cause was not established), so check its status once the deployment finishes:

```powershell
$appId = az functionapp show -g $env:AZURE_RESOURCE_GROUP -n <function-app> --query id -o tsv
az rest --method get --url "https://management.azure.com$appId/config/configreferences/appsettings?api-version=2022-03-01" --query "value[?ends_with(id, '/REVIEW_NOTIFY_URL')].properties.status" -o tsv
```

`Resolved` means the app has the address. Any other status (for example
`AccessToKeyVaultDenied`) means it does not: restart the app with
`az functionapp restart -g <resource-group> -n <function-app>` once the role
assignment is in place, then check again.
The portal shows the same status under the app's **Environment variables**. While
the reference is unresolved no notifications are sent; each attempt is recorded in
the case history as `notification_failed`, and cases are otherwise unaffected. See
[notifications in human review](humanReview.md#optional-page-and-notifications) for
the full guidance.

#### Upgrade

An installation provisioned ARM first is upgraded the same way, never with
`azd provision`:

1. Stop new uploads, let running instances finish and drain open review cases
   (see [safe upgrades](humanReview.md#retention-sampling-and-safe-upgrades)), and
   read the [upgrade notes](../CHANGELOG.md#upgrade-notes). Add to the parameter
   file any new parameter they name.
2. Make sure the jump VM is running (`az vm start -g <resource-group> -n <vm>` if
   it is deallocated; see [run the handoff without Bastion](#run-the-handoff-without-bastion)):
   ARM cannot update its script extension otherwise.
3. On the provisioning machine, check out the new published commit and run the
   provisioning block again (the PowerShell block after
   [ARM parameter names](#arm-parameter-names-for-azd-settings) that ends by
   printing the VM managed-identity client ID). It writes the commit into `vmSourceCommit` and reruns `az deployment group
   create`. The VM's script extension uses `vmSourceCommit` as its update tag, so
   a new commit reruns the bootstrap: it fetches that commit, moves the checkout
   at `C:\github\ai-document-processor` to it, reinstalls the development
   requirements and verifies the configuration seed. The bootstrap stops if the
   checkout has changes to tracked files; leave the VM checkout unedited. An
   unchanged commit does not rerun it.
4. On the VM (Bastion or [run commands](#run-the-handoff-without-bastion)), run the
   handoff block again from the same checkout: it refreshes the azd environment
   from the deployment outputs, runs the postprovision hook and `azd deploy`.
5. Check that `GET /api/health` reports the new commit
   (see [operations](operations.md#check-health-and-the-deployed-commit)).

#### Review sign-in on a private installation

For Entra mode, register the review application with
[`scripts/setupReviewAuth.py`](humanReview.md#entra-identity-and-roles). Where to
run it depends on browser sign-in:

1. **Bearer tokens only (no `--vault`).** The script only calls Microsoft Graph and
   `azd env set`, so run it from any machine signed in as an identity that can
   register applications, with an azd environment of the same name. It creates the
   registration in your tenant and stores its ID as `REVIEW_AUTH_CLIENT_ID` in that
   environment and prints it as `application_id`.
2. **Browser sign-in (`--vault`).** The script also stores a client secret in the
   deployment's Key Vault (`KEY_VAULT_NAME`), which has no public access. Run it
   from inside the virtual network (for example on the VM, signed in interactively
   with `az login`, not with the VM's managed identity, which cannot register
   applications), as an identity that can register applications and write secrets
   to that vault. The template grants the deploying identity (`principalId`) Key
   Vault Administrator on it. The script stores the secret's URI as
   `REVIEW_AUTH_SECRET_URI` in the azd environment and in its state file
   (`.review-auth/state.json`, `secret_uri`).

Then apply the values. In the ARM flow, add `reviewAuthClientId`, any
`reviewAuthAllowedClientIds` and, for browser sign-in, `reviewAuthSecretUri` to the
parameter file and run the same `az deployment group create` command again (see
[Upgrade](#upgrade) for the command); do not run `azd provision`. The deployment
has no output for the review application ID, so the handoff's import does not set
`REVIEW_AUTH_CLIENT_ID` on the VM. If you ran `setupReviewAuth.py` on the VM in the
same azd environment, it is already set there; otherwise set it on the VM yourself,
once, after the registration and before using the token examples in the human
review guide, which read it from there:
`azd env set REVIEW_AUTH_CLIENT_ID <application_id> --environment $env:AZURE_ENV_NAME --no-prompt`.
Later handoff runs keep it. With an existing private runner, run `azd provision`. Then stop and start the function app as described in
[human review](humanReview.md#entra-identity-and-roles).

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
function Invoke-Checked([string]$What, [scriptblock]$Command) {
  $result = & $Command
  if ($LASTEXITCODE -ne 0) { throw "$What failed with exit code $LASTEXITCODE" }
  return $result
}
function Read-RecoveredOutput($deployment, $output) {
  $result = (Invoke-Checked "Reading $deployment/$output" { az deployment group show --subscription $env:AZURE_SUBSCRIPTION_ID --resource-group $env:AZURE_RESOURCE_GROUP --name $deployment --query "{state:properties.provisioningState,value:properties.outputs.$output.value}" --output json --only-show-errors }) -join "`n" | ConvertFrom-Json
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
$settings = (Invoke-Checked 'Reading live settings' { az functionapp config appsettings list --subscription $env:AZURE_SUBSCRIPTION_ID --resource-group $env:AZURE_RESOURCE_GROUP --name $values.PROCESSING_FUNCTION_APP_NAME --query "[?name=='AZURE_NETWORK_ISOLATION' || name=='FUNCTION_APP_HOST_PLAN' || name=='BLOB_TRIGGER_SOURCE' || name=='DataStorage__accountName'].{name:name,value:value}" --output json --only-show-errors }) -join "`n" | ConvertFrom-Json
foreach ($setting in $settings) { $values[$setting.name] = $setting.value }
if ($values.AZURE_NETWORK_ISOLATION -ne 'true' -or "$($values.FUNCTION_APP_HOST_PLAN)/$($values.BLOB_TRIGGER_SOURCE)" -notin ('Dedicated/LogsAndContainerScan','FlexConsumption/PrivateTimerScan') -or $values.DataStorage__accountName -ne $values.AZURE_STORAGE_ACCOUNT) { throw 'Live private ingestion settings differ' }
$values.Remove('DataStorage__accountName')
foreach ($entry in $values.GetEnumerator()) {
  Invoke-Checked "Setting $($entry.Key)" { azd env set $entry.Key $entry.Value --environment $env:AZURE_ENV_NAME --no-prompt }
}
Invoke-Checked 'Private initialization (postprovision hook); do not deploy' { azd hooks run postprovision --environment $env:AZURE_ENV_NAME --no-prompt }
Invoke-Checked 'azd deploy' { azd deploy --environment $env:AZURE_ENV_NAME --no-prompt }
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
