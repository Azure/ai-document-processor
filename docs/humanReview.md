# Durable human review

Before running the Python tools, install the dependencies and configure the
explicit environment described in [evaluation prerequisites](evaluation.md).
Run the commands from the repository root.

Choose the hosting plan and input route before provisioning.

| Hosting | Network | `FUNCTION_APP_HOST_PLAN` | `BLOB_TRIGGER_SOURCE` |
| --- | --- | --- | --- |
| Dedicated | Public | `Dedicated` | `EventGrid` |
| Flex | Public | `FlexConsumption` | `EventGrid` |
| Dedicated | Private | `Dedicated` | `LogsAndContainerScan` |
| Flex | Private | `FlexConsumption` | `PrivateTimerScan` |

For private networking, set `AZURE_NETWORK_ISOLATION=true` and run data-plane
commands from the VNet. Follow the [private installation guide](privateNetworking.md).

### Verify a fresh installation

Use the shipped invoice prompts and review rules with `HUMAN_REVIEW_ENABLED=true`.
The check expects the shipped prompt, `data/prompts.yaml`, as `prompts.yaml` in
the `prompts` container, and the shipped rules, `data/review.yaml`, as
`review.yaml`. Provisioning keeps existing files there, so an upgraded or
customized installation may have different ones. In that case, download the
current files, upload the shipped ones for the check, and restore yours afterwards.
On the selected installation's data-plane runner, set `AZURE_STORAGE_ACCOUNT`
to its data account and `REVIEW_URL` to its HTTPS API base ending in `/api`.
Supply either a review function key or an Entra access token with the approver
role, as described below. Use a fresh group before loading any other invoices.
From the root of the deployed checkout, run this PowerShell 7.4 example.

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$prefix = 'install-' + [guid]::NewGuid().ToString('N')
$headers = if ($env:REVIEW_ACCESS_TOKEN) {
    @{Authorization = "Bearer $env:REVIEW_ACCESS_TOKEN"}
} else {
    @{'x-functions-key' = $env:FUNCTION_KEY}
}
foreach ($n in '001', '002') {
    az storage blob upload --auth-mode login --account-name $env:AZURE_STORAGE_ACCOUNT --container-name bronze --name "$prefix/invoice-$n.pdf" --file "data/golden/invoice-$n.pdf" --overwrite false --only-show-errors --output none
}
$until = [datetime]::UtcNow.AddMinutes(20)
do {
    $waiting = Invoke-RestMethod "$env:REVIEW_URL/reviews?status=awaiting_review&limit=100" -Headers $headers -TimeoutSec 30
    $flagged = $waiting.items | Where-Object { $_.document_name -ceq "$prefix/invoice-002.pdf" }
    if ($flagged) { break }
    Start-Sleep -Seconds 5
} while ([datetime]::UtcNow -lt $until)
if (-not $flagged) { throw 'The flagged invoice did not reach review' }
$body = @{decision = 'approve'; actor = 'install-reviewer'} | ConvertTo-Json
$command = Invoke-RestMethod "$env:REVIEW_URL/reviews/$($flagged.id)/decision" -Method Post -Headers $headers -ContentType 'application/json' -Body $body -TimeoutSec 30
if (-not $command.command_id) { throw 'Approval command ID missing' }
$until = [datetime]::UtcNow.AddMinutes(20)
do {
    $case = Invoke-RestMethod "$env:REVIEW_URL/reviews/$($flagged.id)" -Headers $headers -TimeoutSec 30
    $cleanExists = az storage blob exists --auth-mode login --account-name $env:AZURE_STORAGE_ACCOUNT --container-name gold --name "$prefix/invoice-001.pdf-output.json" --query exists --output tsv --only-show-errors
    if ($case.status -eq 'completed' -and $cleanExists -eq 'true') { break }
    Start-Sleep -Seconds 5
} while ([datetime]::UtcNow -lt $until)
if ($case.status -ne 'completed' -or $case.approvals.Count -ne 1 -or $case.approvals[0].command_id -cne $command.command_id) { throw 'Recorded approval did not match' }
$clean = az storage blob show --auth-mode login --account-name $env:AZURE_STORAGE_ACCOUNT --container-name gold --name "$prefix/invoice-001.pdf-output.json" --query metadata -o json | ConvertFrom-Json
$reviewed = az storage blob show --auth-mode login --account-name $env:AZURE_STORAGE_ACCOUNT --container-name gold --name $case.gold_path --query metadata -o json | ConvertFrom-Json
if ($clean.released_by -ne 'rule' -or $reviewed.released_by -ne 'person' -or $reviewed.case_id -cne $flagged.id) { throw 'Gold metadata differs from the two expected releases' }
$clean, $reviewed
```

The first invoice uses an allowed vendor and qualifies for automatic release.
The second uses a vendor outside the configured list. Its review history and the
gold blob should carry the corresponding command ID and case ID, respectively.

### Review settings

With `HUMAN_REVIEW_ENABLED=false` (the default), documents follow the existing
extraction path and produce only silver output. When enabled, each new instance
captures the review settings and the contents of `prompts/review.yaml`. Updating
that file changes new cases; waiting cases retain their original rules.

The model's original result stays in silver. A clean result is released to gold
with its case ID and `released_by=rule` metadata, without creating a review record.
A flagged result waits for a person. An approval can include a corrected JSON
object or list; gold receives that value, while the review record stores the field
differences. Reject, cancel and expiry do not release the document.

Deploy `infra/main.bicep` with `humanReviewEnabled=true` and upload
[`data/review.yaml`](../data/review.yaml) to the prompt container. The infrastructure
creates the `reviews` Cosmos container, partitioned on `/id`. Existing installations
can deploy `infra/modules/db/reviews.bicep` separately, supplying `accountName` and
`databaseName`, then configure these app settings:

| Setting | Default |
| --- | --- |
| `HUMAN_REVIEW_ENABLED` | `false` |
| `COSMOS_DB_REVIEWS_CONTAINER` | `reviews` |
| `REVIEW_CONFIG_FILE` | `review.yaml` |
| `RELEASE_CONTAINER` | `gold` |
| `REVIEW_AUTH_MODE` | `key` |

In key mode, treat a key holder as an operator: the caller supplies the audit
actor, which is not an independently verified identity. Do not expose a function
key to an untrusted browser client. Entra mode uses the platform identity instead.

The rule file has a `review` mapping. `mode` is `always`, `never` or `rules`.
`when_any` tests dotted field paths, including any object in a list. Supported
operators are `>`, `>=`, `<`, `<=`, `==`, `!=`, `missing`, `in`, `not_in` and
`contains`. Numeric comparisons normalize currency punctuation. Invalid JSON,
unreadable numbers and unavailable or malformed rules require human review.
`timeout_hours`, `operator_wait_hours` and `remind_every_hours` accept positive decimals.
`approvals_required` is one or two; two approvals must come from different actor
names and concern the same corrected content. Key mode does not prove two identities.

The API returns JSON. API callers supply the function key in `x-functions-key`, not in
a URL. The optional page is the exception in key mode; see below.
Set `REVIEW_URL` to the app's HTTPS `/api` URL and keep `FUNCTION_KEY` private.

```powershell
$headers = @{ 'x-functions-key' = $env:FUNCTION_KEY }
Invoke-RestMethod -Method Get -Uri "$env:REVIEW_URL/reviews?status=awaiting_review&limit=50" -Headers $headers -TimeoutSec 30
```

Follow `next_cursor` to obtain subsequent pages. If a saved cursor returns HTTP 400, start a new listing without the cursor and match cases by ID. Pages have no global sort order:
the [Cosmos Python SDK](https://learn.microsoft.com/python/api/overview/azure/cosmos-readme)
supports resumable cross-partition tokens for streamable queries, not `ORDER BY`.
A case can be read at
`GET /reviews/{id}`; its original model output is included as `model_output` (null if
the case failed before writing it). When an approver has corrected the output and
another approval is still required, `proposed_output` and `proposed_by` hold that
correction; a later approval without `corrected_output` releases `proposed_output`,
and the page shows it in place of the model output. `GET /reviews/{id}/document`
downloads only the blob recorded for that case, with no SAS URL or arbitrary path
parameter. The current Python response binding buffers the download and rejects
documents larger than 50MB; it is not a streaming response.

After setting `CASE_ID` to a returned case ID:

```powershell
$body = @{ decision = 'approve'; actor = 'demo-reviewer'; comment = 'Checked against the document' } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "$env:REVIEW_URL/reviews/$env:CASE_ID/decision" -Headers $headers -ContentType 'application/json' -Body $body -TimeoutSec 30
```

Clients that recover from a lost response can persist a lowercase UUIDv4 and
send it as `command_id` in the decision body. Reuse it with the same case,
actor and decision body. A recorded replay returns its original command ID and
sends no new event. Reusing the ID with a different actor or decision returns
HTTP 409 once the first decision is recorded. Concurrent copies can reach the
workflow, which counts the command once. A new decision uses a new ID.

Use `decision=reject` to reject. Include `corrected_output` for corrections; invalid
model JSON requires a valid corrected object or list before approval. After Durable
accepts the event submission, HTTP 202 includes `accepted: true`, `command_id`, and
`confirmation: recorded` if the command is already in the case history. If the
15-second confirmation wait expires or its read fails, it instead returns
`confirmation: pending`. This accepts the command for processing; it does not say
the business decision is committed. A pending command can still lose a concurrent
race, expire or be superseded by cancellation. Poll `GET /reviews/{id}` and match
the `command_id` in `history`, then check the recorded status and outcome. Do not
resend while pending. Failed event submission does not return an accepted receipt.

A decision repeated after its first response confirms recording returns 409.
Before the sole writer persists that decision, identical requests can both return
pending 202 with the same command ID; they do not count as two approvals. Thus an
immediate duplicate is not guaranteed to return 409 when the first 202 is pending.
There is no separate API reservation write. The optional page keeps the submitted
case's controls disabled while pending; Refresh reads its status without repeating
the POST. Retain the command ID if leaving or reloading the page.

`POST /reviews/{id}/cancel` accepts `actor`, `comment` and `reason`.
`POST /reviews/{id}/retry` accepts `actor` and `comment` and is available only in
`needs_attention`. Both use JSON objects and the same headers as a decision.
The orchestration alone writes records; the review API only delivers Durable events.
Durable's own management API can also raise these events; see Keys and trust below.
The gate accepts both object payloads from REST and JSON-string payloads from the
Python Durable client, retaining the actor and command ID in either form.

Each business activity gets five automatic attempts, with a five-second retry
interval. This Python Durable SDK does not expose a backoff coefficient. After
exhaustion, the case records the failed step and waits for retry, cancel or the
operator deadline. Retry repeats only that step, preserving earlier activity
results. The release activity never creates a missing container. Its stable blob
path and overwrite semantics make a repeated release idempotent.

Cancel is durable and prevents subsequent steps. It cannot undo an activity already
running: the orchestration waits for that activity to settle before ending. If the
release succeeds while a cancel is pending, gold is already written, so the case
completes and history records the cancel as `cancel_too_late`. The
review helpers also work in other orchestrations; the unit suite runs them from a
small workflow with no document-pipeline imports. Every wait has a durable timer;
the flow cancels unused timers and reuses one cancellation event task.

Do not change orchestration logic under waiting instances without a versioning or
drain plan. A host restart is supported because activity results, snapshots and
events are durable; deploying incompatible orchestrator code is a different action.

Evaluation inputs under `_eval/` bypass review and release. See
[evaluation.md](evaluation.md) for the isolated golden evaluation procedure.

## Entra identity and roles

The app uses [App Service Authentication](https://learn.microsoft.com/azure/app-service/overview-authentication-authorization)
to validate tokens and browser sessions. The platform allows anonymous requests
through so Event Grid can still reach its key-protected webhook. Each review
route then requires the platform's signed-in principal. Never enable
`REVIEW_AUTH_MODE=entra` on a host without the matching platform authentication
configuration. Never use a local reverse proxy that trusts caller-supplied
identity headers.

Create the application with an account that may register applications in the
intended tenant; some tenants restrict this to administrators. Supply the
existing subscription and azd environment explicitly; the script refuses a CLI
tenant/subscription mismatch and never signs anyone in. Its private state file
allows interrupted application creation to be reconciled before another create.

The command reads its values from the azd environment. Load them into the
shell first; the hostname comes from the `PROCESSING_FUNCTION_URL` output.

```powershell
azd env get-values | ForEach-Object {
  if ($_ -match '^([^=]+)="?(.*?)"?$') { Set-Item "env:$($Matches[1])" $Matches[2] }
}
$env:FUNCTION_HOSTNAME = ([uri]$env:PROCESSING_FUNCTION_URL).Host
python scripts/setupReviewAuth.py --tenant $env:AZURE_TENANT_ID --subscription $env:AZURE_SUBSCRIPTION_ID --environment $env:AZURE_ENV_NAME --hostname $env:FUNCTION_HOSTNAME --role Review.Finance
```

The PowerShell and Bash entry points are `scripts/setupReviewAuth.ps1` and
`scripts/setupReviewAuth.sh`, with the same arguments. The script creates only its
new registration and service principal and stores `REVIEW_AUTH_CLIENT_ID` in the
selected environment. The default supports bearer-token API callers. Add
`--vault <owned-vault-name>` for browser sign-in: it creates a 30-day credential,
stores it in Key Vault, and publishes `REVIEW_AUTH_SECRET_URI`. The deployer's
identity needs permission to write that vault; the app's managed identity needs
permission to read the secret. Rotate the credential before its recorded expiry.
An interrupted secret operation stops for reconciliation rather than creating
unbounded new credentials.

Deploy the main Bicep with those values. Existing installations can apply
`infra/modules/security/review-auth.bicep`, then set `REVIEW_AUTH_MODE=entra`.
For browser sign-in, also set `REVIEW_AUTH_CLIENT_SECRET` to the Key Vault reference
and pass that setting name to the module. Restart after changing settings and
check the input snapshot of a new case: an ARM readback can precede worker refresh.

App Service can reject a signed caller before the review API sees its roles.
If the Easy Auth diagnostic reports a client-application denial, set
`REVIEW_AUTH_ALLOWED_CLIENT_IDS` in the azd environment to a comma-separated
list of the approved callers' application (client) IDs. For a direct deployment
of the authentication module, pass the same IDs as the `allowedClientIds` array.
Include every intended client. For service-to-service calls, use each calling
application's client ID. For delegated user sign-in, include the application
that obtains the user's token. The review role assignments below still apply
to the signed identity. Leaving the setting empty keeps the existing deployment
default. [Microsoft's App Service authorization policy reference](https://learn.microsoft.com/azure/app-service/configure-authentication-provider-aad#use-a-built-in-authorization-policy)

After enabling sign-in on an Event Grid deployment, upload a **new** flagged
invoice to `bronze`. Save its blob name and ETag. Check that the review API
returns an `awaiting_review` case for that name and ETag without starting the
orchestration yourself. If the upload succeeds but no case appears, check the
system topic's event subscription and the failed operation in the resource
group's Azure activity log. A **Storage Notification** 403 during registration
points to the source storage account, before the review API checks any
reviewer role. For perimeter-protected storage, inspect denied
`GetBlobServiceProperties` requests in the same time window with the network
owner. Once registration succeeds, repeat the upload with a new filename.
A manually started case tests a different path.

Before the first browser sign-in, assign the reviewer's role in the directory
that hosts the review app. In the Microsoft Entra admin center, open
**Enterprise applications** and select the review application by its application
(client) ID. Under **Users and groups**, choose **Add user/group**, select the
reviewer and the **Review.Approver** role, then select **Assign**. Assign
**Review.Operator** to anyone responsible for retry or cancel. If the reviewer
was already signed in, start a new sign-in session so the token contains the
new assignment. Verify that the approver can open the enabled review page and
that a signed-in test user with no review role receives HTTP 403.

| Operation | Required role |
| --- | --- |
| List, read, download, page | `Review.Approver` or `Review.Operator` |
| Approve or reject | `Review.Approver`, plus every matched rule's `approver_role` |
| Retry or cancel | `Review.Operator` |

A caller without a sign-in gets 401; a signed-in caller without the required
role gets 403. For commands sent through the review API, the audit actor is the
principal's object ID, even if the request body supplies another name. Two
approvals through the API must come from distinct object IDs.
A second approval from the same identity returns 409. If a second person changes
the proposed content, earlier approvals are cleared so both approve the same revision.

### Keys and trust

Role, identity and duplicate-approver checks run only in the review API. The host
master key and the Durable task-hub key (`systemKeys.durabletask_extension`) can call
Durable's management API directly and raise `ReviewDecision`, `ReviewRetry` or
`ReviewCancel` with any `actor` value, bypassing those checks. Function keys can
reach the same authority: in key mode they call the review API as an operator, and
the `POST /api/client` response includes management URLs that embed the task-hub
key. All of these keys therefore carry approval authority. Treat them as
administrator secrets, do not give them to reviewers or browser clients, and
rotate them if exposed. In Entra mode with review enabled, `POST /api/client`
returns only the instance ID, without management URLs.

To verify two-person approval, assign two test users `Review.Approver` and
any role required by the matched rule. Set `approvals_required: 2` before
uploading a fresh flagged invoice. Have each user sign in to the enabled page
in a separate browser profile. After the first approval, read the case and
verify `awaiting_review`, one entry in `approvals`, and no gold output. A
second approval request from the first identity should return 409. After the
other user approves the same content, verify two distinct user object IDs in
`approvals`, a completed case, and a gold blob with that case ID. Retain the
case ID, command IDs and gold metadata as evidence. Keep tokens, cookies and
credential-bearing headers out of the evidence.

For a bearer token acquired for `api://<application-client-id>`:

```powershell
$headers = @{ Authorization = "Bearer $env:REVIEW_ACCESS_TOKEN" }
Invoke-RestMethod -Method Get -Uri "$env:REVIEW_URL/reviews?status=awaiting_review&limit=50" -Headers $headers -TimeoutSec 30
```

## Optional page and notifications

Set `REVIEW_PAGE_ENABLED=true` to serve `/api/review`; the default is 404. The
page uses the same permissions as the API. In browser mode, first visit
`https://<function-host>/.auth/login/aad?post_login_redirect_uri=/api/review`.
It lists cases, downloads the original, edits proposed JSON, and submits the
four commands. The server still enforces permissions; hiding a button is not
authorization.

The page is intended for Entra mode. In key mode the `/api/review` route itself
requires a function key, and a browser can only send one in the query string
(`/api/review?code=<key>`), so the key appears in the URL, browser history and
logs. Use this for testing only. Once loaded, the page holds the key entered in its
form in memory and sends it in a header for API calls. The page links in
notifications do not include a key, so in key mode they return 401.

`REVIEW_NOTIFY_URL` is optional. Store its HTTPS address in Key Vault and set
`REVIEW_NOTIFY_SECRET_URI` for Bicep, or configure an equivalent Key Vault app
setting reference. The address is read inside the activity and is never saved
in the orchestration input. The trigger snapshots whether notifications are on.
An unresolved reference or a delivery error is retried and recorded as
`notification_failed`; review can still finish. Receivers should deduplicate the
stable `notification_id` or `Idempotency-Key` header.

Events are `opened`, `step_failed`, `reminder` and `closed`. Messages contain the
case ID, filename, status, due date, rule names/operators and API/page links.
They exclude observed field values, original/model output, corrections and
comments. Filenames can themselves be sensitive, so choose the receiver accordingly.
`remind_every_hours` accepts decimals and is capped to a 24-hour timer tick;
the final timeout wins over another reminder. Evaluation never calls this activity.

For private networking, reviewers must reach the app through the customer's
approved network path. Allow the chosen webhook destination through outbound
controls. A public Power Automate flow cannot directly call a private app;
use a network-integrated Logic App or an appropriate API Management deployment.

## Teams recipe

**Verification status:** This release has no end-to-end verification of a real
Teams card. A webhook catcher can establish delivery of notification JSON.
Testing Teams also requires a Power Automate flow, an authorized Teams
connection, a test channel and a reviewer.

1. In the test tenant, create a flow with an HTTP request trigger. The activity
   sends `POST` with JSON and an `Idempotency-Key` header. Use an HTTPS receiver
   that accepts the authentication provided by the configured callback URL.
   The activity does not acquire an OAuth token for Power Automate. Keep the
   callback URL in Key Vault and out of flow screenshots and logs.
2. Deduplicate on `notification_id`. On `opened`, use **Post card in a chat or
   channel** for the test channel. Include the filename, due time, rule names
   and an **Open review** URL button pointing to `links.page`. Keep the Teams
   message ID keyed by `case_id` so a reminder or `closed` event can update the
   same card. Use the enabled, Entra-authenticated review page to submit the
   decision or a correction as the signed-in reviewer.
3. For **Approve** and **Reject** inside the card, a decision endpoint needs a
   delegated token for the responder and the review API's audience. Sending
   the responder's name or object ID in a flow-owner HTTP request does not
   delegate their identity. A Teams wait-for-response card accepts a single
   response. Use separate cards for distinct required reviewers, or have each
   reviewer open the case page. An inline card implementation must validate
   the responder on the API before reporting that the decision succeeded.
   [Teams connector actions](https://learn.microsoft.com/en-us/connectors/teams/)
   and [Teams card SSO](https://learn.microsoft.com/en-us/microsoftteams/platform/task-modules-and-cards/cards/universal-actions-for-adaptive-cards/sso-adaptive-cards-universal-action).
4. To verify end to end, upload a uniquely named flagged invoice. Confirm
   `opened` appears in the flow history and the card appears in Teams. Leave
   it open for a reminder, then decide from the card or its review link.
   Check that the API recorded the actual user's object ID, the same case
   completed, gold contains its case ID, and the closed card reflects the
   recorded outcome. Retain the flow run IDs, card message ID, command ID and
   matching case history. Identify whether the decision used the page link or
   an inline action in the result.

## Duplicate delivery and replacement files

With review enabled, the trigger hashes container, path and current source ETag
into the instance ID. A short blob lease serializes starts for that path. The
index lives under `silver/_review-control/` and contains only the latest case ID
and ETag; it is trigger bookkeeping, not the case's business status. A lost start
acknowledgement is reconciled against the same Durable ID before another start.
Review-off and `_eval/` inputs retain the original start behavior.

A replacement file sends `ReviewCancel` with reason `superseded` to an older open
case before starting its replacement. `on_new_version: keep_both` disables that
cancellation. Subsequent versions use a case-ID suffix in their silver and gold
filenames so they cannot overwrite an earlier case's recorded result. Read the
paths from the case/release response rather than constructing versioned paths.
The initial version keeps the existing full-filename convention.

Document Intelligence and multimodal reads require the captured ETag. A changed
source therefore fails toward operator attention instead of silently reading
another version. The document route returns 409 when the source was replaced.
This is not a source archive: enable an appropriate source retention/versioning
policy if reviewers must retrieve overwritten originals. The inherited speech
service reads a source URL; its remote version semantics have not been verified.

The index is an additional data object in existing storage, needed because a
status read followed by a Durable start is not an atomic operation. Do not delete
these index blobs while source events can be redelivered. Deleting them removes
the persisted duplicate-delivery and latest-version reference.

## Retention, sampling and safe upgrades

`HISTORY_RETENTION_DAYS=0` disables the daily 03:00 UTC cleanup. Set a whole number
of at least 1; 30 days is a starting point. Cleanup requests terminal statuses only
and checks the last-updated time before purging each instance. Waiting, pending,
running and recently finished instances are preserved. It is bounded to 20 batches
per day. The Python SDK exposes one status-query page at a time: if the first
page contains only recently finished long-running cases, older eligible cases
can be deferred until that page becomes eligible. The cleanup log reports this
condition; review backlog and retention needs instead of assuming a complete sweep.

`REVIEW_RECORD_RETENTION_DAYS=0` keeps review records indefinitely. A positive
value is captured at case start and gives terminal records a Cosmos `ttl` and
an `expires` timestamp. Active records do not expire. The app setting accepts
fractional days for controlled tests; Bicep takes whole days. Records contain
observed values and corrections and need the same privacy controls as documents.

Set `sample_percent` between 0 and 100 to review a share of otherwise clean results.
The case-ID hash makes the sample deterministic across activity retries. 100 sends
every clean case to review; 0 leaves rule release unchanged. This sample helps find
errors outside the rules, but does not make correction rate an overall error rate.

The default host cap is 8 activities and 10 orchestrators per worker. Flex scale is
separately controlled by `FUNCTION_MAXIMUM_INSTANCE_COUNT` (default 100). These are
not global activity limits and have not been performance-tuned by the unit suite.
Set both against model and extraction quotas before load testing.

Before changing the order of orchestration calls or `review_flow.py`, pause
ingestion, let processing settle, and drain every open review:

```powershell
python scripts/checkOpenReviews.py --url $env:REVIEW_URL --tenant $env:AZURE_TENANT_ID --subscription $env:AZURE_SUBSCRIPTION_ID --timeout-seconds 300
```

Use exactly one of `FUNCTION_KEY` or `REVIEW_ACCESS_TOKEN` in the environment.
The `.ps1` and `.sh` entry points have the same arguments. This command follows
every API continuation page and counts Cosmos-backed open records; it does not
enumerate processing instances that have not yet written a review record. Check
Durable status as well before an unsafe deployment. Activity-only changes and
rules for new cases do not reorder an existing orchestration's saved history.

See [reviewMonitoring.md](reviewMonitoring.md) for event and correction queries.
# Live verification tools

These commands require a disposable test deployment, synthetic inputs, a valid
CLI identity in the explicit tenant/subscription, and the environment variables
documented in `docs/evaluation.md`. Run through any identity guard required by your
environment. They have not been exercised on the later preview code in Azure.

`scripts/reviewSmokeTest.py` operates on an existing case, so its report can show
the exact instance before and after a command. Use a different synthetic case for
each check. Restart, correction and cancel start in `awaiting_review`. Use one
approval per case. The retry check starts in `needs_attention` after five failed
`releaseReview` attempts against a missing container. Configure that container
before ingesting the case, and restore the release setting afterward. Never use an
existing container as the fault. Replace the uppercase values with your test IDs:

```sh
python scripts/reviewSmokeTest.py --case CASE_ID --check restart --app APP --resource-group GROUP --report eval-reports/restart.json
python scripts/reviewSmokeTest.py --case CASE_ID --check correction --corrected corrected.json --app APP --resource-group GROUP --report eval-reports/correction.json
python scripts/reviewSmokeTest.py --case CASE_ID --check retry --repair-container MISSING_CONTAINER --app APP --resource-group GROUP --report eval-reports/retry.json
python scripts/reviewSmokeTest.py --case CASE_ID --check cancel --app APP --resource-group GROUP --report eval-reports/cancel.json
```

`corrected.json` contains the complete output with a deliberate field correction.
Reports retain the before/after record, command times, HTTP status and live build
setting and complete command receipts. A pending 202 is followed by bounded GETs
until its command ID appears in history before a dependent check proceeds. This
does not test immediate duplicate-409 behavior while the first receipt is pending.
The restart check writes a unique comment on its approval. If reading the POST
response times out, the report retains the timeout and the CLI reads the case
until the original deadline. It can finish when the completed case has one
approval, the history comment and command ID match that approval, and the gold
blob belongs to the case. The HTTP status remains unknown. If confirmation is
incomplete, use the report's case ID and approval comment for read-only inspection.
The retry check additionally reads Durable activity history. Each command
is journaled before submission. An existing report refuses a second run; reconcile
the saved case and command receipts after an interruption. Cancel cannot undo an
activity already in flight. These checks are not a substitute for a real reviewer
using the browser page or for a multi-day waiting test.

For load testing, set review mode to `always`, one approval, an expiry of at least
two hours, and release to `gold`. Confirm the live worker has these settings before
starting. The test does not change them for you. It uploads exactly 3,000 synthetic
invoices, verifies distinct case coverage across API pages, approves with a bounded
worker pool and checks 3,000 gold metadata case IDs. It records time to all waiting,
list response time, time to approve all and cases that needed attention.

```sh
python scripts/reviewLoadTest.py --app APP --resource-group GROUP --workers 8 --timeout-seconds 3600 --journal eval-reports/load.json
```

The journal reserves the run before its first upload and each approval before its
POST. The tool reports completion only after every reserved case reaches gold.
It checks pending acknowledgements by reading case state.
To inspect a full open queue before approvals begin, add `--until-waiting`
to the first invocation. The journal records `awaiting_approvals` and contains
the original case IDs. This checkpoint submits zero decisions. Continue with
`--resume` and omit `--until-waiting` to finish the same cohort.
An existing journal prevents another load reservation. After interruption, retain
the journal, input directory and receipt directory together. Continue that same
run with the same target arguments and `--resume`; each segment is bounded to at
most 3,600 seconds. If your environment has a separate reservation guard, use its
authorized continuation procedure for the existing reservation.

```sh
python scripts/reviewLoadTest.py --app APP --resource-group GROUP --workers 8 --timeout-seconds 3600 --journal eval-reports/load.json --resume
```

Continuation checks the original bytes and ETags, and never overwrites an input.
An uncertain upload is read back before conditional creation of the same bytes.
Each load approval writes its UUID to the journal before sending it as the API command ID.
After a transport timeout, the tool reads the original case. A matching recorded
approval finishes that command. If the same source ETag is still waiting for one
approval and has no votes, it can repeat the identical decision once. A late
first request and its repeat can produce only one vote at that gate. A second
timeout leaves the journal available for an explicit resume. Older journals
reuse their original payload. Accepted or pending responses are never resent.
Pending-confirmation 202 responses, legacy HTTP 503 responses and unknown HTTP
outcomes are counted separately. A 202 alone is not completion; final case status
and gold metadata still have to reconcile. The report includes `decisions_recorded` after confirming one distinct, matching approval in the history and votes of each completed case. Timings
include time between segments. The tool leaves synthetic artifacts for inspection
and does not purge unrelated data or reduce the 3,000-document count.

API coverage cannot detect a failed review-record write before the first record
exists. The journal therefore leaves record-write failure counts unknown until
the reserved source ETags and derived instance IDs are reconciled with complete
Durable histories. Retain those histories and relevant telemetry for the exact
run prefix, reporting failed `updateReview` attempts, distinct affected cases,
other failed activities and unreadable/missing state separately. No load result
is claimed for this preview.
