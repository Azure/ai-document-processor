# Changelog

## Unreleased pipeline fixes

### Known limitations

- Audio transcription does not work in the deployed configuration. An audio file
  fails at the speech step with
  `Speech submission failed: HTTP 403 Forbidden: No permission to access this outbound connection.`
  The AI Services account restricts outbound network access, so the Speech service
  cannot read the audio from storage. This predates these changes; see
  [troubleshooting](docs/troubleShootingGuide.md#audio-files-fail-with-no-permission-to-access-this-outbound-connection).

### Upgrade notes

Before upgrading, stop new uploads, let running orchestrations finish and drain
open review cases; see [operations](docs/operations.md#upgrade). Then:

- **Hook prerequisites.** The azd hooks now run Python scripts. Install the
  [deployment hook prerequisites](docs/evaluation.md#check-every-deployment) into
  the Python environment the hooks use (`PYTHON`, or `python` on `PATH`), and set
  `AZURE_TENANT_ID` in the azd environment (`azd env set AZURE_TENANT_ID <tenant-id>`).
  The Azure CLI must be signed in to the same tenant and subscription.
- **Private installations.** Network-isolated deployments must set
  `BLOB_TRIGGER_SOURCE` to a polling source: `LogsAndContainerScan` on Dedicated or
  `PrivateTimerScan` on Flex Consumption. The preprovision hook refuses the default
  `EventGrid` source when `AZURE_NETWORK_ISOLATION=true`. Run provisioning from a
  machine in the virtual network. If the installation has a jump VM, set
  `VM_SOURCE_REPOSITORY` and `VM_SOURCE_COMMIT` to your published fork and a full
  40-character commit before provisioning again. A polling source also starts work
  for blobs already in `bronze`. See [private networking](docs/privateNetworking.md).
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
  name. Others, including `PROMPT_FILE`, `OPENAI_MODEL`, `OPENAI_API_VERSION`,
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
- Review commands sent at the same moment, or while a record write or notification
  is running, no longer break a case. Earlier, a second decision or retry arriving
  then was handed to every later wait for that event, so the orchestration looped
  until it failed with `maximum recursion depth exceeded` and the case stayed open.
  Each command is now handled once, in arrival order; one that cannot apply is
  recorded as `decision_not_applied` or `retry_not_applied`. A command sent to an
  ended case returns 409 with `This case has ended`. Cases broken by the earlier
  behaviour stay broken after upgrading; end them as described in
  [operations](docs/operations.md#a-stuck-or-broken-case).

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
