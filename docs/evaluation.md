# Evaluate extracted fields

The sample contains 37 fictional invoices and their known answers: the original
25 plus twelve harder cases. A high sample
score checks the mechanism; it does not estimate accuracy on customer documents.
Keep customer examples and exported documents in private storage or a private fork.

Install Python 3.11 or later and the development dependencies from the repository root:

```sh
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
Local scripts use only `AzureCliCredential`, with an explicit tenant and subscription.
Set `BUILD_COMMIT` and `OPENAI_MODEL` on the function app at deployment; the eval
reads these from Azure rather than inferring the running commit from the checkout.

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
