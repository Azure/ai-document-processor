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

In key mode:

```sh
curl -sS -H "x-functions-key: $key" "$base/reviews?status=needs_attention&limit=100"
```

In Entra mode the function key is refused with 401; send a bearer token for an
identity with the `Review.Operator` role instead (see
[Entra identity and roles](humanReview.md#entra-identity-and-roles)):

```powershell
Invoke-RestMethod "$base/reviews?status=needs_attention&limit=100" -Headers @{ Authorization = "Bearer $env:REVIEW_ACCESS_TOKEN" }
```

```sh
curl -sS -H "Authorization: Bearer $REVIEW_ACCESS_TOKEN" "$base/reviews?status=needs_attention&limit=100"
```

Each response holds one page; pass its `next_cursor` as `cursor` to read the next.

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

Each request returns one page of instances. When more exist, the response has an
`x-ms-continuation-token` header; send its value in a request header of the same
name to read the next page, and repeat until the header is absent. A page can hold
fewer than `top` instances even when more exist:

```powershell
$headers = @{ 'x-functions-key' = $hubKey }
do {
    $page = Invoke-WebRequest -UseBasicParsing "$($root)?runtimeStatus=Failed&top=50&showInput=true" -Headers $headers
    $page.Content | ConvertFrom-Json
    $token = $page.Headers['x-ms-continuation-token'] | Select-Object -First 1
    $headers['x-ms-continuation-token'] = $token
} while ($token)
```

Each instance's `input` names the blob. Exceptions are also in Application Insights
(**Logs**, `exceptions` table). To process a failed document again after fixing the
cause, upload it to `bronze` again, or start it with
`POST /api/client` and body `{"name": "<blob name>"}`. On a private installation
with polling ingestion, a blob whose content is unchanged is not started twice, so
upload it again (which gives it a new ETag) rather than relying on the next poll.

[Review telemetry](reviewMonitoring.md) has queries for review events, and
[tracing](TelemetryMonitoringInfo.md) has queries that follow one document.

## A stuck or broken case

A review case is stuck when commands return HTTP 202 with `confirmation: pending`
and never appear in its history, or its status does not change.

On Flex Consumption under load, during rapid scale-in, a queued Durable message
has been observed to be handled about five minutes late (once almost exactly 300
seconds), after which the case continued with the correct outcome. So a command
answered 202 `pending`, or a case not advancing, for up to about five minutes on
Flex Consumption under load is not yet a stall; apply this procedure only after
that.

Check the case's
Durable instance with the task-hub key (`$hubKey` and `$root` as above). The
instance ID is the case ID; set `$caseId` (PowerShell) or `caseId` (Bash) to it:

```powershell
$status = Invoke-RestMethod "$root/$($caseId)?showHistory=true&showHistoryOutput=false" -Headers @{ 'x-functions-key' = $hubKey }
$status.runtimeStatus
$status.historyEvents | Select-Object -Last 20 EventType, Name, FunctionName, Timestamp
```

```sh
curl -sS -H "x-functions-key: $hubKey" "$root/$caseId?showHistory=true&showHistoryOutput=false"
```

Compare `customStatus.revision` with the `revision` of the record
(`GET /api/reviews/{id}`); the orchestration sets the custom status just before it
writes the record.

- `Running`, the last event is a `TimerCreated` or a completed `updateReview`,
  the two revisions match, and every command you sent appears in the case history:
  the case is waiting for a decision, retry or its deadline. This is normal.
- `Running`, and for more than a few minutes either the last history event is an
  `EventRaised` with nothing after it (no `TaskCompleted`, `TimerCreated` or other
  event), or `customStatus.revision` is ahead of the record's: the case is stalled,
  even if the revisions match. A handled command is followed within seconds by the
  write that records it. A stall shows no failure anywhere: no exception, no
  failed function, often only an `ExternalEventDropped` line for the instance in
  the function app log. A record left at `processing` with the output
  already in the release container is the same stall after the release step.
  Versions before this release stalled this way when a second command arrived while
  a write or the release ran, and every case that needs two approvals stalled at
  the first approval. The upgrade does not restart such an instance; end it as
  below.
- `Running`, but your command never appears in the case history and the
  orchestrator fails each time it runs: every later command fails the same way.
  Hundreds of `TimerCreated` events with almost the same timestamp are the
  signature of an earlier concurrent-command failure; instances broken by it
  before the upgrade remain broken. End them as below.
- `Failed`: the orchestration ended with an error and will not continue.

To see what the function app logged for one case, run this in Application
Insights **Logs**. Durable lines start with the instance ID, for example
`<case-id>: Function 'process_blob (Orchestrator)' failed`:

```kusto
let caseId = '<case-id>';
union traces, exceptions
| where timestamp > ago(7d)
| where message has caseId or outerMessage has caseId
| project timestamp, itemType, severityLevel, message = coalesce(message, outerMessage)
| order by timestamp asc
```

From the command line, `az monitor app-insights query` (the `application-insights`
CLI extension) searches only the last hour unless you widen it with `--offset`,
whatever the query's own time filter says, and takes the query on one line:

```sh
caseId='<case-id>'
az monitor app-insights query -g <group> --app <application-insights-name> --offset 7d --analytics-query "union traces, exceptions | where message has '$caseId' or outerMessage has '$caseId' | project timestamp, itemType, severityLevel, message = coalesce(message, outerMessage) | order by timestamp asc"
```

To end a stalled or broken instance, terminate it:

```powershell
Invoke-RestMethod -Method Post "$root/$($caseId)/terminate?reason=broken" -Headers @{ 'x-functions-key' = $hubKey }
```

```sh
curl -sS -X POST -H "x-functions-key: $hubKey" "$root/$caseId/terminate?reason=broken"
```

HTTP 202 accepts the request; read the status again until it is `Terminated`. HTTP
410 means the instance had already completed, failed or been terminated.

Termination stops the orchestration only. The orchestration is the only writer of
review records, so the record keeps its last status, approvals and history (for
example `awaiting_review` with one approval), and nothing is released to `gold`
unless the release had already completed. The API still reads the record as an
open case, but accepts no command: decisions, retries and cancels return 409 with
`The case is no longer running; the command was not applied`, or with the error of
an earlier check, such as `This identity has already approved this case`. The
open-case check (`scripts/checkOpenReviews.py`) still counts the case.

Close the record by hand. Decide its final status first:

- `completed` if the release step finished: the history shows `releaseReview`
  as `TaskCompleted` (read it with `showHistoryOutput=true`), its output names the
  container and path, and that blob exists with metadata `case_id` equal to the
  case ID. Set `gold_container` and `gold_path` from that output.
- `cancelled` otherwise. Nothing was released.

To process the document again, upload it to `bronze` again, which starts a new
case.

Changing a record needs a Cosmos DB data-plane role on the account, such as
**Cosmos DB Built-in Data Contributor** (role ID
`00000000-0000-0000-0000-000000000002`). The identity that ran provisioning
(`principalId`) has it. Grant it to another principal with the command below. It
uses the account's full resource ID as the scope: a bare `--scope "/"` also means
the whole account, but Git Bash on Windows rewrites `/` into a path unless
`MSYS_NO_PATHCONV=1` is set.

```sh
account=$(az cosmosdb show -g <group> -n <cosmos-account> --query id -o tsv)
az cosmosdb sql role assignment create -g <group> -a <cosmos-account> \
  --role-definition-id 00000000-0000-0000-0000-000000000002 \
  --principal-id <principal-object-id> --scope "$account" --query name -o tsv
```

The command prints the assignment's ID; keep it to remove the assignment later
with `az cosmosdb sql role assignment delete -g <group> -a <cosmos-account>
--role-assignment-id <assignment-id> --yes`.

On a private installation the Cosmos DB account has no public access, so the
script must run inside the virtual network, on the jump VM from its checkout,
whose `.venv` already has the packages. The deploying identity has the role but
works from outside the network, and the VM's managed identity has no Cosmos DB
data role. The way that works:

1. From the provisioning machine, read the VM identity's principal ID and grant it
   the role with the command above (a management call, which works from outside
   the network):
   `az identity list -g <group> --query "[?clientId=='<TEST_VM_MANAGED_IDENTITY_CLIENT_ID>'].principalId" -o tsv`.
2. On the VM, sign in as that identity with
   `az login --identity --client-id <TEST_VM_MANAGED_IDENTITY_CLIENT_ID>` (the
   handoff already does) and run the script below. Data-plane role assignments can
   take a few minutes to apply.
3. Remove the assignment afterwards.

Alternatively, sign in on the VM with `az login` as the deploying identity, which
already has the role, and skip the grant.

Run the script with the `azure-cosmos` and `azure-identity` packages installed
(both are in `pipeline/requirements.txt`), signed in with `az login` as an
identity that has the role. Save it as `close_case.py`. Set these environment
variables: `COSMOS_DB_URI` and `COSMOS_DB_DATABASE_NAME`, which are deployment
outputs, so read them from the azd environment (on a private installation, the
VM's, filled by the handoff) with `azd env get-value COSMOS_DB_URI` and
`azd env get-value COSMOS_DB_DATABASE_NAME`; `COSMOS_DB_REVIEWS_CONTAINER` only if
the installation renamed the container (the function app setting of that name;
default `reviews`); `CASE_ID` to the case; `STATUS` to `completed` or `cancelled`;
and for `completed` also `GOLD_CONTAINER` and `GOLD_PATH`. Then run
`python close_case.py`. It saves a copy of the record for audit as
`<case-id>.before.json`, then writes the closing entry:

```python
import datetime, json, os
from azure.cosmos import CosmosClient
from azure.identity import AzureCliCredential
reviews = (CosmosClient(os.environ['COSMOS_DB_URI'], AzureCliCredential())
           .get_database_client(os.environ['COSMOS_DB_DATABASE_NAME'])
           .get_container_client(os.environ.get('COSMOS_DB_REVIEWS_CONTAINER') or 'reviews'))
case_id, status = os.environ['CASE_ID'], os.environ['STATUS']
assert status in ('completed', 'cancelled')
record = reviews.read_item(case_id, partition_key=case_id)
with open(f'{case_id}.before.json', 'w') as copy:
    json.dump(record, copy, indent=2)
now = datetime.datetime.now(datetime.timezone.utc).isoformat()
record.update(status=status, updated=now, revision=record['revision'] + 1, reason='instance_terminated')
if status == 'completed':
    record.update(gold_container=os.environ['GOLD_CONTAINER'], gold_path=os.environ['GOLD_PATH'])
record['history'].append({'event': status, 'utc': now, 'actor': 'operator', 'comment': 'Closed after the instance was terminated'})
reviews.replace_item(case_id, record)
print(status, record['revision'])
```

`GET /api/reviews/{id}` then shows the final status, commands return the
ended-case 409, and the open-case check no longer counts the case. Deleting the
record with `reviews.delete_item(case_id, partition_key=case_id)` also stops it
counting, but removes it from the review API and exports; keep the saved copy.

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

When `EVAL_ON_DEPLOY` is `true`, running the postdeploy hook also runs the
evaluation again; set it to `false` first if you only need the subscription.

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
read the [upgrade notes](../CHANGELOG.md#upgrade-notes). For an installation managed
with azd, run `azd provision` and `azd deploy` (or `azd up`); on a private
installation provisioned with azd and a jump VM, set `VM_SOURCE_REPOSITORY` and
`VM_SOURCE_COMMIT` to the new published commit before provisioning again. An
installation provisioned ARM first (a parameter file and `az deployment group
create`) is upgraded by rerunning that deployment with the new commit and then the
handoff on the VM, not with `azd provision`; see
[private networking: upgrade](privateNetworking.md#upgrade).

Each provision sets the data storage account's network rules from the template,
including an empty list of resource instance rules, so rules added outside the
template (for example by Microsoft Defender for Storage) are removed; add them
again afterwards if you need them.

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
