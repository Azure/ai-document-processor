# Troubleshooting

See also [operations](operations.md) for health checks, stuck documents and key
rotation, and the [deployment guide](OFFICIAL-DEPLOYMENT-GUIDE.md#troubleshooting)
for quota and Event Grid deployment problems.

## Deployment

### Functions don't show up in the portal

`azd deploy` succeeds, but no functions appear in the portal and `/api/health`
returns 404.

- Check the log stream and Application Insights exceptions for start-up errors.
- On a private installation, check that the App Configuration seed completed; the
  app cannot load its functions without it. See
  [private networking](privateNetworking.md#private-app-configuration-initialization),
  then restart the app.
- Check that the app can reach the Functions host storage account (network access
  and private DNS), and that its managed identity has Storage Blob Data Contributor,
  Storage Queue Data Contributor and Storage Table Data Contributor on it.
- Do not deploy a `local.settings.json` with the function package.
- Run the app locally (see the [README](../README.md#start-the-function-locally))
  to rule out version or `ModuleNotFoundError` problems.

### "Required deployment environment outputs are missing"

The deployment hooks read `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`,
`AZURE_RESOURCE_GROUP`, `PROCESSING_FUNCTION_APP_NAME`, `AZURE_STORAGE_ACCOUNT` and
`BRONZE_SYSTEM_TOPIC_NAME` from the azd environment. List them with
`azd env get-values`. Set any missing input with `azd env set`, most often
`azd env set AZURE_TENANT_ID <tenant-id>`. The others are deployment outputs: run
`azd provision` again, or for a deployment made with Azure CLI import them as shown
in [private networking](privateNetworking.md). Then re-run the hook with
`azd hooks run <hook name>`.

### "Active CLI identity differs from the selected environment"

The Azure CLI account does not match the azd environment's tenant and subscription.
Run `az login --tenant <tenant-id>` and `az account set --subscription <subscription-id>`
with the values from `azd env get-values`, then run the command again.
"Environment identity differs from the calling process" means `AZURE_TENANT_ID` or
`AZURE_SUBSCRIPTION_ID` in your shell differs from the azd environment; clear or
correct the shell variable.

### "Install pipeline/requirements-dev.txt in the hook Python environment"

The hooks run with `PYTHON` if set, otherwise `python` on `PATH`. Install the
development requirements into that interpreter; see
[evaluation](evaluation.md#check-every-deployment).

### Provisioning refuses the ingestion settings

The preprovision and predeploy hooks, and the app at start-up, check
`FUNCTION_APP_HOST_PLAN`, `AZURE_NETWORK_ISOLATION` and `BLOB_TRIGGER_SOURCE` (the
preprovision hook also checks `FUNCTION_APP_SKU`):

| Message | Fix |
| --- | --- |
| Private automatic blob ingestion requires Dedicated with LogsAndContainerScan or FlexConsumption with PrivateTimerScan | With network isolation, Event Grid cannot reach the app. Set `BLOB_TRIGGER_SOURCE` to `LogsAndContainerScan` (Dedicated) or `PrivateTimerScan` (Flex Consumption) |
| FlexConsumption does not support polling blob triggers | Use `PrivateTimerScan` with Flex Consumption |
| PrivateTimerScan requires private FlexConsumption hosting | Use it only with `FlexConsumption` and `AZURE_NETWORK_ISOLATION=true` |
| BLOB_TRIGGER_SOURCE must be EventGrid, LogsAndContainerScan or PrivateTimerScan | Correct the spelling |
| FUNCTION_APP_SKU FC1 is the Flex Consumption plan | With `Dedicated`, set `FUNCTION_APP_SKU` to a Dedicated size such as `S2`, or clear it. `FC1` is only for `FlexConsumption`, which uses it whatever the setting |

### "Dedicated hosting requires live Always On=true"

Dedicated hosting needs Always On so that triggers keep running. The template sets
it; the hook does not change it. Something else, such as a policy or automation,
turned it off. Turn it back on with
`az functionapp config set -g <group> -n <app> --always-on true`, find what changed
it, and re-run the hook.

### Event Grid subscription errors in the postdeploy hook

- "Another pipeline Event Grid listener exists": another subscription on the bronze
  system topic already delivers to a pipeline app. Delete the one that is no longer
  wanted, or set `BRONZE_EVENT_SUBSCRIPTION_NAME` to the existing subscription's name.
- "Existing Event Grid pipeline destination or duplicate differs" or "is not
  Succeeded": inspect the subscription in the portal (system topic, **Event
  Subscriptions**), delete it if it is wrong, and run `azd hooks run postdeploy`.
- "Polling must be the sole pipeline bronze listener": a private installation still
  has an Event Grid subscription to the app. Delete it and re-run the hook.
- "Blob extension key is not ready": the app has not finished starting. Wait a
  few minutes and re-run the hook.

The hook never deletes a subscription. Subscriptions that deliver elsewhere, such
as security tooling, are left alone.

### Cosmos DB analytical storage error on upgrade

Installations created from the earlier template have analytical storage enabled on
the Cosmos DB account. Azure cannot disable analytical storage on an existing
account, and the current template leaves it off by default, so provisioning an
upgrade can fail on the Cosmos DB account. Before upgrading such an installation,
run `azd env set COSMOS_ANALYTICAL_STORAGE true` so the template matches the
account. See the [upgrade notes](../CHANGELOG.md#upgrade-notes).

### Setting a Key Vault reference on Windows

Key Vault references contain parentheses, for example
`@Microsoft.KeyVault(SecretUri=...)`, which Windows command processing can break
when passed to `az functionapp config appsettings set --settings`. Put the settings
in a file and pass the file instead:

```json
[{ "name": "REVIEW_NOTIFY_URL", "value": "@Microsoft.KeyVault(SecretUri=https://<vault>.vault.azure.net/secrets/<name>)", "slotSetting": false }]
```

```sh
az functionapp config appsettings set -g <group> -n <app> --settings @settings.json
```

Prefer setting `REVIEW_NOTIFY_SECRET_URI` or `REVIEW_AUTH_SECRET_URI` with
`azd env set` and running `azd provision`, which avoids the problem.

### Jump VM bootstrap failed

The bootstrap logs are on the VM in
`C:\WindowsAzure\Logs\CMFAI_CustomScriptExtension.txt` and
`C:\WindowsAzure\Logs\adp-bootstrap-*`. Its checkout is
`C:\github\ai-document-processor`. For package-feed failures, follow the recovery
steps in [private networking](privateNetworking.md).

### "Operation cannot be completed without additional quota"

Request quota for the named SKU, or choose another region. See the quota
prerequisites in the [README](../README.md#pre-requisites).

## Runtime

### "The specified queue does not exist" (QueueNotFound) warnings

The Functions runtime and the Durable Functions extension check for their storage
queues before creating them, so HTTP 404 `QueueNotFound` warnings are expected at
start-up and after a task hub is created. They need no action if processing works.
If documents are not processed and the warnings repeat, check that the app's
managed identity has Storage Queue Data Contributor on the Functions host storage
account and that the account is reachable.

### Audio files fail with "No permission to access this outbound connection"

This section covers both audio failures: the speech step fails with
`Speech submission failed: HTTP 403 Forbidden: No permission to access this outbound connection.`,
or with `Speech transcription failed: InvalidUri: Authentication failed for recordings URI.`

**403 at submission.** The AI Services account restricts outbound network access
(`restrictOutboundNetworkAccess`), so the Speech batch service may reach only the
hosts in its `allowedFqdnList`. The template lists the data storage account's blob
endpoint there and gives the account's system-assigned identity Storage Blob Data
Reader on the data storage account; the speech step sends a plain blob URL with no
SAS, and Speech reads it with that identity. Installations provisioned from an
earlier template have no allow-list: provision again. After a change to the list,
allow up to 15 minutes before every submission is accepted; earlier ones can still
fail this way.

**InvalidUri after submission.** The submission was accepted, but Speech could not
read the blob. There are two causes:

- The AI Services identity lacks Storage Blob Data Reader on the data storage
  account.
- The data storage account's network `bypass` does not include `AzureServices`.
  On a private installation the account has public network access disabled and
  default action `Deny`; Speech reaches it only through that trusted Azure services
  exception. A policy that hardens storage accounts may remove it.

Check the live settings (PowerShell; the resource names are in the azd
environment or the deployment outputs):

```powershell
$ai = '<ai-services-account>'; $data = '<data-storage-account>'; $rg = '<resource-group>'
az cognitiveservices account show -g $rg -n $ai --query "{restrict:properties.restrictOutboundNetworkAccess, allowed:properties.allowedFqdnList}" -o json
$principal = az cognitiveservices account show -g $rg -n $ai --query identity.principalId -o tsv
$dataId = az storage account show -g $rg -n $data --query id -o tsv
az role assignment list --assignee $principal --scope $dataId --query "[].roleDefinitionName" -o tsv
az storage account show -g $rg -n $data --query networkRuleSet.bypass -o tsv
```

Expect `allowed` to list `<data-storage-account>.blob.core.windows.net`, the role
list to include `Storage Blob Data Reader`, and the bypass to include
`AzureServices`. Provisioning again restores all three.

**After fixing the cause.** With review on, the failed case is in `needs_attention`
at `speechToText`. Once the cause is fixed (or the allow-list has had its 15
minutes), retry it with `POST /reviews/{id}/retry`; the step runs again and the
case continues. Cancel it only if you do not want the document processed. With
review off, the orchestration fails after five attempts; upload the file again.

**Testing with `data/hello.wav`.** With review on and the shipped invoice prompt
and rules, this file transcribes as "Hello." and then stops at the review gate with
mostly empty fields, because it is not an invoice. That is expected; the speech
step worked.

### A changed setting has no effect

Each case captures its review settings (whether review and notifications are on,
the rules file's contents, the release container) when it starts, and keeps them.
A case already in flight when you change an app setting or the rules file keeps
the old values, and a case picked up before the app's workers load the new
setting also starts with the old ones. After changing a setting, stop and start
the app, then check the input snapshot of a new case: read its Durable instance
with `showInput=true` (see
[find stuck or failed documents](operations.md#find-stuck-or-failed-documents))
and look at `review` and `settings` in `input`. The human review guide describes
this for [Entra settings](humanReview.md#entra-identity-and-roles).

### A document did not produce output

See [find stuck or failed documents](operations.md#find-stuck-or-failed-documents).

## Human review

### Review API returns 401, 403 or 409

- **401**: no credential. In key mode, send the function key in the
  `x-functions-key` header. In Entra mode, send `Authorization: Bearer <token>` for
  `api://<review application client ID>`, or sign in to the page first.
- **403**: signed in, but without the required role. Assign `Review.Approver` or
  `Review.Operator` (and any per-rule `approver_role`) and get a new token or sign
  in again. See [Entra identity and roles](humanReview.md#entra-identity-and-roles).
  A 403 with an empty body comes from the platform instead; see the next section.
- **409** "This case has ended (<status>); the command was not applied": the case
  is `completed`, `rejected`, `cancelled` or `expired`. Read it with
  `GET /reviews/{id}`.
- **409** "This case is no longer awaiting review": the case was already decided
  and is processing or waiting for an operator.
- **409** "This identity has already approved this case": a second approval must
  come from a different identity.
- **409** "Retry is available only for a case in needs_attention".

### A command stays pending

HTTP 202 with `confirmation: pending` means the command was delivered but not yet
confirmed. Do not resend it. Poll `GET /reviews/{id}` until its `command_id`
appears in `history` (the entry's `event` says whether it was applied; a
`*_not_applied` entry gives the reason in `not_applied`) or the case reaches
`completed`, `rejected`, `cancelled` or `expired`, in which case the command was
not applied. See [using the review API](humanReview.md#using-the-review-api). If neither happens,
check the case's Durable instance as described in
[a stuck or broken case](operations.md#a-stuck-or-broken-case). On Flex
Consumption under load, a queued message has been observed to be handled about
five minutes late, with the correct outcome afterwards; wait that long before
treating a pending command there as stuck.

### Signed-in callers are rejected before the review API

A 403 with an empty body in Entra mode means the platform (App Service
Authentication) rejected the calling application, not the review API; the review
API's own 403 has a JSON `error`. With `REVIEW_AUTH_ALLOWED_CLIENT_IDS` empty,
service principals and managed identities were refused this way on Flex
Consumption but admitted on Dedicated; once the list is set, any application not
in it is refused on both plans. List every calling application and the review
application's own client ID (needed for browser sign-in), then run
`azd provision`; changing the azd variable alone changes nothing, and the new list
took about a minute to apply after provisioning. The token must also come from the app's tenant and carry an `oid`
claim. See [allowed callers](humanReview.md#allowed-callers).

### Browser sign-in stopped working after about a month

The client secret created by `setupReviewAuth.py --vault` expires after 30 days.
See [renew the browser sign-in secret](humanReview.md#renew-the-browser-sign-in-secret).

## Evaluation

### Evaluation exits with code 2

Exit code 1 means the evaluation ran and the scores failed the thresholds. Exit
code 2 means it could not finish: the report's `status` is `incomplete` (some
documents did not finish before the timeout, listed under `pending`) or `error`
(see `error`, including cleanup failures). Read the report, by default
`eval-reports/post-deploy.json` for the postdeploy hook. Raise the timeout for
polling ingestion, which can take several minutes to start each document.
