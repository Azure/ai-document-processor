# Durable human review

Human review holds extracted results for a person to approve, correct or reject
before they are released to the `gold` container. It is off by default.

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

## Turn on review

Review runs in one of two modes, selected by `REVIEW_AUTH_CLIENT_ID`:

- **Key mode** (the default, when `REVIEW_AUTH_CLIENT_ID` is empty): callers use a
  function key. Use it for trusted operators and automation.
- **Entra mode** (when `REVIEW_AUTH_CLIENT_ID` is set): callers sign in with
  Microsoft Entra ID and need review roles. See
  [Entra identity and roles](#entra-identity-and-roles).

The template derives the `REVIEW_AUTH_MODE` app setting from that value on every
provision. To turn review on in key mode:

```sh
azd env set HUMAN_REVIEW_ENABLED true
azd provision
```

Provisioning creates the `reviews` Cosmos DB container (it exists even when review
is off) and uploads [`data/review.yaml`](../data/review.yaml) to the `prompts`
container when no `review.yaml` is there yet. An existing rules file is kept.

The review tools and examples below read the API address and a credential from
environment variables. Set them from the azd environment. PowerShell:

```powershell
$env:REVIEW_URL = (azd env get-value PROCESSING_FUNCTION_URL) + '/api'
$env:AZURE_STORAGE_ACCOUNT = azd env get-value AZURE_STORAGE_ACCOUNT
$env:FUNCTION_KEY = az functionapp keys list -g (azd env get-value AZURE_RESOURCE_GROUP) -n (azd env get-value PROCESSING_FUNCTION_APP_NAME) --query functionKeys.default -o tsv
```

Bash:

```sh
export REVIEW_URL="$(azd env get-value PROCESSING_FUNCTION_URL)/api"
export AZURE_STORAGE_ACCOUNT="$(azd env get-value AZURE_STORAGE_ACCOUNT)"
export FUNCTION_KEY="$(az functionapp keys list -g "$(azd env get-value AZURE_RESOURCE_GROUP)" -n "$(azd env get-value PROCESSING_FUNCTION_APP_NAME)" --query functionKeys.default -o tsv)"
```

In Entra mode, set `REVIEW_ACCESS_TOKEN` instead of `FUNCTION_KEY`; the tools
refuse to run with both. Keep both values out of command lines and URLs.

### Verify a fresh installation

Use the shipped invoice prompts and review rules with `HUMAN_REVIEW_ENABLED=true`.
The check expects the shipped prompt, `data/prompts.yaml`, as `prompts.yaml` in
the `prompts` container, and the shipped rules, `data/review.yaml`, as
`review.yaml`. Provisioning keeps existing files there, so an upgraded or
customized installation may have different ones. In that case, save the current
files, upload the shipped ones for the check, and restore yours afterwards:

```powershell
foreach ($name in 'prompts.yaml', 'review.yaml') {
    az storage blob download --auth-mode login --account-name $env:AZURE_STORAGE_ACCOUNT --container-name prompts --name $name --file "saved-$name" --only-show-errors --output none
    az storage blob upload --auth-mode login --account-name $env:AZURE_STORAGE_ACCOUNT --container-name prompts --name $name --file "data/$name" --overwrite --only-show-errors --output none
}
# After the check, restore your files:
# az storage blob upload ... --name prompts.yaml --file saved-prompts.yaml --overwrite
# az storage blob upload ... --name review.yaml --file saved-review.yaml --overwrite
```

On the selected installation's data-plane runner, set `AZURE_STORAGE_ACCOUNT`
and `REVIEW_URL` as shown above, and supply either `FUNCTION_KEY` (key mode) or an
Entra access token with the approver role in `REVIEW_ACCESS_TOKEN` (Entra mode; see
[an approver token without a browser](#test-only-an-approver-token-without-a-browser)).
In Entra mode the function key alone gets HTTP 401 from the review API, so the
check fails with only `FUNCTION_KEY` set; set the token instead.
Run the check before other documents are waiting for review: it reads only the
first 100 waiting cases. From the root of the deployed checkout, run this
PowerShell 7.4 example.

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
On Linux without PowerShell, follow the same steps with `az` and `curl`: upload
both files, poll `GET $REVIEW_URL/reviews?status=awaiting_review&limit=100` for the
second file's name, `POST` the approval body to `/reviews/{id}/decision`, then poll
`GET /reviews/{id}` until `status` is `completed` and compare the gold metadata.

## Review settings

With `HUMAN_REVIEW_ENABLED=false` (the default), documents follow the existing
extraction path and produce only silver output. When enabled, each new instance
captures the review settings and the contents of `prompts/review.yaml`. Updating
that file changes new cases; waiting cases retain their original rules.

With review on, silver output always uses folder-preserving names
(`silver/a/x.pdf-output.json` for `bronze/a/x.pdf`), whatever `OUTPUT_KEEP_FOLDERS`
says. Update anything that reads silver output before turning review on.

The model's original result stays in silver. A clean result is released to gold
with its case ID and `released_by=rule` metadata, without creating a review record.
A flagged result waits for a person. An approval can include a corrected JSON
object or list; gold receives that value, while the review record stores the field
differences. Reject, cancel and expiry do not release the document.

In key mode, treat a key holder as an operator: the caller supplies the audit
actor, which is not an independently verified identity. Do not expose a function
key to an untrusted browser client. Entra mode uses the platform identity instead.

### Settings reference

Set these with `azd env set <azd variable> <value>` and run `azd provision`. A value
changed only on the app is replaced by the azd value at the next provision.

On a private installation provisioned ARM first, wherever this guide says to run
`azd env set` and `azd provision`, set the matching parameter from the
[ARM parameter table](privateNetworking.md#arm-parameter-names-for-azd-settings) in
the parameter file instead and rerun the provisioning block that follows that
table (`az deployment group create` with the file); do not run `azd provision`
there.

| App setting | azd variable | Default | Effect |
| --- | --- | --- | --- |
| `HUMAN_REVIEW_ENABLED` | `HUMAN_REVIEW_ENABLED` | `false` | Turn the review step on for new documents |
| `COSMOS_DB_REVIEWS_CONTAINER` | `COSMOS_DB_REVIEWS_CONTAINER` | `reviews` | Cosmos DB container for review records |
| `REVIEW_CONFIG_FILE` | `REVIEW_CONFIG_FILE` | `review.yaml` | Rules file in the `prompts` container |
| `RELEASE_CONTAINER` | `RELEASE_CONTAINER` | `gold` | Container for released output. It must already exist; release never creates it |
| `REVIEW_AUTH_MODE` | derived from `REVIEW_AUTH_CLIENT_ID` | `key` | `key` when the client ID is empty, otherwise `entra` |
| App Service Authentication client | `REVIEW_AUTH_CLIENT_ID` | empty | Review application (client) ID; selects Entra mode |
| App Service Authentication allowed callers | `REVIEW_AUTH_ALLOWED_CLIENT_IDS` | empty | Comma-separated client IDs of applications allowed to call in Entra mode. Recommended: list every calling application and the review application itself. See [allowed callers](#allowed-callers) |
| `REVIEW_AUTH_CLIENT_SECRET` | `REVIEW_AUTH_SECRET_URI` | not set | Key Vault reference to the browser sign-in secret |
| `REVIEW_PAGE_ENABLED` | `REVIEW_PAGE_ENABLED` | `false` | Serve the review page at `/api/review` |
| `REVIEW_NOTIFY_URL` | `REVIEW_NOTIFY_SECRET_URI` | not set | Key Vault reference to the HTTPS notification webhook |
| `HISTORY_RETENTION_DAYS` | `HISTORY_RETENTION_DAYS` | `0` | Days to keep finished Durable history; `0` disables cleanup |
| `REVIEW_RECORD_RETENTION_DAYS` | `REVIEW_RECORD_RETENTION_DAYS` | `0` | Days to keep finished review records; `0` keeps them |
| Flex maximum instances | `FUNCTION_MAXIMUM_INSTANCE_COUNT` | `100` | Flex Consumption scale limit |

`REVIEW_AUTH_CLIENT_SECRET` and `REVIEW_NOTIFY_URL` are added when their azd
variables are set, but clearing the azd variable does not remove them from the
app; see [notifications](#optional-page-and-notifications) and
[turning review off](#turning-review-off).

Existing installations managed without azd can deploy
`infra/modules/db/reviews.bicep` separately, supplying `accountName` and
`databaseName`, and then set the app settings above directly. A later
`azd provision` replaces those values with the azd ones.

### Rules file

The rules file has a top-level `review` mapping:

| Key | Default | Meaning |
| --- | --- | --- |
| `mode` | `rules` | `rules` applies `when_any`; `always` sends every result to review; `never` releases every valid result (except the audit sample) |
| `when_any` | empty | List of rules; a result is flagged when any rule matches |
| `approvals_required` | `1` | `1` or `2` only. Two approvals must come from different actors and concern the same content. Any other value makes the whole file invalid: see [invalid rules](#invalid-rules) |
| `timeout_hours` | `72` | Time a flagged case waits for a decision before it expires |
| `operator_wait_hours` | `168` | Time a failed step waits for retry or cancel before the case expires |
| `remind_every_hours` | `24` | Reminder interval while waiting; capped at 24 |
| `on_new_version` | `supersede` | `supersede` cancels an older open case for the same file; `keep_both` keeps it |
| `sample_percent` | `0` | Share (0-100) of otherwise clean results also sent to review |

Each rule in `when_any` has:

- `field`: a dotted path into the model output, such as `total` or `vendor.name`.
  When the output is a list of objects, the rule matches if any object matches.
- `op`: one of `>`, `>=`, `<`, `<=`, `==`, `!=`, `missing`, `in`, `not_in` and
  `contains`. Numeric comparisons normalize currency punctuation.
- `value`: the comparison value; a list for `in` and `not_in`; not used by `missing`.
- `approver_role` (optional): an extra Entra role, such as `Review.Finance`, that
  every approver of a case flagged by this rule must hold.

Waits accept positive decimals. Invalid model JSON and unreadable values always
require human review. Key mode does not prove two identities.

#### Invalid rules

**A missing or invalid rules file does not stop the pipeline, and its cases
release on one approval.** If the file cannot be read, is not valid YAML, or has
any invalid value (for example `approvals_required: 3`, a wait that is not a
positive number, an unknown `on_new_version`, or a `sample_percent` outside 0-100),
every new result goes to review with the reason `rules_unavailable_or_invalid`
under fixed fallback rules: one approval releases the case, no `approver_role`
applies, `timeout_hours` is 72 and `operator_wait_hours` is 168. The record's
`rules_version` is `unavailable`. Nothing is logged when the file is rejected: that
reason on new cases is the only sign. After every change to the rules file, check
the reasons of the next new case. Cases already open keep the rules they started
with.

### Case statuses and reason codes

| Status | Meaning |
| --- | --- |
| `processing` | Extraction or release in progress, or a retry is running |
| `awaiting_review` | Waiting for approval, correction or rejection until `due` |
| `needs_attention` | A step failed five times; waiting for retry or cancel until `due` |
| `completed` | Released to the release container (`gold_path` holds the blob) |
| `rejected` | A reviewer rejected the result; nothing was released |
| `cancelled` | An operator cancelled the case, or a newer version of the file superseded it |
| `expired` | No decision before `timeout_hours`, or no retry before `operator_wait_hours` |

Each flagged case lists its `reasons`:

| Reason | Meaning |
| --- | --- |
| `rule` | A rule matched. `rule` is its position in `when_any`, counting from 0; `field`, `op` and the observed `value` are included |
| `unreadable_rule_value` | A rule could not be evaluated, for example a non-numeric value with `>` |
| `invalid_json` | The model output is not a JSON object or a list of objects; approval needs `corrected_output` |
| `empty_output` | The model returned an empty list |
| `audit_sample` | Selected by `sample_percent` |
| `always` | `mode: always` |
| `rules_unavailable_or_invalid` | The rules file was missing or invalid when the case started; one approval releases it (see [invalid rules](#invalid-rules)) |
| `invalid_rules`, `invalid_review_mode`, `invalid_audit_sample` | The captured rules had an invalid `when_any`, `mode` or `sample_percent` |

## Using the review API

The API returns JSON. API callers supply the function key in `x-functions-key`, not in
a URL. The optional page is the exception in key mode; see below.

```powershell
$headers = @{ 'x-functions-key' = $env:FUNCTION_KEY }
Invoke-RestMethod -Method Get -Uri "$env:REVIEW_URL/reviews?status=awaiting_review&limit=50" -Headers $headers -TimeoutSec 30
```

```sh
curl -sS -H "x-functions-key: $FUNCTION_KEY" "$REVIEW_URL/reviews?status=awaiting_review&limit=50"
```

`status` is one of the statuses above (default `awaiting_review`) and `limit` is
1-100 (default 50). Follow `next_cursor` to obtain subsequent pages. If a saved
cursor returns HTTP 400, start a new listing without the cursor and match cases by
ID. Pages have no global sort order: the
[Cosmos Python SDK](https://learn.microsoft.com/python/api/overview/azure/cosmos-readme)
supports resumable cross-partition tokens for streamable queries, not `ORDER BY`.
A case can be read at
`GET /reviews/{id}`; its original model output is included as `model_output` (null if
the case failed before writing it). When an approver has corrected the output and
another approval is still required, `proposed_output` and `proposed_by` hold that
correction; a later approval without `corrected_output` releases `proposed_output`,
and the page shows it in place of the model output. `content_fingerprint` is a
short ID of the content on offer: the fingerprint of `proposed_output`. A case
without a correction has the same constant value as every other uncorrected case
(the fingerprint of no correction), which is sound because a case's model output
never changes; compare fingerprints only within one case. `GET /reviews/{id}/document`
downloads only the blob recorded for that case, with no SAS URL or arbitrary path
parameter. The current Python response binding buffers the download and rejects
documents larger than 50MB with HTTP 413; it is not a streaming response.

An approval without `corrected_output` is checked against the content it is
based on. Send the `content_fingerprint` you displayed as `based_on`, as the review
page does: the approval then counts only for exactly that content. API clients
should always send it. A client that omits it is stamped with the content on offer
when the API accepts the request; that protects against a correction applied after
acceptance, but not against one applied just before, which the client may never
have fetched. If the content no longer matches when the approval is handled, it
is recorded as `decision_not_applied` with `content_changed` and does not count:
read the case again and approve what it now shows. An approval with `corrected_output`
proposes that content and needs no `based_on`. `based_on` must be the 16
lowercase hexadecimal characters of a `content_fingerprint`, sent back exactly as
read; any other value, including the same characters in uppercase, returns
HTTP 400. Events
raised directly through the Durable management API carry no `based_on` and are
counted as before.

After setting `CASE_ID` to a returned case ID, read the case, check its content,
and approve with its `content_fingerprint`:

```powershell
$case = Invoke-RestMethod "$env:REVIEW_URL/reviews/$env:CASE_ID" -Headers $headers -TimeoutSec 30
$body = @{ decision = 'approve'; actor = 'demo-reviewer'; comment = 'Checked against the document'; based_on = $case.content_fingerprint } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "$env:REVIEW_URL/reviews/$env:CASE_ID/decision" -Headers $headers -ContentType 'application/json' -Body $body -TimeoutSec 30
```

```sh
fingerprint=$(curl -sS -H "x-functions-key: $FUNCTION_KEY" "$REVIEW_URL/reviews/$CASE_ID" \
  | python -c 'import json, sys; print(json.load(sys.stdin)["content_fingerprint"])')
curl -sS -X POST -H "x-functions-key: $FUNCTION_KEY" -H 'Content-Type: application/json' \
  -d "{\"decision\":\"approve\",\"actor\":\"demo-reviewer\",\"comment\":\"Checked against the document\",\"based_on\":\"$fingerprint\"}" \
  "$REVIEW_URL/reviews/$CASE_ID/decision"
```

Clients that recover from a lost response can persist a lowercase UUIDv4 and
send it as `command_id` in the decision body. Reuse it with the same case,
actor and decision body. A recorded replay returns its original command ID and
sends no new event. Reusing the ID with a different actor or decision returns
HTTP 409 once the first decision is recorded. Concurrent copies can reach the
workflow, which handles the command once and ignores the copies; only one history
entry carries that command ID. A new decision uses a new ID.

Identical copies sent at the same moment can get different answers, all describing
the one decision: 202 with the same `command_id` (`recorded` or `pending`) and, once
that decision has ended the case, 409 `The case is no longer running; the command
was not applied` or 409 `The instance could not accept the command`. Such a 409
does not undo the copy that was accepted: read the case and look for the command ID
in `history`.

Without a `command_id` in the body, the API derives a 64-character ID from the case,
the command and the record's revision, and returns it. Use it to find the command
in `history`. It cannot be sent back as `command_id` (HTTP 400 `Only decisions
accept a command_id, a lowercase UUIDv4`), and resending the same body without an
ID after it was recorded gets the 409 for the case's new status, not a receipt. To
be able to resend a decision safely, send your own UUIDv4.

Use `decision=reject` to reject. Include `corrected_output` for corrections; invalid
model JSON requires a valid corrected object or list before approval. After Durable
accepts the event submission, HTTP 202 includes `accepted: true`, `command_id`, and
`confirmation: recorded` if the command is already in the case history. If the
case ends during the confirmation wait without that command in its history, the
response is 409 `This case has ended (<status>); the command was not applied`. If the
15-second confirmation wait expires or its read fails, it instead returns
`confirmation: pending`. This accepts the command for processing; it does not say
the business decision is committed. A pending command can still lose a concurrent
race, expire or be superseded by cancellation. Poll `GET /reviews/{id}` and match
the `command_id` in `history`, then check the recorded status and outcome. Do not
resend while pending. Failed event submission does not return an accepted receipt.

To confirm a decision, retry or cancel that returned `confirmation: pending`, poll
`GET /reviews/{id}` until one of these is true:

- The `command_id` appears in `history`. The entry's `event` says what happened.
  `decision_not_applied` or `retry_not_applied` means the command reached the case
  but did not change it; `not_applied` gives the reason:
  - `already_approved_by_actor`: a second approval by the same identity.
  - `content_changed`: an approval without `corrected_output` for content that a
    correction had replaced before it was handled. Read the case and approve
    again if the new content is right.
  - `unknown_decision`: a decision other than approve or reject.
  - `not_awaiting_review`: the review had already been decided or ended.
  - `not_needs_attention`: the failed step had already been retried, or the case
    had ended.
- The case reaches a terminal status (`completed`, `rejected`, `cancelled` or
  `expired`) without that `command_id` in `history`. The command was not applied.

`confirmation: recorded` means only that the command is in the case history: it
was handled. It does not mean the case will end the way the command asked. An
approval can be recorded and the case still end `cancelled` when a cancel is
handled after it, and an entry with `applied: false` was recorded without effect.
The `status` in a receipt is the status when the receipt was written. The case's
final status, read with `GET /reviews/{id}`, is authoritative.

Commands that reach an open case are handled one at a time in arrival order, each
once, including several sent at the same moment. A replayed decision whose command
ID is in history returns `confirmation: recorded`, with `applied: false` and the
`not_applied` reason when it was not applied; this holds after the case has ended,
when the receipt carries the ended status. Any new command sent to an ended case
returns 409 with `This case has ended (<status>); the command was not applied`.

A decision that cannot be accepted returns HTTP 409 with the case `status` and
one of these `error` values:

- `This case has ended (<status>); the command was not applied`: the case is
  `completed`, `rejected`, `cancelled` or `expired`.
- `This case is no longer awaiting review`: the case has been decided and is
  processing, or is waiting for an operator. Read the case to see its outcome.
- `This identity has already approved this case`: the same actor already approved
  a case that needs a second approval. Another person must approve.

Before the single orchestration writer persists a decision, identical requests can
both return pending 202 with the same command ID; they do not count as two
approvals. An immediate duplicate is therefore not guaranteed to return 409 when
the first 202 is pending. The optional page keeps the submitted case's controls
disabled while pending; Refresh reads its status without repeating the POST.
Retain the command ID if leaving or reloading the page.

`POST /reviews/{id}/cancel` accepts `actor`, `comment` and `reason`. Both
`comment` and `reason` are optional: a cancel without `reason` stores
`operator_cancelled`. The reason is kept in the case record's `reason` field; the
`cancelled` history entry carries the actor, the command ID and the comment, and
omits an empty comment.
`POST /reviews/{id}/retry` accepts `actor` and `comment` and is available only in
`needs_attention`; otherwise it returns 409 with an `error` saying why. Both use JSON objects and the same
headers as a decision. Neither takes a `command_id` (sending one returns HTTP 400),
so neither has an idempotency key: the API derives the ID from the case, the body
and the record's revision and returns it in the receipt. Identical copies sent
before the record changes get the same ID and are handled once; a copy sent after
the command was handled gets the 409 for the case's new status. To confirm a
cancel or retry, do not resend it: poll `GET /reviews/{id}` until that ID appears
in `history` or the case ends. The orchestration alone writes records; the review API only
delivers Durable events. Durable's own management API can also raise these events;
see [Keys and trust](#keys-and-trust). The gate accepts both object payloads from
REST and JSON-string payloads from the Python Durable client, retaining the actor
and command ID in either form.

Each business activity gets five automatic attempts, with a five-second retry
interval. This Python Durable SDK does not expose a backoff coefficient. With review
on, the orchestration schedules these retries itself, so commands sent between
attempts are handled; with review off, the Durable host retries. After
exhaustion, the case records the failed step and waits for retry, cancel or the
operator deadline. The record's `failure` holds `step`, `attempts` and `error`;
`error` is one line of at most 300 characters with the exception type and message,
for example `Activity function 'runDocIntel' failed: HttpResponseError: (InvalidRequest) Invalid request. Inner error: (InvalidContent) The file is corrupted or format is unsupported. ...`,
with the service's inner error code and message when it gives one, file paths
replaced by `<path>` and no stack trace. `failure` describes the most recent
failure: a successful retry clears `failed_step` and moves the case on, but leaves
`failure` in place, so read `status` and `failed_step` for the current state. The full exception is in the function app's logs for the failed activity. Retry repeats only that step, preserving earlier activity
results. The release activity never creates a missing container. Its stable blob
path and overwrite semantics make a repeated release idempotent.

Cancel is durable and prevents subsequent steps. It cannot undo an activity already
running: the orchestration waits for that activity to settle before ending. If the
release succeeds while a cancel is pending, gold is already written, so the case
completes and history records the cancel as `cancel_too_late`. A cancel sent to an
ended case returns 409. The
review helpers also work in other orchestrations; they import nothing from the
document pipeline. Every wait has a durable timer; the flow cancels unused timers.
Besides reminder and deadline timers, the workflow uses short internal timers: a
five-second pause between attempts of a failed activity and a guard timer each
time it waits again. A case's Durable history therefore holds many more
`TimerCreated` events than reminders; that is expected, not a fault.
While a review case runs it always has one open wait for each command event
(`ReviewDecision`, `ReviewRetry`, `ReviewCancel`), including while an activity or
timer is pending, and queues delivered commands in arrival order. The Durable
Functions Python SDK (1.7.0) gives an event that arrives with no open wait to every
later wait for that name. The Functions host also awaits the orchestration's
actions strictly in order, and an action whose only new children are command waits
cannot complete by itself; when the orchestration had moved on, such an action
left the case stalled. So each repeated wait also carries a timer that is cancelled
as soon as the wait returns, and review-path activities are retried by the
orchestration, not the host. A case that needs two approvals records the first at
once and waits for the second. A helper that waits for these events in a new
orchestration must keep the same rules: yield through `wait_for` and run
activities through `call` in `pipelineUtils/review_flow.py`.

Do not change orchestration logic under waiting instances without a versioning or
drain plan. A host restart is supported because activity results, snapshots and
events are durable; deploying incompatible orchestrator code is a different action.

Evaluation inputs under `_eval/` bypass review and release. See
[evaluation.md](evaluation.md) for the isolated golden evaluation procedure.

## For reviewers

Reviewers use the optional review page (see [below](#optional-page-and-notifications))
or a client built on the API.

1. In Entra mode, open
   `https://<function-host>/.auth/login/aad?post_login_redirect_uri=/api/review` to sign
   in and reach the page; this address was verified with a person signing in
   through a browser. Opening `/api/review` without signing in first returns
   a bare HTTP 401 by design; use the sign-in address instead. In key mode, open **Function-key connection** and enter the
   key and an actor name (see the key-mode note [below](#optional-page-and-notifications)).
2. Choose a **Case status** (normally `awaiting_review`) and select **Refresh**. Use
   **Next page** for more cases.
3. Select a case. The page shows the file name and status, the `reasons` the case
   was flagged for, and the proposed JSON. If another approver already corrected
   the output, the label says so and shows their correction.
4. Select **Open original document** and compare it with the JSON.
5. To correct, edit the JSON in place. Add a comment if useful.
6. Select **Approve** or **Reject**. The page shows how many approvals the case has
   and how many it needs. A message saying the command is pending means it was
   accepted; select **Refresh** to see the outcome and do not resubmit.
7. Operators can select **Retry failed step** for a `needs_attention` case, or
   **Cancel case**. For a cancel the page sends the comment box as both `comment`
   and `reason`; with the box empty it sends the reason `Cancelled by operator`.
   The page shows **History**, not the record's `reason` field.

The **History** section lists every recorded event with its actor and command ID.
The detail panel keeps showing the last opened case, with its outcome, after that
case leaves the filtered list; change **Case status** to list finished cases.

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
tenant/subscription mismatch and never signs anyone in. Its local state file,
`.review-auth/state.json` (ignored by Git), allows interrupted application
creation to be reconciled before another create. Run it after the first
provision, because it needs the app's host name.

The command reads its values from the azd environment. Load them into the
shell first; the hostname comes from the `PROCESSING_FUNCTION_URL` output.

PowerShell:

```powershell
azd env get-values | ForEach-Object {
  if ($_ -match '^([^=]+)="?(.*?)"?$') { Set-Item "env:$($Matches[1])" $Matches[2] }
}
$env:FUNCTION_HOSTNAME = ([uri]$env:PROCESSING_FUNCTION_URL).Host
python scripts/setupReviewAuth.py --tenant $env:AZURE_TENANT_ID --subscription $env:AZURE_SUBSCRIPTION_ID --environment $env:AZURE_ENV_NAME --hostname $env:FUNCTION_HOSTNAME --role Review.Finance
```

Bash:

```sh
set -a; eval "$(azd env get-values)"; set +a
FUNCTION_HOSTNAME="${PROCESSING_FUNCTION_URL#https://}"
python3 scripts/setupReviewAuth.py --tenant "$AZURE_TENANT_ID" --subscription "$AZURE_SUBSCRIPTION_ID" --environment "$AZURE_ENV_NAME" --hostname "$FUNCTION_HOSTNAME" --role Review.Finance
```

The PowerShell and Bash entry points `scripts/setupReviewAuth.ps1` and
`scripts/setupReviewAuth.sh` take the same arguments. `--role` adds a per-rule role
(see `approver_role` in the [rules file](#rules-file)); `Review.Approver` and
`Review.Operator` are always created. The script creates only its new
registration, named `Document Review <random suffix>`, and its service principal,
and stores `REVIEW_AUTH_CLIENT_ID` in the selected environment. It prints the
application ID, the service principal object ID and the role IDs. The default
supports bearer-token API callers.

For browser sign-in, add `--vault $env:KEY_VAULT_NAME` (the deployment's Key Vault,
from the `KEY_VAULT_NAME` output). The script creates a client secret that
**expires after 30 days**, stores it in that vault, and publishes
`REVIEW_AUTH_SECRET_URI`. The template grants the deploying identity Key Vault
Administrator and the app's managed identity Key Vault Secrets User on that vault.
On a private installation the vault has no public access, so run the command from
a VNet-connected runner whose identity can also register applications. Renew the
secret before it expires; see [renew the browser sign-in secret](#renew-the-browser-sign-in-secret).
An interrupted secret operation stops for reconciliation rather than creating
unbounded new credentials.

To add browser sign-in to an installation set up without `--vault`, do not rerun
the script with `--vault`: the vault is part of the saved state's scope, so it
stops with `State belongs to another scope or role set`. Follow
[renew the browser sign-in secret](#renew-the-browser-sign-in-secret) instead; the
same steps create the first secret. Browser sessions also need the review
application's own client ID in `REVIEW_AUTH_ALLOWED_CLIENT_IDS` once that list is
set; without it a signed-in person gets HTTP 403 with an empty page (see
[allowed callers](#allowed-callers)).

Then run `azd provision`. Provisioning switches `REVIEW_AUTH_MODE` to `entra` and
configures App Service Authentication. Restart the app after changing settings by
stopping and then starting it (`az functionapp stop -g <group> -n <app>`, then
`az functionapp start -g <group> -n <app>`); `az functionapp restart` can report
success while a Flex Consumption worker keeps running. Then check the input
snapshot of a new case: an ARM readback can precede worker refresh. Installations managed
without azd can apply `infra/modules/security/review-auth.bicep`, then set
`REVIEW_AUTH_MODE=entra`; for browser sign-in, also set `REVIEW_AUTH_CLIENT_SECRET`
to the Key Vault reference and pass that setting name to the module. On Windows,
set a Key Vault reference with `--settings @file.json`; see
[troubleshooting](troubleShootingGuide.md).

#### Allowed callers

App Service Authentication checks the calling application before the review API
sees the request, and refuses it with HTTP 403 and an empty body.
`REVIEW_AUTH_ALLOWED_CLIENT_IDS` is a comma-separated list of application (client)
IDs that becomes the platform's allowed-applications list:

- **Browser users** signing in to the review page are admitted with the list
  empty.
- **Service principals and managed identities** calling the API with their own
  bearer token: what an empty list does has differed by hosting plan. On Flex
  Consumption they were refused with 403 and an empty body until they were
  listed. On Dedicated they were admitted with the list empty, and the review
  API then applied its roles (a caller without a review role got the API's own
  403 with a JSON `error`).
- **Once the list is set**, only tokens obtained by a listed application are
  accepted, on both plans; an application left out gets 403 with an empty body.

The configuration that behaves the same on every plan, and the recommended one,
is to set the list: include the review application's own client ID
(`REVIEW_AUTH_CLIENT_ID`), through which browser users sign in, and every service
principal or managed identity that calls the API. Use client IDs, not object IDs.

The list is part of the App Service Authentication configuration, not an app
setting: after `azd env set REVIEW_AUTH_ALLOWED_CLIENT_IDS ...`, run `azd provision`
for it to take effect (ARM first: set `reviewAuthAllowedClientIds` in the parameter
file and rerun the deployment; see
[review sign-in on a private installation](privateNetworking.md#review-sign-in-on-a-private-installation)). A change took about a minute after provisioning finished. For a direct deployment of the authentication module, pass
the same IDs as the `allowedClientIds` array. The template also accepts only tokens
from the app's tenant (`WEBSITE_AUTH_AAD_ALLOWED_TENANTS`) that carry an `oid` claim
(`WEBSITE_AUTH_AAD_REQUIRE_CLIENT_SERVICE_PRINCIPAL=true`). The review roles below
still apply to every admitted caller.
[Microsoft's App Service authorization policy reference](https://learn.microsoft.com/azure/app-service/configure-authentication-provider-aad#use-a-built-in-authorization-policy)

After enabling sign-in on an Event Grid deployment, upload a **new** flagged
invoice to `bronze` and check that the review API returns an `awaiting_review`
case for that file name without starting the orchestration yourself. If the
upload succeeds but no case appears:

1. Check the bronze system topic's event subscription in the portal.
2. Check the resource group's activity log for a failed operation at that time.
   A **Storage Notification** 403 means the source storage account refused the
   event registration; this happens before the review API checks any role.
3. If the storage account is behind a network security perimeter, ask its owner
   to look for denied `GetBlobServiceProperties` requests at that time.

Once registration succeeds, repeat the upload with a new file name. A case
started by hand through `/api/client` tests a different path.

Before the first browser sign-in, assign the reviewer's role in the directory
that hosts the review app. In the Microsoft Entra admin center, open
**Enterprise applications** and select the review application by its application
(client) ID. Under **Users and groups**, choose **Add user/group**, select the
reviewer and the **Review.Approver** role, then select **Assign**. Assign
**Review.Operator** to anyone responsible for retry or cancel. If the reviewer
was already signed in, start a new sign-in session so the token contains the
new assignment.

To assign the role from the command line, use Microsoft Graph with the review
application's service principal object ID and the role ID (both printed by
`setupReviewAuth.py` and kept in `.review-auth/state.json`) and the person's
object ID. PowerShell:

```powershell
$reviewSp = '<review service principal object ID>'
@{ principalId = '<user object ID>'; resourceId = $reviewSp; appRoleId = '<Review.Approver role ID>' } |
    ConvertTo-Json | Set-Content -LiteralPath role.json
az rest --method post --url "https://graph.microsoft.com/v1.0/servicePrincipals/$reviewSp/appRoleAssignedTo" --body '@role.json' --headers 'Content-Type=application/json'
Remove-Item role.json
```

The person needs a new sign-in session to pick up the role. Verify that the approver can open the enabled review page and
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
A second approval from the same identity returns 409 with
`This identity has already approved this case`. If a second person changes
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
rotate them if exposed (see [operations](operations.md#rotate-keys)). In Entra
mode with review enabled, `POST /api/client` returns only the instance ID, without
management URLs.

To verify two-person approval, assign two test users `Review.Approver` and
any role required by the matched rule. Set `approvals_required: 2` before
uploading a fresh flagged invoice. Have each user sign in to the enabled page
in a separate browser profile. After the first approval, read the case and
verify `awaiting_review`, one entry in `approvals`, and no gold output. A
second approval request from the first identity should return 409. Both approvals
always concern the same content: a correction clears earlier approvals, and a
plain approval sent for content that a correction replaced is recorded with
`content_changed` and does not count; the page then reloads the case and says so.
After the other user approves the same content, verify two distinct user object IDs in
`approvals`, a completed case, and a gold blob with that case ID. Keep the case
ID, command IDs and gold metadata for your records, and keep tokens, cookies and
credential-bearing headers out of them.

For a bearer token acquired for `api://<application-client-id>`:

```powershell
$headers = @{ Authorization = "Bearer $env:REVIEW_ACCESS_TOKEN" }
Invoke-RestMethod -Method Get -Uri "$env:REVIEW_URL/reviews?status=awaiting_review&limit=50" -Headers $headers -TimeoutSec 30
```

```sh
curl -sS -H "Authorization: Bearer $REVIEW_ACCESS_TOKEN" "$REVIEW_URL/reviews?status=awaiting_review&limit=50"
```

### Test only: an approver token without a browser

For automated checks of an Entra-mode installation, use a dedicated test
application that holds a review role as an application permission. Do this in a
test tenant or with a clearly named test application, and delete it afterwards.
You need permission to create applications and to grant app role assignments for
the review application (for example Cloud Application Administrator).

1. Collect the review application's client ID (`REVIEW_AUTH_CLIENT_ID`), its service
   principal object ID and the `Review.Approver` role ID. `setupReviewAuth.py` prints
   all three; they are also in `.review-auth/state.json`.
2. Create the test application, its service principal and a client secret. Keep
   the secret in a variable; do not print it.

   ```powershell
   $testAppId = az ad app create --display-name 'Review API test client' --query appId -o tsv
   $testSpId = az ad sp create --id $testAppId --query id -o tsv
   # A throwaway secret: let it expire after a day.
   $end = (Get-Date).ToUniversalTime().AddDays(1).ToString('yyyy-MM-ddTHH:mm:ssZ')
   $testSecret = az ad app credential reset --id $testAppId --display-name 'review test' --end-date $end --query password -o tsv
   ```

3. Assign the role to the test service principal. Write the body to a file so
   Windows quoting cannot alter it:

   ```powershell
   @{ principalId = $testSpId; resourceId = '<review service principal object ID>'; appRoleId = '<Review.Approver role ID>' } |
       ConvertTo-Json | Set-Content -LiteralPath role.json
   az rest --method post --url "https://graph.microsoft.com/v1.0/servicePrincipals/$testSpId/appRoleAssignments" --body '@role.json' --headers 'Content-Type=application/json'
   Remove-Item role.json
   ```

   Add any `approver_role` your rules require the same way. Repeat steps 2 and 3
   for each test application you need; a two-approval check needs two. Keep each
   application's ID and secret in its own variables, because step 2 overwrites
   `$testAppId` and `$testSecret`.

   Then allow the test applications through App Service Authentication. On Flex
   Consumption, and on any plan once the list is set, an unlisted application gets
   HTTP 403 with an empty body (see [allowed callers](#allowed-callers)). `azd env set` replaces the whole list, so
   set it once with every caller: the review application's own client ID, each
   test application and any callers you already allow:

   ```powershell
   $testAppIds = @($testAppId)   # add the second test application's ID here
   $otherCallers = @()           # client IDs already in REVIEW_AUTH_ALLOWED_CLIENT_IDS
   $allowed = @(azd env get-value REVIEW_AUTH_CLIENT_ID) + $testAppIds + $otherCallers
   azd env set REVIEW_AUTH_ALLOWED_CLIENT_IDS ($allowed -join ',')
   azd provision
   ```

   Allow about a minute after provisioning before the new list applies.
4. Request a token with the client credentials flow and keep it in the environment:

   ```powershell
   $form = @{ client_id = $testAppId; client_secret = $testSecret; grant_type = 'client_credentials'
              scope = "api://$(azd env get-value REVIEW_AUTH_CLIENT_ID)/.default" }
   $tokenUri = "https://login.microsoftonline.com/$(azd env get-value AZURE_TENANT_ID)/oauth2/v2.0/token"
   # A new secret often needs 10 to 20 seconds before the token request succeeds.
   foreach ($attempt in 1..6) {
       try { $env:REVIEW_ACCESS_TOKEN = (Invoke-RestMethod -Method Post -Uri $tokenUri -Body $form).access_token; break }
       catch { if ($attempt -eq 6) { throw }; Start-Sleep -Seconds 10 }
   }
   Remove-Item Env:FUNCTION_KEY -ErrorAction SilentlyContinue
   ```

   A newly created client secret is often refused for the first 10 to 20 seconds;
   the loop retries for up to a minute.

The token is valid for about an hour. The review API records the test service
principal's object ID as the actor, so a two-approval check needs two test
applications. When finished, delete the test application with
`az ad app delete --id $testAppId`.

### Renew the browser sign-in secret

The secret created by `setupReviewAuth.py --vault` expires after 30 days; after
that, browser sign-in fails. Running the script again does not renew it. The
secret URI the script stores includes a specific secret version, so renew with a
versionless URI that follows future versions. PowerShell:

```powershell
$appId = azd env get-value REVIEW_AUTH_CLIENT_ID
$vault = azd env get-value KEY_VAULT_NAME
$end = (Get-Date).ToUniversalTime().AddDays(90).ToString('yyyy-MM-ddTHH:mm:ssZ')
$file = New-TemporaryFile
try {
    az ad app credential reset --id $appId --append --display-name 'Review browser sign-in' --end-date $end --query password -o tsv |
        Set-Content -NoNewline -LiteralPath $file
    az keyvault secret set --vault-name $vault --name "review-auth-$appId" --file $file --encoding utf-8 --expires $end --output none
} finally { Remove-Item -LiteralPath $file }
azd env set REVIEW_AUTH_SECRET_URI "https://$vault.vault.azure.net/secrets/review-auth-$appId"
azd provision
# Stop, then start: a restart can leave a Flex Consumption worker running.
az functionapp stop -g (azd env get-value AZURE_RESOURCE_GROUP) -n (azd env get-value PROCESSING_FUNCTION_APP_NAME)
az functionapp start -g (azd env get-value AZURE_RESOURCE_GROUP) -n (azd env get-value PROCESSING_FUNCTION_APP_NAME)
```

After sign-in works, remove the old credential: list them with
`az ad app credential list --id $appId --query "[].{keyId:keyId,name:displayName,end:endDateTime}"`
and delete the expired or replaced one with
`az ad app credential delete --id $appId --key-id <keyId>`. With the versionless
URI, later renewals need only the credential reset, the `az keyvault secret set`
and a restart; App Service otherwise picks up a new version of a versionless
reference within 24 hours. On a private installation, run the Key Vault command
from a VNet-connected runner.

### Return to key mode

Clearing `REVIEW_AUTH_CLIENT_ID` and provisioning again sets `REVIEW_AUTH_MODE` to
`key`, but it does not undo what Entra mode created: App Service Authentication
stays enabled with the old application registration and allowed-caller list, and
the `REVIEW_AUTH_CLIENT_SECRET` app setting stays (the template keeps existing app
settings). Turn them off yourself. Drain or finish open cases first: from step 1
the review API is in key mode, so bearer-token callers and the page's Entra
sign-in stop working, and only function-key callers are served. Function-key
callers already get 200 after step 1, because App Service Authentication passes
unauthenticated requests through to the app.

1. Clear the values and provision. With azd (`azd up` works in place of
   `azd provision`; clearing `REVIEW_AUTH_SECRET_URI` is harmless if it was never
   set):

   ```powershell
   azd env set REVIEW_AUTH_CLIENT_ID '' --no-prompt
   azd env set REVIEW_AUTH_SECRET_URI '' --no-prompt
   azd env set REVIEW_AUTH_ALLOWED_CLIENT_IDS '' --no-prompt
   azd provision
   ```

   In the ARM-first flow, remove `reviewAuthClientId`, `reviewAuthAllowedClientIds`
   and `reviewAuthSecretUri` from the parameter file (or set them to `""`) and run
   the same `az deployment group create` command.
2. Turn off App Service Authentication by setting `platform.enabled` to `false`
   in the app's `authsettingsV2` configuration, and remove the secret setting:

   ```powershell
   $group = azd env get-value AZURE_RESOURCE_GROUP
   $app = azd env get-value PROCESSING_FUNCTION_APP_NAME
   $url = 'https://management.azure.com' + (az functionapp show -g $group -n $app --query id -o tsv) + '/config/authsettingsV2?api-version=2024-04-01'
   $auth = az rest --method get --url $url | ConvertFrom-Json
   $auth.properties.platform.enabled = $false
   $file = New-TemporaryFile
   try {
       $auth | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $file
       az rest --method put --url $url --body "@$file" --headers 'Content-Type=application/json' --output none
   } finally { Remove-Item -LiteralPath $file }
   az rest --method get --url $url --query properties.platform.enabled   # false
   az functionapp config appsettings delete -g $group -n $app --setting-names REVIEW_AUTH_CLIENT_SECRET --output none
   ```

   The configuration keeps the old registration's details but no longer applies
   them; a later switch back to Entra mode replaces it.
3. Stop, then start the app (see [Entra identity and roles](#entra-identity-and-roles)),
   then check that `GET /api/reviews?limit=1` with the function key in
   `x-functions-key` returns 200; allow about two minutes after the start before
   it does. The review API reads the mode when each request arrives, so this check
   covers cases already in flight.

The application registration, its secret in Key Vault and any role assignments
remain. Deleting them is optional and needs directory permissions to delete the
application (`az ad app delete --id <client-id>`).

## Optional page and notifications

Set `REVIEW_PAGE_ENABLED=true` to serve `/api/review`; the default is 404. With
azd, run `azd env set REVIEW_PAGE_ENABLED true` and `azd provision`. Without azd,
set the app setting
(`az functionapp config appsettings set -g <group> -n <app> --settings REVIEW_PAGE_ENABLED=true`);
a later `azd provision` resets it to the azd value. Either way the change takes
effect once the app restarts and the new setting is loaded, which took about three
minutes in testing; until then the route still returns 404. The page uses the same permissions as the API. In browser mode, first visit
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
An unresolved reference or a delivery error is retried and recorded as a
`notification_failed` history entry whose `notification_event` names the
notification (`opened`, `step_failed`, `reminder` or `closed`); review can still
finish. A failed `closed` notification adds that entry after the terminal status
entry, so the last history entry is not always the outcome. Receivers should deduplicate the
stable `notification_id` or `Idempotency-Key` header.

To stop notifications, clear `REVIEW_NOTIFY_SECRET_URI`, then remove the app
setting, which provisioning does not remove:

```sh
azd env set REVIEW_NOTIFY_SECRET_URI ""
az functionapp config appsettings delete -g <group> -n <app> --setting-names REVIEW_NOTIFY_URL
```

Cases already open keep the notification choice they started with.

Events are `opened`, `step_failed`, `reminder` and `closed` (sent for completed,
rejected, cancelled and expired cases). Messages contain the
case ID, filename, status, due date, and for each reason its code, rule position,
field, operator and `approver_role`, plus `links.case` (API) and `links.page`.
They exclude observed field values, original/model output, corrections and
comments. Filenames can themselves be sensitive, so choose the receiver accordingly.
`remind_every_hours` accepts decimals and is capped to a 24-hour timer tick;
the final timeout wins over another reminder. Evaluation never calls this activity.

For private networking, reviewers must reach the app through the customer's
approved network path. A public Power Automate flow cannot directly call a private
app; use a network-integrated Logic App or an appropriate API Management deployment.

Notifications go the other way, out from the app, so the receiver does not have to
be private. A public HTTPS receiver works when the virtual network's egress allows
the app to reach it; whether it does depends on your network's outbound rules (for
example a firewall, a NAT gateway or default outbound access). Allow the receiver's
address through those controls. The address is a secret reference, and on a
private installation the template's Key Vault (`KEY_VAULT_NAME`) has no public
access: write the secret from a runner in the virtual network, as an identity
with secret write access (the template gives the deploying identity Key Vault
Administrator on that vault):

```powershell
az keyvault secret set --vault-name $env:KEY_VAULT_NAME --name review-notify-url --file PATH_TO_FILE_WITH_URL --output none
az keyvault secret show --vault-name $env:KEY_VAULT_NAME --name review-notify-url --query id -o tsv
```

Use the printed ID without its version (`https://<vault>.vault.azure.net/secrets/review-notify-url`)
as `REVIEW_NOTIFY_SECRET_URI`, or as the `reviewNotifySecretUri` parameter in the
ARM-first flow. A secret in another vault also works if the app can reach that
vault over its network and the app's managed identity has Key Vault Secrets User
on it.

## Teams recipe

This recipe has not been tested with a real Teams card. A webhook receiver is
enough to check delivery of the notification JSON. Testing Teams also requires a
Power Automate flow, an authorized Teams connection, a test channel and a reviewer.

1. In the test tenant, create a flow with an HTTP request trigger. The activity
   sends `POST` with JSON and an `Idempotency-Key` header. Use an HTTPS receiver
   that accepts the authentication provided by the configured callback URL.
   The activity does not acquire an OAuth token for Power Automate. Keep the
   callback URL in Key Vault and out of flow screenshots and logs.
2. Deduplicate on `notification_id`. On `opened`, use **Post card in a chat or
   channel** for the test channel. Include the filename, due time, the matched
   fields and an **Open review** URL button pointing to `links.page`. That link opens
   the page directly, and a reviewer who is not signed in gets HTTP 401; also give
   them the sign-in address
   `https://<function-host>/.auth/login/aad?post_login_redirect_uri=/api/review`. Keep the Teams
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
4. To check end to end, upload a uniquely named flagged invoice. Confirm
   `opened` appears in the flow history and the card appears in Teams. Leave
   it open for a reminder, then decide from the card or its review link.
   Check that the API recorded the actual user's object ID, the same case
   completed, gold contains its case ID, and the closed card reflects the
   recorded outcome.

## Duplicate delivery and replacement files

With review enabled, the trigger hashes container, path and current source ETag
into the instance ID. A short blob lease serializes starts for that path. The
index lives under `silver/_review-control/` and contains only the latest case ID
and ETag; it is trigger bookkeeping, not the case's business status. A lost start
acknowledgement is reconciled against the same Durable ID before another start.
Review-off and `_eval/` inputs retain the original start behavior.

A replacement file sends `ReviewCancel` with reason `superseded` to an older open
case before starting its replacement. The older case's history records that
cancel with actor `system`. `on_new_version: keep_both` disables that
cancellation. Subsequent versions use a case-ID suffix in their silver and gold
filenames so they cannot overwrite an earlier case's recorded result. Read the
paths from the case/release response rather than constructing versioned paths.
The initial version keeps the existing full-filename convention.

Document Intelligence and multimodal reads require the captured ETag. A changed
source therefore fails toward operator attention instead of silently reading
another version. The document route returns 409 when the source was replaced.
This is not a source archive: enable an appropriate source retention/versioning
policy if reviewers must retrieve overwritten originals. Speech-to-text reads the
source by URL and does not check the captured ETag.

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
fractional days; Bicep takes whole days. Records contain observed values and
corrections and need the same privacy controls as documents.

Set `sample_percent` between 0 and 100 to review a share of otherwise clean results.
The case-ID hash makes the sample deterministic across activity retries. 100 sends
every clean case to review; 0 leaves rule release unchanged. This sample helps find
errors outside the rules, but does not make correction rate an overall error rate.

The default host cap is 8 activities and 10 orchestrators per worker. Flex scale is
separately controlled by `FUNCTION_MAXIMUM_INSTANCE_COUNT` (default 100). These are
not global activity limits and have not been tuned for throughput. Set both against
model and extraction quotas before load testing.

Before changing the order of orchestration calls or `review_flow.py`, pause
ingestion, let processing settle, and drain every open review:

```powershell
python scripts/checkOpenReviews.py --url $env:REVIEW_URL --tenant $env:AZURE_TENANT_ID --subscription $env:AZURE_SUBSCRIPTION_ID --timeout-seconds 300
```

```sh
python3 scripts/checkOpenReviews.py --url "$REVIEW_URL" --tenant "$AZURE_TENANT_ID" --subscription "$AZURE_SUBSCRIPTION_ID" --timeout-seconds 300
```

Use exactly one of `FUNCTION_KEY` or `REVIEW_ACCESS_TOKEN` in the environment.
The `.ps1` and `.sh` entry points have the same arguments. This command follows
every API continuation page and counts Cosmos-backed open records; it does not
enumerate processing instances that have not yet written a review record. Check
Durable status as well before an unsafe deployment (see
[operations](operations.md#find-stuck-or-failed-documents)). Activity-only changes and
rules for new cases do not reorder an existing orchestration's saved history.

See [reviewMonitoring.md](reviewMonitoring.md) for event and correction queries.

## Turning review off

Set `HUMAN_REVIEW_ENABLED` to `false` and run `azd provision`. New documents then
follow the review-off path and write only silver output. Cases that started with
review on keep the settings they captured: they continue to wait, send reminders
and notifications, and expire on their original schedule. The review API and page
keep serving them.

Before or after turning review off, drain the open cases: list them with
`checkOpenReviews.py` (above) or the API, then approve, reject or cancel each one.
Do not deploy changed orchestration code until they are drained.

To leave Entra mode without turning review off, see
[return to key mode](#return-to-key-mode).

## Live verification tools

These commands need a disposable test deployment, synthetic inputs, a valid
Azure CLI sign-in for the explicit tenant and subscription, and the environment
variables `REVIEW_URL`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`,
`AZURE_STORAGE_ACCOUNT` and one of `FUNCTION_KEY` or `REVIEW_ACCESS_TOKEN` (see
[turn on review](#turn-on-review)). Each flag also accepts the value directly;
`--help` lists them.

`scripts/reviewSmokeTest.py` operates on an existing case, so its report can show
the exact instance before and after a command. Use a different synthetic case for
each check. Restart, correction and cancel start in `awaiting_review`. Use one
approval per case. The retry check starts in `needs_attention` after five failed
`releaseReview` attempts against a missing container: set `RELEASE_CONTAINER` to a
container name that does not exist before ingesting the case, pass that name as
`--repair-container` (the check creates it before retrying), and restore the
release setting afterward. Never use an existing container as the fault. Replace
the uppercase values with your test IDs:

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
The restart check stops the function app with `az functionapp stop`, waits up to
five minutes until the case read returns 403 (a stopped app's response), starts it
with `az functionapp start`, and waits until the case reads normally again before
submitting an approval with a unique comment. It uses stop and start because
`az functionapp restart` can report success while a Flex Consumption worker keeps
running. If the stop is never observed, the check starts the app and fails without
submitting the approval. If reading the POST
response times out, the report retains the timeout and the tool reads the case
until the original deadline. It can finish when the completed case has one
approval, the history comment and command ID match that approval, and the gold
blob belongs to the case. The HTTP status remains unknown. If confirmation is
incomplete, use the report's case ID and approval comment for read-only inspection.
The retry check additionally reads Durable activity history. Each command
is written to the report before submission. An existing report refuses a second
run; reconcile the saved case and command receipts after an interruption. Cancel
cannot undo an activity already in flight. These checks are not a substitute for
a real reviewer using the browser page or for a multi-day waiting test.

For load testing, set review mode to `always`, one approval, an expiry of at least
two hours, and release to `gold`. Confirm the live worker has these settings before
starting. The test does not change them for you. It uploads `--count` synthetic
invoices (1 through 10,000; default 3,000), verifies distinct case coverage across
API pages, approves with a bounded worker pool and checks one gold metadata case ID
per document. It records time to all waiting, list response time, time to approve
all and cases that needed attention. Start with a small run to check the setup:

```sh
python scripts/reviewLoadTest.py --app APP --resource-group GROUP --count 20 --workers 4 --timeout-seconds 1800 --journal eval-reports/load-20.json
python scripts/reviewLoadTest.py --app APP --resource-group GROUP --workers 8 --timeout-seconds 3600 --journal eval-reports/load.json
```

The journal records the run before its first upload and each approval before its
POST. The tool reports completion only after every recorded case reaches gold.
It checks pending acknowledgements by reading case state.
To inspect a full open queue before approvals begin, add `--until-waiting`
to the first invocation. The journal records `awaiting_approvals` and contains
the original case IDs. This checkpoint submits zero decisions. Continue with
`--resume` and omit `--until-waiting` to finish the same set of documents.
An existing journal prevents starting a second run. After interruption, retain
the journal, input directory and receipt directory together. Continue that same
run with the same target arguments and `--resume`; each segment is bounded to at
most 3,600 seconds. A resumed run uses the count recorded in the journal; a
different `--count` is refused.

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
Pending-confirmation 202 responses, HTTP 503 responses and unknown HTTP
outcomes are counted separately. A 202 alone is not completion; final case status
and gold metadata still have to reconcile. The report includes `decisions_recorded`
after confirming one distinct, matching approval in the history and votes of each
completed case. Timings include time between segments. The tool leaves synthetic
files for inspection and does not purge unrelated data.

API coverage cannot detect a failed review-record write before the first record
exists. The journal therefore leaves record-write failure counts unknown until
the source ETags and derived instance IDs are reconciled with complete Durable
histories. After the run finishes, reconcile them with the same target arguments:

```sh
python scripts/reviewLoadTest.py --app APP --resource-group GROUP --journal eval-reports/load.json --reconcile-histories
```

This reads each journal case's Durable history with the task-hub key, saves it in
a folder next to the journal (`load-histories/` for `load.json`), and writes
`history_reconciliation` to the journal: failed `updateReview` attempts, distinct
affected cases, other failed activity attempts, failed instances and any history
that was missing, unreadable or still running. It uploads and approves nothing.
`record_write_failed_attempts` and `record_write_affected_cases` stay `null` and
the command exits 1 while any history is unresolved; run it again once those
instances finish. Keep the saved histories and the run's telemetry with the journal.
