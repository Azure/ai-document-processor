# Changelog

## Unreleased pipeline fixes

### Upgrade notes

Before upgrading, stop new uploads, let running orchestrations finish and drain
open review cases; see [operations](docs/operations.md#upgrade). Then:

- **Audio transcription.** Provision again (`azd provision`, or the ARM deployment
  for an ARM-first installation) to apply the AI Services outbound allow-list and
  the storage role described under Fixes and changes. The allow-list can take up to
  15 minutes to reach every Speech node; until then some submissions still fail
  with `No permission to access this outbound connection`. Retry a case left in
  `needs_attention` at `speechToText` once the list applies. If you granted that
  role by hand, delete that assignment first, or provisioning fails with
  `RoleAssignmentExists`. Speech also relies on the data storage account keeping
  `bypass: AzureServices`; see
  [troubleshooting](docs/troubleShootingGuide.md#audio-files-fail-with-no-permission-to-access-this-outbound-connection).
- **Storage resource access rules.** As in earlier releases, each provision sets the
  data storage account's network rules from the template, including an empty
  `resourceAccessRules` list. Resource instance rules added outside the template
  (for example one added by Microsoft Defender for Storage) are removed on every
  provision; add them again afterwards if you need them.
- **Hook prerequisites.** The azd hooks now run Python scripts. Install the
  [deployment hook prerequisites](docs/evaluation.md#check-every-deployment) into
  the Python environment the hooks use (`PYTHON`, or `python` on `PATH`), and set
  `AZURE_TENANT_ID` in the azd environment (`azd env set AZURE_TENANT_ID <tenant-id>`).
  The Azure CLI must be signed in to the same tenant and subscription.
- **Private installations.** Network-isolated deployments must set
  `BLOB_TRIGGER_SOURCE` to a polling source: `LogsAndContainerScan` on Dedicated or
  `PrivateTimerScan` on Flex Consumption. The preprovision hook refuses the default
  `EventGrid` source when `AZURE_NETWORK_ISOLATION=true`. An installation
  provisioned with azd runs provisioning from a machine in the virtual network; an
  ARM-first installation provisions from outside it and runs the handoff on the
  jump VM (next item). If the installation has a jump VM, set
  `VM_SOURCE_REPOSITORY` and `VM_SOURCE_COMMIT` to your published fork and a full
  40-character commit before provisioning again. A polling source also starts work
  for blobs already in `bronze`. See [private networking](docs/privateNetworking.md).
- **ARM-first private installations.** An installation provisioned from a
  parameter file with `az deployment group create` is not upgraded with
  `azd provision`: rerun that deployment with `vmSourceCommit` set to the new
  commit, which reruns the VM bootstrap and moves the VM checkout to it, then run
  the handoff on the VM again (postprovision hook and `azd deploy`). See
  [private networking: upgrade](docs/privateNetworking.md#upgrade).
- **Linux Event Grid subscription name.** Deployments made with the earlier
  `postDeploy.sh` have an Event Grid subscription named
  `bronze-blob-created-<function app name>`. Set `BRONZE_EVENT_SUBSCRIPTION_NAME` to
  that name before deploying; otherwise the deploy hook stops rather than add a
  second subscription (the default name is `bronze-blob-trigger`).
- **Cosmos DB analytical storage.** Installations created from the earlier template
  have analytical storage enabled on the Cosmos DB account, and Azure cannot disable
  it on an existing account. The template now leaves it off unless
  `COSMOS_ANALYTICAL_STORAGE` is true. Before upgrading such an installation, run
  `azd env set COSMOS_ANALYTICAL_STORAGE true` so the template matches the account.
- **`OPENAI_API_VERSION`.** The earlier template set the App Configuration key
  `OPENAI_API_VERSION` to `2024-05-01-preview` and did not create an app setting.
  (Its `OPENAI_API_VERSION` azd output, `2025-08-07`, was the model version and was
  not read by the app.) Provisioning now sets `2024-10-21` both in App Configuration
  and as a function app setting; the app setting takes precedence. The value is
  fixed in `infra/main.bicep`, with no parameter or azd environment variable, so
  every `azd provision` or `azd up` resets it. To use another version, set the app
  setting after each provision, for example
  `az functionapp config appsettings set -g <group> -n <app> --settings OPENAI_API_VERSION=<version>`.
  `scripts/configurePipeline.py` keeps whatever app setting value it finds; it does
  not read or change App Configuration.
- **App Configuration values are reset on provision.** Each provision rewrites every
  App Configuration key in the `appSettings` list in `infra/main.bicep`, so a value
  changed by hand in App Configuration is reset (private deployments reapply the
  same list from the postprovision hook). Keys outside that list are not changed.
  For `HUMAN_REVIEW_ENABLED`, `COSMOS_DB_REVIEWS_CONTAINER`, `REVIEW_CONFIG_FILE`,
  `RELEASE_CONTAINER`, `AOAI_MULTI_MODAL`, `AI_VISION_ENABLED`, `LOG_CONTENT` and
  `OUTPUT_KEEP_FOLDERS`, make lasting changes with `azd env set` using the same
  name; on an ARM-first private installation, set the matching parameter in the
  parameter file instead (see the
  [ARM parameter table](docs/privateNetworking.md#arm-parameter-names-for-azd-settings)). Others, including `PROMPT_FILE`, `OPENAI_MODEL`, `OPENAI_API_VERSION`,
  `SAS_TOKEN_EXPIRY_HOURS`, `USE_SAS_TOKEN` and `FINAL_OUTPUT_CONTAINER`, are fixed
  in the template; change them there. Endpoints, resource names and
  `REVIEW_AUTH_MODE` follow the deployment. Prompt and review-rule files already in
  the `prompts` container are kept; provisioning uploads `data/prompts.yaml` and
  `data/review.yaml` only when they are missing.
- **Settings that provisioning does not remove.** Clearing `REVIEW_NOTIFY_SECRET_URI`
  or `REVIEW_AUTH_SECRET_URI` does not remove the `REVIEW_NOTIFY_URL` or
  `REVIEW_AUTH_CLIENT_SECRET` app setting created earlier. Delete them with
  `az functionapp config appsettings delete` when no longer wanted.
- **Durable concurrency.** `host.json` now caps Durable concurrency per instance at
  8 activity functions and 10 orchestrator functions.
- **Reviews container.** The `reviews` Cosmos container is created even when human
  review is off. It has its own autoscale throughput with a 1000 RU/s maximum.
- **`/api/client` in Entra mode.** With human review on in Entra mode,
  `POST /api/client` returns only the instance ID. It no longer includes the Durable
  status and management URLs, because those carry a key that can raise review
  decisions directly. Key mode and review-off deployments are unchanged.
- **Output names with review on.** With `HUMAN_REVIEW_ENABLED=true`, silver output
  always uses folder-preserving names (`silver/a/x.pdf-output.json`), whatever
  `OUTPUT_KEEP_FOLDERS` says. Update anything that reads silver output before
  turning review on.
- **Content logging.** Document and prompt content logging is now opt-in through
  `LOG_CONTENT` (default `false`), and Durable input and output tracing is off by
  default. Turn `LOG_CONTENT` on only for synthetic test data.
- **Evaluation tiers.** The evaluation, including `EVAL_ON_DEPLOY`, now also runs a
  29-document challenge tier with its own thresholds, so a deploy can fail where it
  passed before and the check takes longer. `azd env set EVAL_TIERS core` keeps the
  previous scope.
- **Open cases on earlier code.** The review orchestration has changed. Cases
  started by earlier code must finish, be cancelled, or be terminated before you
  deploy this version, because the changed orchestration cannot reliably replay
  their recorded history. Cases already broken by the earlier concurrent-command
  failure must be terminated either way. See [a stuck or broken case](docs/operations.md#a-stuck-or-broken-case).
- **Dedicated plan size.** `FUNCTION_APP_SKU` now selects the Dedicated App Service
  plan size (`B1`, `B2`, `S1`, `S2`, `S3`, `P1v2`, `P2v2` or `P3v2`; empty keeps `S2`).
  Flex Consumption always uses `FC1` and ignores it; the preprovision hook refuses
  `FC1` with Dedicated hosting.
- **`/api/client` responses.** A name that is not in `bronze` now returns 404 with a
  JSON `error` instead of HTTP 500, and a malformed body returns 400 with a JSON
  `error` instead of plain text. Requests for existing blobs are unchanged.

### Fixes and changes

The golden evaluation has a second tier of 29 synthetic documents, each hard for one
named reason (competing amounts, currency symbols and separators, day-first and
foreign-language dates, absent or superseded purchase orders, competing names,
scans, and a delivery note that is not an invoice). The core 37 keep their bar;
the challenge tier has its own pass mark and field minima set below the shipped
prompt's measured scores, and the report names the tier, fields and documents that
regressed. An expected `null` now scores an invented value as wrong. See
[evaluation](docs/evaluation.md#tiers).

Deployment:

- Fresh installations no longer fail when creating the Cosmos DB account; analytical
  storage is enabled only when `COSMOS_ANALYTICAL_STORAGE` is true.
- `AZURE_VM_ANTIMALWARE` now reaches the template, so setting it to `false` skips
  the VM antimalware extension as documented.
- Deployment checks read the live hosting plan and require Always On for Dedicated
  apps. The hooks report a disabled or unreadable setting rather than change it.
  Flex Consumption does not use the setting.
- Deployment hooks leave unrelated Event Grid subscriptions, such as security
  listeners, in place and detect competing pipeline subscriptions under any name.
- Postdeploy shows evaluation scores in normal `azd` output.
- Role assignments can use a service principal or managed identity principal type;
  user deployments keep the existing default.
- Model deployment capacity is configurable through `OPENAI_DEPLOYMENT_CAPACITY`
  (default 100).
- The storage key-access opt-in, `ALLOW_STORAGE_KEY_ACCESS`, now applies to both
  storage accounts; its default stays `false`.
- The guides note that, with review off and `OUTPUT_KEEP_FOLDERS=false`, inputs with
  the same name in different folders write the same silver output; see
  [output names](docs/pipelineConfiguration.md).

Private networking:

- Private Dedicated deployments use polling blob ingestion (`LogsAndContainerScan`);
  private Flex Consumption deployments use a timer that lists `bronze` once a minute
  (`PrivateTimerScan`). Public deployments keep Event Grid. Polling deployments run
  the same evaluation and refuse competing Event Grid listeners. The private guide
  includes a 200-upload measurement of time to start (up to about 5 minutes) and
  describes a queue-based alternative, which is not implemented.
- The private App Configuration store and AI Foundry account disable public access.
  Private App Configuration is seeded from a machine in the virtual network by the
  postprovision hook, with identity checks, bounded retries for role propagation
  and verified writes. Its runtime access uses App Configuration Data Reader instead
  of an incorrect Key Vault role.
- Private Azure Monitor endpoints are linked to all five private DNS zones.
- New jump VMs use an ARM-first handoff before running the normal hooks and
  deployment, bootstrap from an explicit repository and commit, use their assigned
  managed identity, and receive roles scoped to the app, data account and App
  Configuration store. The bootstrap no longer installs GitHub Desktop, WSL updates
  or editor extensions, retries transient Chocolatey HTTP 503 responses, and checks
  required commands before checkout.
- Alternate app and plan names can create a separate Dedicated app next to an
  existing one, with separate host and task hub IDs, and `PRESERVE_FLEX_INTEGRATION`
  keeps the original Flex subnet delegation.

Human review:

- Decisions return HTTP 202 with a command ID and `confirmation: recorded` or
  `pending`. Pending means accepted for processing, not decided; read the case to
  see the outcome rather than resending. Callers can supply their own `command_id`
  to make retries safe.
- A rejected decision returns HTTP 409 with `This case is no longer awaiting review`
  or, for a second approval by the same identity, `This identity has already
  approved this case`. Both keep the same status code and body shape.
- The load-test tool can resume an interrupted run without resending an uncertain
  approval, and reports pending, HTTP 503 and unknown outcomes separately.
  `--count` sets the number of documents (default 3,000, up to 10,000), and
  `--reconcile-histories` reads each journal case's Durable history and records
  failed activity and record-write attempts without uploading or approving.
- The smoke test's restart check stops and then starts the app, waits until the
  stop is observed, and fails without submitting an approval if it never is;
  `az functionapp restart` could report success while a Flex worker kept running.
- A failed step's `failure.error` is one line of at most 300 characters with the
  exception type and message, including the service's inner error code and message
  when it gives one, without file paths or a stack trace. It was the raw exception.
- Each `notification_failed` history entry names the notification that failed in
  `notification_event` (`opened`, `step_failed`, `reminder` or `closed`).
- A cancel's `comment` is kept on the `cancelled` history entry; it was dropped.
- The review page clears the comment box when another case is opened and once a
  command carrying the comment is accepted. It kept the text, so it could be sent
  with a decision on a different case. Reloading the same case keeps it.
- Every 409 from a review command carries an `error`: `This case has ended
  (<status>); the command was not applied` for an ended case,
  `Retry is available only for a case in needs_attention`, and
  `The case is no longer running; the command was not applied` when the
  orchestration has stopped. A decision that another command beats to the end of
  the case, such as a cancel, now gets the ended-case 409 instead of a pending
  receipt. `confirmation: recorded` means the command was handled; the case's final
  status decides the outcome.
- Review commands sent at the same moment, or while a record write or notification
  is running, no longer break a case. Earlier, a second decision or retry arriving
  then was handed to every later wait for that event, so the orchestration looped
  until it failed with `maximum recursion depth exceeded` and the case stayed open.
  Each command is now handled once, in arrival order; one that cannot apply is
  recorded as `decision_not_applied` or `retry_not_applied`. A command sent to an
  ended case returns 409 with `This case has ended`. Cases broken by the earlier
  behaviour stay broken after upgrading; end them as described in
  [operations](docs/operations.md#a-stuck-or-broken-case).
- Cases that need two approvals no longer stall at the first approval, and a
  command arriving while an approval is written or the output is released no
  longer leaves the case `Running` with its record at `processing` after the
  release. The Functions host awaits an orchestration's actions in order, and a
  repeated wait could hand it an action only a command could complete; the case
  then stopped with no error, often with only an `ExternalEventDropped` log line.
  Every repeated wait now carries a timer that is cancelled when the wait returns,
  reminder timers last only for one wait, so commands no longer postpone reminders
  or expiry, and activities on the review path are retried by the orchestration,
  so commands can arrive between attempts. Cases stalled before upgrading stay
  stalled; [operations](docs/operations.md#a-stuck-or-broken-case) describes how
  to recognise them, terminate them and close their records.
- A plain approval is checked against the content it is based on. Earlier, when
  one approver sent a correction and another a plain approval at the same moment,
  the plain approval could count toward the correction its sender never saw, and
  the corrected output was released with one person having seen it. The review API
  now returns `content_fingerprint` with each case. A client that sends it back as
  `based_on`, as the review page does, has its approval counted only for exactly
  that content; API clients should always send it. For a client that omits it, the
  API stamps the content on offer when it accepts the request, which protects
  against a correction applied after acceptance but not one applied just before.
  An approval for content that no longer matches is recorded as
  `decision_not_applied` with `content_changed`, and the page reloads the case.
- The documentation states that `approvals_required` accepts only `1` or `2`, and
  that a missing or invalid rules file sends every result to review under fallback
  rules that release on one approval, with nothing logged.

- The guides describe returning from Entra mode to key mode, which needs App
  Service Authentication turned off by hand, and that with an empty
  `REVIEW_AUTH_ALLOWED_CLIENT_IDS` service principals were refused on Flex
  Consumption but admitted on Dedicated; listing every caller behaves the same on
  both.

Runtime:

- App Configuration connection strings are no longer logged. Earlier versions
  logged one when falling back from the endpoint to a connection string, mainly in
  local setups; rotate the App Configuration access key if your logs contain it.
- Chat history reuses one Cosmos client per worker. Its writes are best effort: a
  failed write logs a warning without content and no longer discards a model result
  or causes a retry. Review records are still written reliably.
- Telemetry queries separate redacted payload metadata from content, use the HTTP
  status for rate-limit errors and read Durable scheduling and failure fields.
- `multidict` is pinned to 6.7.1, replacing the withdrawn 6.3.0 release.
- The speech step reports the Speech service's status, code and message when a
  submission or transcription fails; it failed with `KeyError: 'self'`.
- Audio transcription works. It failed in every configuration with
  `Speech submission failed: HTTP 403 Forbidden: No permission to access this outbound connection.`
  The AI Services account keeps outbound network access restricted, but its
  `allowedFqdnList` now holds the data storage account's blob endpoint, and its
  system-assigned identity has Storage Blob Data Reader on that account, so batch
  transcription reads the audio with that identity and no SAS. On a private
  installation Speech reaches the storage account through its trusted Azure
  services exception (`bypass: AzureServices`). Verified on all four
  configurations: Flex Consumption and Dedicated, each public and private.
- Script options now have `--help` descriptions, and the PowerShell review wrappers
  honour `PYTHON`.

## 0.1.0-review-preview

This preview adds an optional human review step to the document processor. Review
is off by default. Clean documents can be released by rules; matched documents
wait for approval, correction or rejection. Operators can retry a failed step or
cancel. Two-person approval, Entra roles, notifications and a small review page
are included behind settings.

The release also adds a synthetic invoice evaluation set, field scoring, output
path preservation, content logging controls, dependency upgrades, duplicate-start
coordination, replacement handling, retention and audit sampling. Deployment hooks
can run an evaluation after each deployment. Operator tools cover paged review
listing, reviewed-case export, smoke checks and a 3,000-document load test.

Durable Task Scheduler and prompt tuning are not included. The Durable backend
remains Azure Storage. Drain existing cases before changing orchestration code or
the Durable backend.
