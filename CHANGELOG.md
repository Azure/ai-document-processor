# Changelog

## Unreleased pipeline fixes

### Upgrade notes

- Network-isolated deployments must set `BLOB_TRIGGER_SOURCE` to a polling source
  (`LogsAndContainerScan` on Dedicated, `PrivateTimerScan` on Flex Consumption).
  The preprovision hook now refuses the default `EventGrid` source when
  `AZURE_NETWORK_ISOLATION=true`.
- Linux deployments made with the earlier `postDeploy.sh` have an Event Grid
  subscription named `bronze-blob-created-<function app name>`. Set
  `BRONZE_EVENT_SUBSCRIPTION_NAME` to that name before deploying; otherwise the
  deploy hook stops rather than add a second subscription (the default name is
  `bronze-blob-trigger`).
- `host.json` now caps Durable concurrency per instance at 8 activity functions
  and 10 orchestrator functions.
- The `reviews` Cosmos container is created even when human review is off. It has
  its own autoscale throughput with a 1000 RU/s maximum.
- With human review on in Entra mode, `POST /api/client` returns only the
  instance ID. It no longer includes the Durable status and management URLs,
  because those carry a key that can raise review decisions directly. Key mode
  and review-off deployments are unchanged.
- New Cosmos DB accounts are created without analytical storage, because Azure no
  longer accepts enabling it when an account is created. If your account was
  created earlier with analytical storage, run
  `azd env set COSMOS_ANALYTICAL_STORAGE true` before redeploying so the template
  keeps matching the account (analytical storage cannot be turned off on an
  existing account).
- Provisioning sets `OPENAI_API_VERSION` to `2024-10-21` both in App Configuration
  and as a function app setting; the app setting takes precedence. The value is
  fixed in `infra/main.bicep`, with no parameter or azd environment variable, so
  every `azd provision` or `azd up` resets it. To use another version, set the app
  setting after each provision, for example
  `az functionapp config appsettings set -g <group> -n <app> --settings OPENAI_API_VERSION=<version>`.
  `scripts/configurePipeline.py` keeps whatever app setting value it finds; it does
  not read or change App Configuration.
- Each provision rewrites every App Configuration key in the `appSettings` list in
  `infra/main.bicep`, so a value changed by hand in App Configuration is reset
  (private deployments reapply the same list from the postprovision hook). Keys
  outside that list are not changed. For `HUMAN_REVIEW_ENABLED`,
  `COSMOS_DB_REVIEWS_CONTAINER`, `REVIEW_CONFIG_FILE`, `RELEASE_CONTAINER`,
  `AOAI_MULTI_MODAL`, `AI_VISION_ENABLED`, `LOG_CONTENT` and
  `OUTPUT_KEEP_FOLDERS`, make lasting changes with `azd env set` using the same
  name. Others, including `PROMPT_FILE`, `OPENAI_MODEL`, `OPENAI_API_VERSION`,
  `SAS_TOKEN_EXPIRY_HOURS`, `USE_SAS_TOKEN` and `FINAL_OUTPUT_CONTAINER`, are fixed
  in the template; change them there. Endpoints, resource names and
  `REVIEW_AUTH_MODE` follow the deployment. Prompt and review-rule files already in the
  `prompts` container are kept; provisioning uploads `data/prompts.yaml` and
  `data/review.yaml` only when they are missing.
- The evaluation, including `EVAL_ON_DEPLOY`, now also runs a 29-document challenge
  tier with its own thresholds, so a deploy can fail where it passed before and
  the check takes longer. `azd env set EVAL_TIERS core` keeps the previous scope.
- The azd hooks now run Python scripts. Install the
  [deployment hook prerequisites](docs/evaluation.md) named in the README into
  the Python environment the hooks use before running `azd up`.

The golden evaluation has a second tier of 29 synthetic documents, each hard for one
named reason (competing amounts, currency symbols and separators, day-first and
foreign-language dates, absent or superseded purchase orders, competing names,
scans, and a delivery note that is not an invoice). The core 37 keep their bar;
the challenge tier has its own pass mark and field minima set below the shipped
prompt's measured scores, and the report names the tier, fields and documents that
regressed. An expected `null` now scores an invented value as wrong. See
[evaluation](docs/evaluation.md#tiers).

Fresh installations no longer fail when creating the Cosmos DB account.
The template enables analytical storage only when `cosmosAnalyticalStorage`
(`COSMOS_ANALYTICAL_STORAGE`) is true; the default is false.

Approval callers can supply a stable command ID. The load client records it
before submission, reconciles ambiguous responses with case history and counts
distinct recorded decisions as well as gold outputs. An optional waiting
checkpoint lets operators inspect queue pagination before any approval.


Private Azure Monitor endpoints associate all five existing DNS zones, including
the workspace ingestion, agent and solution-pack endpoints.

The pipeline pins multidict 6.7.1, replacing the yanked 6.3.0 release and
including subsequent memory-leak fixes within the same major version.

Deployment checks read the actual hosting plan and require live Always On for
Dedicated apps before continuing. Disabled or unreadable settings fail explicitly;
hooks do not repair them. Documentation covers organizational automation drift,
while Flex Consumption remains exempt from the Dedicated setting.

Telemetry queries distinguish redacted payload metadata from content, use HTTP
status for rate errors, and inspect actual Durable scheduling/failure fields.

Chat history lazily reuses one Cosmos client per worker, including concurrent first
use. All three model chat-history writes are best effort, with content-free case
warnings. Failed diagnostic writes no longer discard a model result or cause its
retry; approval and case-record writes remain mandatory.

Submitted review commands return 202 with a command ID and explicit recorded or
pending confirmation. Pending means accepted for processing, not a committed
decision. The page and operator tools reconcile with GETs instead of repeating
the command; pending duplicates can share the same receipt before persistence.

Private App Configuration runtime access uses the shared App Configuration Data
Reader role definition, correcting an unrelated Key Vault role ID.

The unattended VM bootstrap no longer depends on GitHub Desktop, WSL updates or
interactive editor extensions. Those optional tools can be installed by the VM user.
Transient Chocolatey HTTP 503 responses receive bounded retries, and required
commands are verified before checkout/authentication.
Bootstrap and private handoff select an existing exact azd environment, avoiding
reinitialization failures during recovery.
Ingestion checks declare their hook shells explicitly for the pinned azd version.
Postdeploy hooks bind to the console so normal successful azd deployments display
evaluation scores, while child commands remain noninteractive and bounded.
Deployment hooks preserve unrelated Event Grid subscriptions, including security
listeners, while detecting competing pipeline destinations even under other names.
New private VMs use an explicit ARM-first handoff before running the normal hooks
and deployment. Their deployment and Blob roles are scoped to the app and data
account. CLI SDK credentials bind to the checked subscription so managed-identity
sessions work without an unsupported token tenant argument.

Private Dedicated deployments can select the existing polling blob trigger source.
Public/Flex deployments retain Event Grid. Unsupported private Flex combinations
fail explicitly; polling hooks still run evaluation and refuse competing listeners.
The private guide records a 200-upload polling measurement (creation latency up to
5 minutes 14 seconds) and the implementation needed for a private queue alternative.
Alternate app/plan names preserve existing resources and use separate host/hub IDs.
An explicit coexistence setting preserves the original Flex subnet delegation;
the alternate Dedicated app uses the existing integration subnet and its own PE.
Private App Configuration uses the same generated settings through a VNet seeding
hook, with scoped identity checks, bounded role retries and verified writes.
The storage key-access opt-in now reaches both accounts; its default stays false.

The isolated App Configuration store and AI Foundry account disable public access.
The AI Foundry account does so independently
of its separately deployed private endpoint. A thin local wrapper retains the same
pinned account module, account/project naming and model defaults. Model deployment
capacity is configurable with its existing default of 100. Test VM Reader role
assignment names now include the principal ID so identity recreation is supported.

App Configuration connection strings are no longer logged by the configuration
fallback. The original leak required that fallback path; standard deployments
that successfully use the endpoint and managed identity did not log the string.
Regression checks use a fake value with the endpoint setting absent.

Document and prompt content logging is now opt-in through `LOG_CONTENT`, which
defaults to `false`. Durable input and output tracing is disabled by default.

Deployments can select the correct role-assignment principal type for a service
principal or managed identity. User deployments retain their existing default.

The load tool can continue its existing 3,000-document journal after interruption.
It verifies original input bytes and ETags, retains complete API receipts, and
does not resend an ambiguous approval. Pending 202, legacy HTTP 503 and unknown
outcomes are separate counts. Record-write failure counts require complete Durable history
reconciliation; review-API coverage alone cannot establish them.

The optional private-network VM bootstraps from an explicit repository and
commit, selects its assigned managed identity, and bounds unattended commands.
It verifies its Azure VM metadata and leaves any restart outside the extension.

## 0.1.0-review-preview

This preview adds an optional human review gate to the document processor. Review
is off by default. Clean documents can be released by rules; matched documents
wait for approval, correction or rejection. Operators can retry a failed step or
cancel. Two-person approval, Entra roles, notifications and a small review page
are included behind settings.

The release also adds a synthetic invoice evaluation set, field scoring, output
path preservation, content logging controls, dependency upgrades, duplicate-start
coordination, replacement handling, retention and audit sampling. Deployment hooks
can run a live evaluation without accepting prompts or hiding failed checks.
Operator tools cover paged review listing, reviewed-case export, four smoke
checks and one journaled 3,000-document load run.

Local tests and template compilation do not establish Azure acceptance. The later
authentication, hardening and verification changes have not been deployed or
verified end to end. A revoked test sign-in prevented further cloud validation.
The load run, second hosting plan and isolated-network exercises remain unrun.
Do not treat this preview tag as a production readiness claim.

Durable Task Scheduler and prompt tuning are excluded from this release. The
default Durable backend remains Azure Storage. Existing cases must be drained
before changing replay-sensitive workflow code or a state backend.
