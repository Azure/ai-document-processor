# Operations

Day-to-day checks and procedures for an installed pipeline. The examples read
names from the azd environment; run them from the repository root with that
environment selected. On a private installation, run them from a machine in the
virtual network.

PowerShell:

```powershell
$group = azd env get-value AZURE_RESOURCE_GROUP
$app = azd env get-value PROCESSING_FUNCTION_APP_NAME
$base = (azd env get-value PROCESSING_FUNCTION_URL) + '/api'
$key = az functionapp keys list -g $group -n $app --query functionKeys.default -o tsv
```

Bash:

```sh
group=$(azd env get-value AZURE_RESOURCE_GROUP)
app=$(azd env get-value PROCESSING_FUNCTION_APP_NAME)
base="$(azd env get-value PROCESSING_FUNCTION_URL)/api"
key=$(az functionapp keys list -g "$group" -n "$app" --query functionKeys.default -o tsv)
```

## Check health and the deployed commit

`GET /api/health` requires a function key in both review modes. It returns the
deployed commit, the Python version and the versions of the main packages:

```powershell
Invoke-RestMethod "$base/health" -Headers @{ 'x-functions-key' = $key }
```

```sh
curl -sS -H "x-functions-key: $key" "$base/health"
```

It returns HTTP 503 when `BUILD_COMMIT` is missing or a listed package is not
installed. The postdeploy hook sets `BUILD_COMMIT` to the checkout's commit, with
`-dirty` appended when the checkout had uncommitted changes. To read it without
calling the app:

```sh
az functionapp config appsettings list -g "$group" -n "$app" --query "[?name=='BUILD_COMMIT'].value | [0]" -o tsv
```

If health returns 404 and the portal shows no functions, the app failed to load.
See [troubleshooting](troubleShootingGuide.md); on a private installation, first
check that the App Configuration seed completed
([private networking](privateNetworking.md#private-app-configuration-initialization)).

## Find stuck or failed documents

**With review on**, every document that reaches extraction has a review record.
A step that fails five times moves the case to `needs_attention` and waits for an
operator until `operator_wait_hours` (default 168) passes. List those cases and
retry or cancel them through the review API or page
([human review](humanReview.md#using-the-review-api)):

```sh
curl -sS -H "x-functions-key: $key" "$base/reviews?status=needs_attention&limit=100"
```

Fix the cause first (for example a missing release container or a model quota
problem), then `POST /reviews/{id}/retry`.

**With review off**, there is no review record and no `needs_attention` state. A
document whose step fails five times ends as a failed Durable orchestration and no
silver output is written. Find failed and long-running instances with the Durable
Functions HTTP API, which uses the task-hub system key. This key can also send
review events, so keep it out of logs and URLs:

```powershell
$hubKey = az functionapp keys list -g $group -n $app --query systemKeys.durabletask_extension -o tsv
$root = (azd env get-value PROCESSING_FUNCTION_URL) + '/runtime/webhooks/durabletask/instances'
Invoke-RestMethod "$($root)?runtimeStatus=Failed&top=50&showInput=true" -Headers @{ 'x-functions-key' = $hubKey }
Invoke-RestMethod "$($root)?runtimeStatus=Running,Pending&top=50&showInput=true" -Headers @{ 'x-functions-key' = $hubKey }
```

```sh
hubKey=$(az functionapp keys list -g "$group" -n "$app" --query systemKeys.durabletask_extension -o tsv)
root="$(azd env get-value PROCESSING_FUNCTION_URL)/runtime/webhooks/durabletask/instances"
curl -sS -H "x-functions-key: $hubKey" "$root?runtimeStatus=Failed&top=50&showInput=true"
curl -sS -H "x-functions-key: $hubKey" "$root?runtimeStatus=Running,Pending&top=50&showInput=true"
```

Each instance's `input` names the blob. Exceptions are also in Application Insights
(**Logs**, `exceptions` table). To process a failed document again after fixing the
cause, upload it to `bronze` again, or start it with
`POST /api/client` and body `{"name": "<blob name>"}`. On a private installation
with polling ingestion, a blob whose content is unchanged is not started twice, so
upload it again (which gives it a new ETag) rather than relying on the next poll.

[Review telemetry](reviewMonitoring.md) has queries for review events, and
[tracing](TelemetryMonitoringInfo.md) has queries that follow one document.

## Rotate keys

Function keys, the host master key and the Durable task-hub key all carry
authority over the pipeline (see [keys and trust](humanReview.md#keys-and-trust)).
Rotate them if exposed. Without `--key-value`, Azure generates a new value.

| Key | Command | Then |
| --- | --- | --- |
| Default function key | `az functionapp keys set -g <group> -n <app> --key-type functionKeys --key-name default` | Give the new value to every key-mode caller |
| Host master key | `az functionapp keys set -g <group> -n <app> --key-type masterKey --key-name _master` | Nothing in this repository stores it |
| Durable task-hub key | `az functionapp keys set -g <group> -n <app> --key-type systemKeys --key-name durabletask_extension` | Management URLs returned earlier by `/api/client` stop working |
| Blob extension key | `az functionapp keys set -g <group> -n <app> --key-type systemKeys --key-name blobs_extension` | Recreate the Event Grid subscription (below) |

The Event Grid subscription on a public installation delivers to a URL that
contains the `blobs_extension` key. The postdeploy hook keeps an existing
subscription as it is, so after rotating that key delete the subscription and run
the hook to create it with the new key. Uploads made in between are not delivered;
start them with `POST /api/client` afterwards.

```sh
az eventgrid system-topic event-subscription delete -g "$group" \
  --system-topic-name "$(azd env get-value BRONZE_SYSTEM_TOPIC_NAME)" --name bronze-blob-trigger --yes
azd hooks run postdeploy
```

If `BRONZE_EVENT_SUBSCRIPTION_NAME` is set in the azd environment, use that name
instead of `bronze-blob-trigger`.

The Entra browser sign-in secret expires after 30 days; see
[renew the browser sign-in secret](humanReview.md#renew-the-browser-sign-in-secret).

## Turn review off with cases waiting

Cases that started with review on keep their captured settings after review is
turned off; they keep waiting and expire on their original schedule. Drain them,
then turn review off. See [turning review off](humanReview.md#turning-review-off).

## Upgrade

Before deploying code that changes the orchestration, stop new uploads, let
running instances finish and drain open review cases
(see [safe upgrades](humanReview.md#retention-sampling-and-safe-upgrades)). Then
read the [upgrade notes](../CHANGELOG.md#upgrade-notes) and run `azd provision` and
`azd deploy` (or `azd up`). On a private installation with a jump VM, set
`VM_SOURCE_REPOSITORY` and `VM_SOURCE_COMMIT` to the new published commit before
provisioning again.

## Uninstall

1. Delete the Azure resources: `azd down` (add `--force` to skip the confirmation),
   or delete the resource group. `azd down --purge` also permanently deletes
   soft-deleted resources where Azure allows it.
2. Soft-deleted resources remain after deletion and keep their names reserved:
   - **Key Vault**: purge protection is on, so it stays soft-deleted for 90 days
     and cannot be purged.
   - **App Configuration**: purge protection is on, so it stays soft-deleted for
     7 days and cannot be purged.
   - **AI Foundry, Document Intelligence and Speech accounts**: soft-deleted for 48
     hours. Purge them with
     `az cognitiveservices account purge -l <location> -g <group> -n <name>` if
     `azd down --purge` did not.

   Resource names are derived from the subscription, environment name and region,
   so reinstalling with the same three values while a vault or store is still
   soft-deleted conflicts with it. Use a new environment name, or recover the
   soft-deleted resource with `az keyvault recover` or `az appconfig recover`.
3. In Entra mode, delete the review application registration, which also removes
   its service principal and role assignments:
   `az ad app delete --id <REVIEW_AUTH_CLIENT_ID>`. Delete any test applications
   created for approver tokens.
4. Delete the local `.review-auth/` folder and the azd environment folder under
   `.azure/` when no longer needed. Both are ignored by Git and may hold settings
   for the deleted installation.

## What costs money with review off

Turning review off removes review work, not infrastructure. These resources are
created and billed whether or not review is on:

- **Function hosting**: a Dedicated App Service plan (`S2` by default, with Always
  On) is billed while it exists. Flex Consumption is billed mainly for execution.
- **Cosmos DB**: the conversation history, data sources and `reviews` containers each use
  autoscale throughput up to 1,000 RU/s, billed at no less than 10% of that maximum
  per container, plus storage.
- **App Configuration** (Standard tier), billed per day.
- **Storage accounts**, **Key Vault**, **Application Insights** and **Log
  Analytics**: billed by use and data ingested.
- **AI Foundry model deployment, Document Intelligence and Speech**: billed by use.
- With network isolation: **private endpoints** and **private DNS zones**, billed
  per hour and per zone; with a jump VM, the **VM**, its disk and **Azure Bastion**
  (Standard); with `AZURE_DEPLOY_VPN=true`, the **VPN gateway**. Deallocate the VM
  when not in use, or deploy without it (`AZURE_DEPLOY_VM=false`).

Check current prices for your region in the
[Azure pricing calculator](https://azure.microsoft.com/pricing/calculator/).
