# Runtime compatibility

The app uses Python 3.11. Runtime dependencies are pinned in
`pipeline/requirements.txt`; test and lint tools live in
`pipeline/requirements-dev.txt`. Use Python 3.11 locally as well; CI tests on it.

| Package | Target |
| --- | --- |
| OpenAI | 3.65.0 |
| Azure Functions | 1.26.0 |
| Durable Functions | 1.7.0 |
| Azure Identity | 1.27.1 |
| Azure Cosmos | 4.17.1 |
| Azure Blob Storage | 12.31.1 |
| cryptography | 50.0.2 |

Azure Functions 2.4.0 requires Python 3.13. Version 1.26.0 is retained for the
Python 3.11 deployment. Upgrade the runtime and validate all trigger bindings
before moving to the next major version. The dependency metadata is available
from [PyPI](https://pypi.org/project/azure-functions/2.4.0/).

MSAL 1.39.0, required by the current identity stack, constrains cryptography to
versions below 51. Pip rejects the 51.0.1 combination. Version 50.0.2 is the
newest compatible stable release; upgrade it when the identity stack supports 51.

The model call still uses `AzureOpenAI` with a versioned endpoint and a refreshing
Microsoft Entra token provider. The [official Python SDK reference](https://developers.openai.com/api/reference/python)
documents those options. The API version is configured independently from the
model deployment version. Upgrading the SDK does not change the model.

CI installs these exact dependencies on Python 3.11 before running tests.
The function-key-protected `GET /api/health` route returns the live `BUILD_COMMIT`,
Python version and installed dependency versions. It returns 503 if a required
package or build stamp is missing. It does not return application settings.
For example:

```sh
curl -sS -H "x-functions-key: <function key>" "$(azd env get-value PROCESSING_FUNCTION_URL)/api/health"
```

```json
{"build_commit": "<40-character commit>", "python": "3.11.x",
 "packages": {"openai": "3.65.0", "azure-functions": "1.26.0", "...": "..."}}
```

After upgrading dependencies, check these versions on the deployed app and run
the [golden evaluation](evaluation.md); a local installation does not show what
the deployed app runs. See [operations](operations.md#check-health-and-the-deployed-commit).

The conversation-history container retains messages for 24 hours by default.
That existing TTL limits storage but means the chat history is not a permanent
audit record. All three model-activity history writes (system, user and assistant
with usage) are best effort. A failed write emits a content-free warning with the
case ID and role; diagnostic messages or usage entries may be absent. The model
result is retained, so history-write errors alone do not cause a model retry.
This is not an exactly-once inference guarantee across crashes or unrelated
activity failures. Approval and case records remain mandatory and have a separate
retention policy.
