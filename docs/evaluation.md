# Evaluate extracted fields

The sample has two tiers of fictional invoices with known answers. The core tier
is 37 documents: the original 25 plus twelve harder cases. The challenge tier,
in `data/golden/challenge/`, is 29 documents that are each hard for one named
reason; see [Tiers](#tiers). A high sample score checks the mechanism; it does
not estimate accuracy on customer documents. Keep customer examples and exported
documents in private storage or a private fork.

Install Python 3.11 (the version the function app runs and CI uses) and Node.js. The review-page test runs JavaScript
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
An expected `null` means the document does not contain the value: only `null` or
a blank string is right, and any invented value is wrong, whatever the match type.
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

These values are all in the azd environment. To load them into the shell, use
`set -a; eval "$(azd env get-values)"; set +a` in Bash, or in PowerShell:

```powershell
azd env get-values | ForEach-Object {
  if ($_ -match '^([^=]+)="?(.*?)"?$') { Set-Item "env:$($Matches[1])" $Matches[2] }
}
```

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

## Tiers

The core tier's documents print every value plainly, so the shipped prompt gets
nearly every field right and only a badly broken prompt fails it. The challenge tier exists to
catch the ordinary prompt changes that core cannot see. Each tier is scored on its
own and must pass its own thresholds; the run passes only if every tier passes.
The top-level `Overall` score covers all documents and is informational.

| Tier | Folder | Documents | Pass mark | Field minima |
|---|---|---|---|---|
| core | `data/golden/` | 37 | 0.90 | total 0.95 |
| challenge | `data/golden/challenge/` | 29 | 0.93 | currency 0.93; invoice_date, purchase_order, total 0.89; invoice_number, marker 0.86; vendor 0.82 |

The top-level `eval` rules in `eval.yaml` are the core tier. Each entry under
`tiers` names its folder, pass mark and field minima; it inherits the top-level
match types and tolerances, and its `fields` entries override them per field.

### What the challenge documents cover

`data/golden/challenge/cases.json` records, for each document, the field it
targets, why it is hard and what a wrong answer looks like.

- Competing amounts: an overdue previous balance added to the amount due, a deposit
  deducted after the total, a bold early-payment price, a converted US-dollar
  amount, a void original total, a VAT summary whose totals row has no label,
  and 62 line items over three pages with carried-forward subtotals.
- Currency: a euro sign after the amount with `1.234,56` separators, Swiss `4'053.75`,
  Swedish `kr` with space separators, a pound sign without `GBP`, a dollar sign
  on an Australian invoice, and French and German invoices.
- Dates: `07/04/2026` written day first, a date that appears only in a sentence,
  `3. März 2026`, `12 février 2026`, and a grid where labels and values are in
  separate rows.
- Identity: a credit note quoting the original invoice, an invoice number labelled
  "Document no." next to a cancelled "Invoice no.", an invoice number broken over
  two lines, a factoring company in a prominent remit-to box, a buyer address set
  larger than the vendor name, and a vendor name packed with its address.
- Purchase orders: one absent among contract and order-confirmation numbers, and one
  revised order that supersedes another.
- Layout: dense two-column small print full of other amounts and dates, a 100 DPI
  skewed speckled scan and an upside-down scan with no text layer.
- A delivery note that is not an invoice: its invoice number, date, total and
  currency are expected to be `null`.

The expected answers follow these field meanings. `total` is the document's own
grand total including tax, shipping and discounts, before deducting payments or
deposits and without earlier balances; a credit note's total is negative.
`invoice_number` and `invoice_date` belong to the document itself, not to an
invoice it refers to. `vendor` is the business that issued the document, without
its address. `currency` is the ISO code, inferred from the symbol and country when
no code is printed. A value the document does not contain is `null`.

The shipped prompt does not state all of these meanings, and its response schema
requires a number for `total`, so the delivery note's `total` is always wrong.
Neither is a fault of the expected answers; they are the measured gap between the
shipped prompt and a careful reader.

### Read a failing report

The console prints, for each tier, every field score (with its minimum), each
document with wrong fields, and a verdict that lists the thresholds that were
missed, then one summary line. This excerpt is from the currency-as-printed
prompt below:

```text
[challenge] currency: 23/29 (0.7931, min 0.93)
[challenge] ch-07-pound-symbol.pdf: wrong fields: currency
[challenge] 189/203 (0.9310), pass mark 0.93: FAILED: currency 0.7931 below minimum 0.93
Overall: 0.9610; core 0.9846 passed; challenge 0.9310 FAILED; passed=False
Regressed: challenge: currency 0.7931 below minimum 0.93
```

The report JSON has `tiers.<tier>.per_field` and `failures`, and under `documents`
each document's tier and the expected and actual value of every field, plus the
raw model output under `outputs`. Look up the document in `cases.json` to see
whether the wrong answer is the trap it was built to test. Values are kept out of
the console so deployment logs do not copy document content.

### Add a challenge document

1. Add a drawing function and a `CASES` entry (kind, function, target field, reason,
   wrong answer) at the end of `scripts/makeChallengeInvoices.py`. Use only
   invented names, addresses and numbers; make the document hard for one reason.
2. Delete `data/golden/challenge/` and run `python scripts/makeChallengeInvoices.py`.
   Existing files regenerate byte for byte; the generator refuses to overwrite a
   file that is present. `--check` compares the committed files with a fresh
   generation, and a unit test does the same.
3. Check the expected answer by reading the rendered page as a careful person
   would, then run the live evaluation several times. If the shipped prompt fails
   the document, confirm that the expected answer, not the document, is right.
   Recalibrate the challenge thresholds as below, because a new document changes
   the denominators.

### How the thresholds were chosen

Thresholds were set from seven complete runs of the shipped prompt (data/prompts.yaml)
against one test deployment using the model deployment gpt-5-mini with API
version 2024-10-21:

| Tier | Lowest | Highest | Runs |
|---|---|---|---|
| core | 258/259 (0.9961) | 259/259 | 4 of 7 lost one purchase_order ("Not provided" for null) |
| challenge | 193/203 (0.9507) | 197/203 (0.9704) | 193, 194, 195, 196, 196, 197, 197 |

In every run the shipped prompt got the same challenge fields wrong: the delivery
note's invoice number, date and total, the superseded purchase order (copied with
its note), and the wrapped invoice number (with a space). The delivery note's
currency was sometimes wrong as well, for example `XXX` where `null` is expected.
Vendor and marker varied:
up to three documents per run put an address after the vendor name (the remit-to,
buyer-prominent and letterhead cases) and up to two copied the Marker: label.

The core tier keeps its existing bar. The challenge pass mark is four fields
(about two points) below the lowest run, and each field minimum is two documents
below that field's lowest run, rounded down: for example vendor was never below
26/29, so its minimum is 24/29 (0.82). A minimum catches a change that breaks one
kind of document even when the overall score barely moves.

Five prompt changes were then each run once with --prompt, keeping the schema:

| Prompt change | Core | Challenge | Result |
|---|---|---|---|
| Drop "Do not invent missing values" and "or null if not provided" | 256/259, passed | 197/203, passed | not caught; core lost three purchase_order |
| currency (as printed on the invoice) | 255/259, passed | 189/203; currency 23/29 | challenge fails |
| invoice_date (as printed on the invoice) | 259/259, passed | 191/203; invoice_date 24/29 | challenge fails |
| total (number, the amount due) | 258/259, passed | 194/203; total 26/29 | not caught |
| One-line prompt "Extract the invoice fields as JSON." | 259/259, passed | 191/203; invoice_date 25/29 | challenge fails |

The core tier passed every change; three of the five failed only on the challenge
tier, and the report named the field and documents. Two realistic changes moved
only two or three documents and stayed inside the margin. Tighter thresholds would
catch them but would also fail on the shipped prompt's own variation; add documents
of that kind instead. Recalibrate after changing documents, model or prompt, and
treat a failure near a threshold by rerunning before investigating.

### Choose tiers and cost

`--tiers core` or `--tiers core,challenge` selects tiers; the default runs all of
them. The deploy hook reads `EVAL_TIERS` from the azd environment, so
`azd env set EVAL_TIERS core` keeps a deploy-time check to the core tier.
A full run of both tiers (66 documents) started by hand, including upload,
processing and cleanup, took 60 to 187 seconds on test deployments (about 110
seconds on Dedicated), and the core tier alone 45 to 130 seconds. A run from the
deploy hook can take several minutes longer, because uploads reach the app through
Event Grid or polling and a freshly deployed app starts cold; one deploy-time
run of both tiers on Dedicated took about 7 minutes 20 seconds. The time varies
with the hosting plan, the model deployment's load and whether the app is warm.
The challenge tier adds about 30 model calls per run.

The deploy-time evaluation runs in the postdeploy hook. The duration azd reports
after `azd up` includes it; after `azd deploy`, azd reports the deployment time
without it, and the hook's own output follows.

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
With polling ingestion (`LogsAndContainerScan` on Dedicated or `PrivateTimerScan`
on Flex Consumption) there is no subscription to create or verify. The hook then
checks the live settings instead: it reads `BLOB_TRIGGER_SOURCE`,
`FUNCTION_APP_HOST_PLAN` and `AZURE_NETWORK_ISOLATION` from the app and refuses a
combination outside the [supported table](privateNetworking.md), requires Always
On for a Dedicated plan, and refuses to continue if the bronze system topic has a
subscription that delivers to this pipeline (polling must be the only listener).
It stamps `BUILD_COMMIT` as above and goes on to the evaluation. The evaluation
uploads to `bronze` and waits for the polling trigger to start each case, so
allow for discovery latency: about a minute for the Flex timer, and up to ten
minutes for Dedicated polling. The hook gives the evaluation at most 15 minutes
(`--timeout-seconds`), or less when the hook's overall limit,
`DEPLOY_HOOK_TIMEOUT_SECONDS`, has less time remaining.
The default check is off. The hook writes its report to
`eval-reports/post-deploy.json`, replacing the previous deployment's report; copy
it elsewhere to keep it. Exit 1 means the completed score failed; exit 2 means a
check could not run. Neither rolls back code already deployed. For a low score,
set review mode to `always` while investigating and deliberately publish that rules
file. The hook never weakens the prompt or changes review rules to obtain a pass.

All subprocesses have closed input and bounded timeouts. `DEPLOY_HOOK_TIMEOUT_SECONDS`
defaults to 1800 and cannot exceed 3600. A function key or token stays in an
environment variable; do not put it in a command line or URL.

The postdeploy hook uses azd's `interactive: true` console binding on Windows and
POSIX so a successful normal `azd deploy --no-prompt` displays the evaluation
report. The deployment time azd reports does not include this evaluation, which
runs after the code deployment. The hook itself never prompts: its subprocess input remains closed,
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
explicit storage account. Export requires read access to the review API. In
PowerShell:

```powershell
$env:REVIEW_URL = (azd env get-value PROCESSING_FUNCTION_URL) + '/api'
$env:FUNCTION_KEY = az functionapp keys list -g (azd env get-value AZURE_RESOURCE_GROUP) -n (azd env get-value PROCESSING_FUNCTION_APP_NAME) --query functionKeys.default -o tsv
```

In Bash:

```sh
export REVIEW_URL="$(azd env get-value PROCESSING_FUNCTION_URL)/api"
export FUNCTION_KEY="$(az functionapp keys list -g "$(azd env get-value AZURE_RESOURCE_GROUP)" -n "$(azd env get-value PROCESSING_FUNCTION_APP_NAME)" --query functionKeys.default -o tsv)"
```

In Entra mode, set `REVIEW_ACCESS_TOKEN` instead; see
[human review](humanReview.md#test-only-an-approver-token-without-a-browser).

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
