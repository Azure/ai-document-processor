# Pipeline options

The default path extracts text with Document Intelligence, calls the model once,
and writes a JSON file to `silver`. Audio files use Speech instead of Document
Intelligence. Runtime settings are captured when an instance starts, so a replay
uses the same routing and output options.

| Setting | Default | Effect |
| --- | --- | --- |
| `AOAI_MULTI_MODAL` | `false` | Convert PDF pages and supported images to PNG and send them directly to the model. |
| `AI_VISION_ENABLED` | `false` | Currently returns an explicit unsupported-configuration status. Use Document Intelligence or multimodal mode. |
| `LOG_CONTENT` | `false` | Opt in to logging extracted text and prompts. Enable only for synthetic test data. |
| `OUTPUT_KEEP_FOLDERS` | `false` | Preserve input folders and the extension in output names. |
| `OPENAI_API_VERSION` | `2024-10-21` | Azure OpenAI API version. |

For example, `bronze/a/x.pdf` produces `silver/x-output.json` by default.
With folder preservation enabled it produces `silver/a/x.pdf-output.json`.
The full name avoids collisions between folders and file types.

Configuration is loaded when each configuration object is initialized. Restart
the app after changing App Configuration values. App settings take precedence
unless `allow_environment_variables=false`. The original local development
credential chain remains; hosted workers use managed identity. Configuration
errors do not include connection strings.

The original configuration code logged the App Configuration connection string
only in its fallback path, after the endpoint attempt was unavailable or failed.
A standard deployment uses the endpoint and managed identity successfully, so it
does not reach that logging path. The fix removes connection-string logging from
the fallback, including local setups that supply a connection string. The local
regression check removes `APP_CONFIGURATION_URI`, supplies a fake connection
string, verifies that the loader receives it, and captures the logs. The same
check against the baseline demonstrates that it can detect the leak. No real
credential is needed for this test.

`PROMPT_FILE=COSMOS` is unsupported and reports the setting by name. Use the YAML
prompt in the configured prompt container instead. Blank Document Intelligence
results are treated as empty text.

The main infrastructure template exposes `multiModal`, `ai_vision_enabled`,
`logContent`, and `outputKeepFolders`. To update an existing app's options while
preserving its runtime settings, use the smaller template:

```powershell
python scripts/configurePipeline.py --subscription $env:AZURE_SUBSCRIPTION_ID --tenant $env:AZURE_TENANT_ID --resource-group $env:AZURE_RESOURCE_GROUP --app $env:PROCESSING_FUNCTION_APP_NAME --build-commit $env:BUILD_COMMIT --multi-modal
```

The helper supplies existing settings as a secure deployment parameter and removes
its temporary parameter file when the command exits. It keeps an existing
`OPENAI_API_VERSION` and sets the default only when the app has none. It requires an existing CLI
sign-in and never changes the selected account. `azd provision` and `azd up` do
not keep an existing value: the main template sets `OPENAI_API_VERSION` to
`2024-10-21` in App Configuration and on the app each time. Do not run concurrent setting
updates against the same app.

Run `python -m pytest -q` and `python -m ruff check .` before deployment. The unit
tests cover blank extraction, image conversion, configuration errors, routing,
output names and content logging. Cloud checks and extraction accuracy require
the deployed environment; see [evaluation.md](evaluation.md).
