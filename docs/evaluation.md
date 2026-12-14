# Evaluate extracted fields

The sample contains 37 fictional invoices and their known answers: the original
25 plus twelve harder cases. A high sample
score checks the mechanism; it does not estimate accuracy on customer documents.
Keep customer examples and exported documents in private storage or a private fork.

Install Python 3.11 or later and Node.js. The review-page test runs JavaScript
with the `node` executable. On Linux, install PowerShell 7 (`pwsh`) to run
the VM installer tests too. Pytest skips those tests if PowerShell is unavailable.
From the repository root, install the Python development dependencies and run
the checks:

```sh
node --version
python -m pip install -r pipeline/requirements-dev.txt
python -m pytest -q
python -m ruff check pipeline scripts
```

Each PDF in `data/golden/` has a matching `.expected.json` file. Every sample
contains its own marker, which can be used to check content logging. The original
job-role prompt remains in `data/examples/job-roles/prompts.yaml`.

The harder cases cover raster scans, rotated pages, EUR and CAD, an absent
purchase order, subtotal versus final total, a wrapped vendor name, two pages,
a credit, a paid invoice and multiple date labels. `data/golden/hard-cases.json`
lists each case. The original 25 files and expected answers are unchanged.
`scripts/makeHardInvoices.py` reproduces the additions into an empty folder and
refuses to overwrite existing pairs. Freeze the set before recording a baseline;
use identical document and answer hashes, scoring rules and model for comparisons.
Reports include the frozen file hashes and hard-case inventory. These variations
exercise the pipeline but still do not establish accuracy on real documents.

`eval.yaml` defines match types, tolerances and the pass threshold. Supported
matches are exact, text, number, date, contains, set and ignore. Missing expected
fields are wrong; extra output fields are reported without changing the denominator.
List rows can be matched by a stable key. Field minima must pass along with the
overall threshold. A complete run with malformed JSON scores its expected fields
as wrong. An incomplete run exits 2 and publishes no accuracy score.

For a live evaluation, sign in to the intended tenant with Azure CLI and set
`AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `AZURE_STORAGE_ACCOUNT`,
`AZURE_RESOURCE_GROUP` and `PROCESSING_FUNCTION_APP_NAME`. The CLI user needs
Storage Blob Data Contributor on the test account and access to read app settings.
It also needs App Configuration Data Reader when the model name is stored there.
Local scripts use only `AzureCliCredential`, check the explicit tenant/subscription,
and bind token requests to that subscription. This also supports managed-identity
CLI sessions, whose token command does not accept an explicit tenant argument.
Set `BUILD_COMMIT` on the function app at deployment; the eval reads it from Azure.
The model name comes from `OPENAI_MODEL` on the app, or its live App Configuration
key when no app override is set. Evaluation never infers either value from the checkout.

```sh
python scripts/evalGolden.py --report eval-reports/current.json
python scripts/evalGolden.py --report eval-reports/next.json --compare eval-reports/current.json
```

If the Python Storage SDK cannot connect from the evaluation host but normal
Azure CLI storage commands can, select `--transport cli`. This uses the same
checked tenant, subscription, live pipeline and scorer, with CLI batch transfers.
It neither changes network rules nor falls back to account keys. The report saves
the complete CLI command output. The default remains `--transport sdk`. Confirm
that the chosen client can reach the intended storage account before a load run.

The script uploads unique paths under `_eval/`, waits for output, prints scores
per field, saves complete output and deletes only files belonging to that run.
It recognizes both the original flat output names and folder-preserving names.
Only use the baseline comparison against an isolated test deployment. An interrupted
or timed-out run can produce late output after cleanup; inspect its run ID before
removing those files. Exit 0 means the complete run passed, 1 means it missed a
threshold, and 2 means evaluation could not finish. A failed check does not undo
a deployment.

## Check every deployment

The hooks use the Python environment selected by `PYTHON`; otherwise the Bash hooks
use `python3` (or `python`) and the PowerShell hooks use `python` on PATH.
Install the development requirements there before deployment. Set the existing
`AZURE_ENV_NAME`, tenant and subscription explicitly. The hook compares the active
CLI account with the selected environment; it never signs in or switches accounts.

```sh
azd env set EVAL_ON_DEPLOY true --no-prompt
azd deploy --no-prompt
```

Run these from a clean committed checkout. After code deployment, the hook stamps
`BUILD_COMMIT`, reads it back, verifies the Event Grid subscription, then evaluates.
Uncommitted changes stamp the commit with a `-dirty` suffix, and a checkout without
git stamps `unknown`; the hook warns but still creates the subscription.
An existing subscription does not skip the evaluation. Set
`BRONZE_EVENT_SUBSCRIPTION_NAME` to the existing name when adopting a deployment;
the hook refuses to add a competing subscription to a topic that already has one.
The default check is off. Exit 1 means the completed score failed; exit 2 means a
check could not run. Neither rolls back code already deployed. For a low score,
set review mode to `always` while investigating and deliberately publish that rules
file. The hook never weakens the prompt or changes review rules to obtain a pass.

All subprocesses have closed input and bounded timeouts. `DEPLOY_HOOK_TIMEOUT_SECONDS`
defaults to 1800 and cannot exceed 3600. Use your environment's approved identity
wrapper when invoking hooks or SDK scripts. A function key or token stays in an
environment variable; do not put it in a command line or URL.

The postdeploy hook uses azd's `interactive: true` console binding on Windows and
POSIX so a successful normal `azd deploy --no-prompt` displays the evaluation
report. The hook itself never prompts: its subprocess input remains closed,
timeouts and secret redaction remain active, and evaluation failures still stop
deployment. See the [azd hook schema](https://learn.microsoft.com/en-us/azure/developer/azure-developer-cli/azd-schema#hook-definition).

New data storage accounts receive a lifecycle policy deleting base blobs under
`bronze/_eval/`, `silver/_eval/`, `gold/_eval/` and `prompts/_eval/` after seven days
without modification. For a reused account, merge these prefixes into its existing
policy deliberately; the template does not replace a reused account's policy.
This is a fallback for interrupted checks, not proof of immediate cleanup.

## Export reviewed examples

Set `REVIEW_URL` to the function's `/api` URL and exactly one of `FUNCTION_KEY` or
`REVIEW_ACCESS_TOKEN`. The CLI identity must have blob read permission in the
explicit storage account. Export requires read access to the review API.

```sh
python scripts/exportReviewedCases.py --output reviewed-candidates --timeout-seconds 600
```

The identity and storage arguments use the same environment variables as evaluation.
Each completed person-approved case produces a source document and an expected JSON
file, named by case ID. The export report lists partial failures; an overwritten
source returns 409 rather than silently exporting the wrong version. Inspect pairs
before copying approved examples into a private golden set. Export never changes
the shipped golden set. Its default output directory is ignored by Git.

The synthetic set is small and the model is not perfectly repeatable. Passing it
does not measure customer accuracy, and a minutes-long test is not a multi-day soak.
