# Pipeline options

The default path extracts text with Document Intelligence, calls the model once,
and writes a JSON file to `silver`. Audio files use Speech instead of Document
Intelligence. Runtime settings are captured when an instance starts, so a replay
uses the same routing and output options.

The app setting and the azd environment variable have the same name. Set them
with `azd env set <name> <value>` and `azd provision`.

| Setting | Default | Effect |
| --- | --- | --- |
| `AOAI_MULTI_MODAL` | `false` | Convert PDF pages and supported images to PNG and send them directly to the model. |
| `AI_VISION_ENABLED` | `false` | Unsupported. Documents not handled by multimodal mode end with an unsupported-configuration status. Use Document Intelligence or multimodal mode. |
| `LOG_CONTENT` | `false` | Opt in to logging extracted text and prompts. Enable only for synthetic test data. |
| `OUTPUT_KEEP_FOLDERS` | `false` | Preserve input folders and the extension in output names. Always on when human review is on. |
| `OPENAI_API_VERSION` | `2024-10-21` | Azure OpenAI API version. Set by the template; not an azd variable. |

For example, `bronze/a/x.pdf` produces `silver/x-output.json` by default.
With folder preservation enabled it produces `silver/a/x.pdf-output.json`.
The full name avoids collisions between folders and file types. With
`HUMAN_REVIEW_ENABLED=true`, output always uses the folder-preserving name,
whatever `OUTPUT_KEEP_FOLDERS` says.

With review off and `OUTPUT_KEEP_FOLDERS=false`, files with the same name in
different folders, or with different extensions, write the same output and the
last one processed overwrites the others: `bronze/a/x.pdf`, `bronze/b/x.pdf` and
`bronze/x.png` all write `silver/x-output.json`. If your input can contain such
names, turn folder preservation on before uploading them:

```sh
azd env set OUTPUT_KEEP_FOLDERS true
azd provision
```

Restart the app afterwards. The change applies to documents that start after the
new setting is loaded; existing output keeps its name. Anything that reads
`silver` must then use the folder-preserving names.

Configuration is loaded when each configuration object is initialized. Restart
the app after changing App Configuration values. App settings take precedence
unless `allow_environment_variables=false`. The original local development
credential chain remains; hosted workers use managed identity. Configuration
errors do not include connection strings.

Earlier versions logged the App Configuration connection string when they fell
back from the endpoint to a connection string, which happens mainly in local
setups. The connection string is no longer logged. If you used a connection string
locally with an earlier version, check your local logs and rotate the App
Configuration access key if it was recorded.

`PROMPT_FILE=COSMOS` is unsupported and reports the setting by name. Use the YAML
prompt in the configured prompt container instead. Blank Document Intelligence
results are treated as empty text.

The main infrastructure template exposes `multiModal`, `ai_vision_enabled`,
`logContent`, and `outputKeepFolders`. To change an existing app's options without
a full provision, use the smaller template through `configurePipeline.py`. Pass
the app's current `BUILD_COMMIT` to keep it, and every option you want on: options
not given are set to `false`. PowerShell:

```powershell
$group = azd env get-value AZURE_RESOURCE_GROUP
$app = azd env get-value PROCESSING_FUNCTION_APP_NAME
$commit = az functionapp config appsettings list -g $group -n $app --query "[?name=='BUILD_COMMIT'].value | [0]" -o tsv
python scripts/configurePipeline.py --subscription (azd env get-value AZURE_SUBSCRIPTION_ID) --tenant (azd env get-value AZURE_TENANT_ID) --resource-group $group --app $app --build-commit $commit --multi-modal
```

Bash:

```sh
group=$(azd env get-value AZURE_RESOURCE_GROUP)
app=$(azd env get-value PROCESSING_FUNCTION_APP_NAME)
commit=$(az functionapp config appsettings list -g "$group" -n "$app" --query "[?name=='BUILD_COMMIT'].value | [0]" -o tsv)
python3 scripts/configurePipeline.py --subscription "$(azd env get-value AZURE_SUBSCRIPTION_ID)" --tenant "$(azd env get-value AZURE_TENANT_ID)" --resource-group "$group" --app "$app" --build-commit "$commit" --multi-modal
```

The other options are `--ai-vision`, `--log-content` and `--keep-folders`. The
next `azd provision` resets all four to the azd environment's values, so also set
them there (`azd env set AOAI_MULTI_MODAL true`) to keep the change.

The helper supplies existing settings as a secure deployment parameter and removes
its temporary parameter file when the command exits. It keeps an existing
`OPENAI_API_VERSION` and sets the default only when the app has none. It requires an existing CLI
sign-in and never changes the selected account. `azd provision` and `azd up` do
not keep an existing value: the main template sets `OPENAI_API_VERSION` to
`2024-10-21` in App Configuration and on the app each time. Do not run concurrent setting
updates against the same app.

Run `python -m pytest -q` and `python -m ruff check pipeline scripts` before
deployment. The unit tests cover blank extraction, image conversion, configuration errors, routing,
output names and content logging. Cloud checks and extraction accuracy require
the deployed environment; see [evaluation.md](evaluation.md).
