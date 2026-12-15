# AI Document Processor (ADP)

YouTube Videos: 
- [Overview](https://www.youtube.com/watch?v=Sd6J3MQ4ouc&t=10s) 
- [Deployment Instructions](https://www.youtube.com/watch?v=TkUfFDO-c98)
- [Local Deploy](https://www.youtube.com/watch?v=8G7wWJQLxOU&t=9s)
  
## Description
AI Document Processor Accelerator is designed to help companies leverage LLMs to automate document and file processing tasks. The accelerator uses bicep templates to provision Azure Function App, Storage account,  to manage your documents life cycle from raw PDF, word doc, or .mp3, extract meaningful entities and insights, and write an output report, CSV, or JSON to a blob storage container. 

**Known limitation:** audio transcription does not currently work in the deployed
configuration. An audio file fails with
`Speech submission failed: HTTP 403 Forbidden: No permission to access this outbound connection.`
This predates the human review changes; see [troubleshooting](docs/troubleShootingGuide.md#audio-files-fail-with-no-permission-to-access-this-outbound-connection).

An optional human review step can hold extracted results for a person to approve,
correct or reject before they are released to the `gold` container. Review is off
by default.

## Business Value
- *Developer Foundation* -  AI Document Processor is intended to serve as an initial foundation to build your workflow on top of. Developers can write custom logic within the azure functions and leverage existing utility functions to write to blob and call Azure OpenAI models.
- *Automated Infrastructure Provisioning* - The bicep templates spin up the required infrastructure and builds a deployment pipeline for Azure Functions
- *RBAC Configuration* - The bicep templates spin up infrastructure with managed identities and appropriate access to reduce initial overhead tasks such as granting permissions between services. 

## Resources
- Azure Function App and its hosting plan (Flex Consumption or Dedicated App Service plan)
- Azure AI Foundry account with a `gpt-5-mini` model deployment
- Azure AI Services (Document Intelligence and Speech)
- Azure Storage accounts (data and Functions host)
- Azure App Configuration
- Key Vault
- Cosmos DB (conversation history, prompts and review records)
- Application Insights and Log Analytics
- Event Grid system topic on the data storage account
- With network isolation: virtual network, private endpoints and private DNS zones; optionally a test VM with Bastion and a VPN gateway

## Architecture

### Main Components
<img width="835" height="535" alt="image" src="https://github.com/user-attachments/assets/e23c9da1-8102-4d1d-8fa7-ca36f4511230" />


### Data Flow
<img width="935" height="617" alt="image" src="https://github.com/user-attachments/assets/8d7d4aad-961f-4d1a-a6ea-660dbdf6fc43" />

### ZTA Network Architecture
<img width="1840" height="935" alt="image" src="https://github.com/user-attachments/assets/41adbe41-c7de-4cbe-84a8-4110c28f40e4" />


## Documentation map

Start with the row that matches your configuration. The supported configurations
are the hosting plan (`FlexConsumption` or `Dedicated`) combined with public or
private networking.

| Task | Follow |
| --- | --- |
| Install with public endpoints (Flex Consumption or Dedicated) | [Deployment Instructions](#deployment-instructions) below |
| Install with private endpoints (Flex Consumption or Dedicated) | [Private deployment setup](docs/privateNetworking.md) |
| Deployment options, environment variables and hosting plans | [Deployment guide](docs/OFFICIAL-DEPLOYMENT-GUIDE.md) |
| Turn on human review in key mode or Entra mode; reviewer guide | [Human review](docs/humanReview.md) |
| Pipeline options (multimodal, content logging, output names) | [Pipeline options](docs/pipelineConfiguration.md) |
| Health, deployed commit, stuck cases, key rotation, uninstall, costs | [Operations](docs/operations.md) |
| Monitoring queries | [Review telemetry](docs/reviewMonitoring.md) and [tracing](docs/TelemetryMonitoringInfo.md) |
| Errors and fixes | [Troubleshooting](docs/troubleShootingGuide.md) |
| Evaluation, deployment hooks and test prerequisites | [Evaluation](docs/evaluation.md) |
| Upgrading an existing installation | [CHANGELOG upgrade notes](CHANGELOG.md#upgrade-notes) |
| Runtime and dependency versions | [Dependency compatibility](docs/dependencies.md) |

## Pre-Requisites

Tools:
- Azure CLI (`az`)
- Azure Developer CLI (`azd`), recent enough to provide `azd env config set` and `azd hooks run`.
  The private jump VM's azd 1.14.0 lacks `azd env config set`: there it prints the
  `azd env` help and exits 0 without setting anything
- Python 3.11, the version the function app runs and CI tests. The deployment hooks
  run the interpreter named by `PYTHON`, otherwise `python3` or `python` on PATH
  (`python` on Windows). Install `pipeline/requirements-dev.txt` into that environment
  (see [deployment hook prerequisites](docs/evaluation.md#check-every-deployment))
- git; the deploy hook stamps the deployed commit from the checkout
- On Windows, PowerShell 7.4 or later (`pwsh`); the azd hooks and the PowerShell examples use it.
  On Linux and macOS the hooks run under `sh`
- Azure Functions Core Tools, only to run the function app locally
- Node.js, only to run the test suite

Permissions:
- Azure: on the target resource group, permission to create resources and role
  assignments, for example Owner, or Contributor plus Role Based Access Control
  Administrator. If azd creates the resource group, the identity also needs
  permission to create resource groups in the subscription.
- Microsoft Entra ID, only for Entra review mode: permission to register applications
  (some tenants limit this to roles such as Application Developer), and a role that
  can assign users to enterprise applications, such as Cloud Application Administrator,
  or ownership of the review application.

Quota:
- The model region (`AOAI_LOCATION`, default the deployment region) needs
  `gpt-5-mini` GlobalStandard quota for the deployment capacity, 100 by default. Set
  `OPENAI_DEPLOYMENT_CAPACITY` to a lower value to match available quota.
- Dedicated hosting needs App Service plan quota for the SKU (`S2` by default; set
  `FUNCTION_APP_SKU` to change it). Flex
  Consumption needs a Flex-enabled region with regional memory quota (2,048 MB per instance).
- A private installation with a test VM needs VM-family quota for `AZURE_VM_SIZE`
  (default `Standard_D8s_v5`, eight vCPUs).
  
## Deployment Instructions

For private endpoints, use the [private deployment setup](docs/privateNetworking.md)
before provisioning; creating a new jump VM requires its ARM-first handoff.
The `azd up` sequence below applies to public deployment.

1. Fork and clone this repository, then install the
   [deployment hook prerequisites](docs/evaluation.md#check-every-deployment).
2. Sign in to Azure CLI and Azure Developer CLI for the same tenant and subscription:

   ```sh
   az login --tenant <tenant-id>
   az account set --subscription <subscription-id>
   azd auth login --tenant-id <tenant-id>
   ```

   For a service principal, use `az login --service-principal --username <client-id> --tenant <tenant-id> --certificate <pem-file>`
   (or `--federated-token`) and `azd auth login --client-id <client-id> --tenant-id <tenant-id> --client-certificate <pem-file>`
   (or `--federated-credential-provider`). The deployment hooks check that the
   Azure CLI account matches the azd environment's tenant and subscription.
3. Create the environment and provision. The examples below use an existing resource
   group and a principal already signed in to both CLIs. Set `ADP_ENVIRONMENT`,
   `ADP_RESOURCE_GROUP`, `ADP_LOCATION`, `ADP_MODEL_LOCATION` and
   `ADP_PROVISIONER_OBJECT_ID` for your deployment. The object ID is the object ID
   of the signed-in user (`az ad signed-in-user show --query id -o tsv`) or of the
   service principal's enterprise application, not its client ID. Set
   `ADP_PRINCIPAL_TYPE` to `User` or `ServicePrincipal` to match, and choose
   `Dedicated` or `FlexConsumption` for `ADP_HOST_PLAN`.

PowerShell 7.4:

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$subscription = az account show --query id -o tsv
$tenant = az account show --query tenantId -o tsv
azd env new $env:ADP_ENVIRONMENT --subscription $subscription --location $env:ADP_LOCATION --no-prompt
# HUMAN_REVIEW_ENABLED: set true to enable human review; see docs/humanReview.md
azd env set "AZURE_RESOURCE_GROUP=$env:ADP_RESOURCE_GROUP" "AZURE_TENANT_ID=$tenant" `
    "AZURE_PRINCIPAL_ID=$env:ADP_PROVISIONER_OBJECT_ID" "AZURE_PRINCIPAL_TYPE=$env:ADP_PRINCIPAL_TYPE" `
    "FUNCTION_APP_HOST_PLAN=$env:ADP_HOST_PLAN" "AOAI_LOCATION=$env:ADP_MODEL_LOCATION" `
    AZURE_NETWORK_ISOLATION=false AZURE_DEPLOY_VM=false AZURE_DEPLOY_VPN=false `
    AI_VISION_ENABLED=false AOAI_MULTI_MODAL=false HUMAN_REVIEW_ENABLED=false --no-prompt
# The template requires this secure input even for public installs without a VM.
# Its disposable value stays in the ignored, local environment configuration.
azd env config set infra.parameters.vmUserInitialPassword ([guid]::NewGuid().ToString('N') + 'aA7!') --no-prompt | Out-Null
azd up --no-prompt
```

Bash:

```sh
set -euo pipefail
subscription=$(az account show --query id -o tsv)
tenant=$(az account show --query tenantId -o tsv)
azd env new "$ADP_ENVIRONMENT" --subscription "$subscription" --location "$ADP_LOCATION" --no-prompt
# HUMAN_REVIEW_ENABLED: set true to enable human review; see docs/humanReview.md
azd env set "AZURE_RESOURCE_GROUP=$ADP_RESOURCE_GROUP" "AZURE_TENANT_ID=$tenant" \
    "AZURE_PRINCIPAL_ID=$ADP_PROVISIONER_OBJECT_ID" "AZURE_PRINCIPAL_TYPE=$ADP_PRINCIPAL_TYPE" \
    "FUNCTION_APP_HOST_PLAN=$ADP_HOST_PLAN" "AOAI_LOCATION=$ADP_MODEL_LOCATION" \
    AZURE_NETWORK_ISOLATION=false AZURE_DEPLOY_VM=false AZURE_DEPLOY_VPN=false \
    AI_VISION_ENABLED=false AOAI_MULTI_MODAL=false HUMAN_REVIEW_ENABLED=false --no-prompt
# The template requires this secure input even for public installs without a VM.
azd env config set infra.parameters.vmUserInitialPassword \
    "$(python3 -c 'import secrets; print(secrets.token_hex(16) + "aA7!")')" --no-prompt > /dev/null
azd up --no-prompt
```

`ADP_PRINCIPAL_TYPE` is `User` when you are signed in as yourself and
`ServicePrincipal` for a service principal; the same blocks work for both.

azd shows the postdeploy hook's output but not the output of the preprovision,
postprovision and predeploy hooks unless one fails. To confirm that postprovision
uploaded the prompt and rules files, list the `prompts` container:

```sh
az storage blob list --auth-mode login --account-name "$(azd env get-value AZURE_STORAGE_ACCOUNT)" --container-name prompts --query "[].name" -o tsv
```

It should list `prompts.yaml` and `review.yaml`.

If you run `azd up` interactively instead, azd prompts for every value that is not
set: environment name, subscription, location, resource group, hosting plan, network
isolation, VM deployment and the VM password. It fills `AZURE_PRINCIPAL_ID` from the
signed-in account. Set `AZURE_TENANT_ID` with `azd env set` as well, because the
deployment hooks read it from the azd environment.

To check the installation with review off, upload a PDF to the `bronze` container and
confirm that `silver/<name>-output.json` appears within a few minutes. With these
default settings, inputs that share a name in different folders write the same
output file; see [output names](docs/pipelineConfiguration.md) to keep them apart.

```sh
az storage blob upload --auth-mode login --account-name <data-storage-account> --container-name bronze --name invoice-001.pdf --file data/golden/invoice-001.pdf
az storage blob exists --auth-mode login --account-name <data-storage-account> --container-name silver --name invoice-001-output.json --query exists -o tsv
```

`azd env get-value AZURE_STORAGE_ACCOUNT` returns the data storage account name.
The shipped prompt extracts invoice fields. To review results before release, see the
[human review guide](docs/humanReview.md), which also covers
[Entra roles and the application registration](docs/humanReview.md#entra-identity-and-roles),
invoice rules, operator actions and verification of released output.

#### Deployment Options
 - functionAppHostPlan (`FUNCTION_APP_HOST_PLAN`, required)
    - Select `Dedicated` - if you want to have a dedicated VM. This gives you a dedicated VM which enables simpler troubleshooting. 
    - Select `FlexConsumption` if you want to have the function app scale based on the workload. The downsides of this is that you will not be able to SSH into your deployed code base, and troubleshooting can be a bit more difficult. Also, you may experience cold starts.
 - Network isolation (`AZURE_NETWORK_ISOLATION`; see "Network Isolated Deployment" below)
    - Select `false` if you want to deploy the function app on public IPs. This means all traffic will travel over the public internet. The endpoint can still be protected with authentication. This option is simpler and enables easy troubleshooting
    - Select `true` to deploy all resources on private endpoints behind a virtual network. This means all endpoints will not be exposed to the public internet, adding an additional layer of protection. Select this if policy or security consideration requires you to deploy on private endpoints.
 - Deploy VM (`AZURE_DEPLOY_VM`; see "Network Isolated Deployment" below)
    - Select `false` if you are deploying on public endpoints, it is only needed when deploying on a private network.
    - Select `true` if you are deploying to private endpoints. This will enable you to access your resources behind the virtual network. If you have other means of connecting to your virtual network (e.g. peering to a connectivity Virtual Network with a P2S VPN or S2S connection), then you can proceed without the VM.
 - Human review (`HUMAN_REVIEW_ENABLED`, default `false`). See [human review](docs/humanReview.md).

### Update the Pipeline for a customer's specific use case
This repository is intended to set up the scaffolding for an Azure OpenAI pipeline. The developer is expected to update the code in the `pipeline/activities` and `pipeline/function_app.py` to meet the customer's needs.
- `pipeline/function_app.py` - contains the standard logic for handling HTTP requests and invoking the pipeline leveraging [Azure Durable functions function chaining pattern](https://learn.microsoft.com/en-us/azure/azure-functions/durable/durable-functions-sequence?tabs=csharp). This file controls the high level orchestration logic for each step in the pipeline, while the logic for each step is contained within the `activities` directory
- `pipeline/activities` - contains each of the steps in the pipeline
  - runDocIntel.py - runs an OCR job on the blob, returns a text string with the content
  - speechToText.py - transcribes audio files
  - callFoundryMultiModal.py - sends PDF pages and images directly to the model when `AOAI_MULTI_MODAL` is on
  - callAiFoundry.py - retrieves prompt instructions and sends prompt instructions + text content from previous step to Azure OpenAI to generate a JSON output that extracts key content from the input blob
  - writeToBlob.py - writes the resulting JSON to blob storage to be consumed by a frontend UI or downloaded as a report
  - evaluateReview.py, updateReview.py, releaseReview.py and notifyReview.py - the optional human review step: apply the review rules, save the review record, release approved output to `gold`, and send notifications
- `pipeline/review_api.py` - the review API and optional review page; `pipeline/health.py` - the `/api/health` route; `pipeline/maintenance.py` - the optional daily history cleanup

The intent is for this base use case to be updated by the developer to meet the specific customer's use case.

### Run the Pipeline
The default pipeline processes PDFs from the azure storage account bronze container by extracting their text using Azure Document Intelligence, sending the text results to Azure OpenAI along with prompt instructions to create a summary JSON. Then we write the output JSON to blob storage silver container. The system prompt and user prompt can be updated in data/prompts.yaml file, which gets uploaded to the `prompts` container in the Azure Storage account when that container does not already have a `prompts.yaml`.

- Verify Function App deployment. Navigate to the function app overview page and confirm functions are present
- Update the `prompts.yaml` file in the prompts container of the storage account with your desired prompt instructions for the pipeline
- Use test_client.ipynb to start the pipeline for a blob over HTTP
- Pipeline should take ~30 sec to execute
- Results written to silver container of the storage account
- Monitor progress of pipeline using Log Stream

## Start the function locally
Starting the function app locally helps you quickly troubleshoot issues and add custom logic.

Local runs use storage connection strings, so the storage accounts must allow shared
key access. Enable it through the template so that the next provision does not turn
it off again: `azd env set ALLOW_STORAGE_KEY_ACCESS true`, then `azd provision`.
Use this for development installations only.

- Linux / WSL
  - Fetch remote settings, set up the virtual environment, and start the function app: `./scripts/startLocal.sh`
  - Check to ensure that blob connection strings are present in `pipeline/local.settings.json`
  - For quick restarts after setup, use `./scripts/startLocal.sh --skip-settings --skip-venv`

- Windows / PWSH
  - Fetch remote settings, set up the virtual environment, and start the function app: `./scripts/startLocal.ps1`
  - Check to ensure that blob connection strings are present in `pipeline/local.settings.json`
  - For quick restarts after setup, use `./scripts/startLocal.ps1 -SkipSettings -SkipVenv`

## Network Isolated Deployment (ZTA)
Before provisioning, follow the [private deployment setup](docs/privateNetworking.md)
to select the private ingestion mode for Dedicated or Flex hosting. If creating a jump VM, pin
`VM_SOURCE_REPOSITORY` and `VM_SOURCE_COMMIT` to your published fork and current
40-character commit.
Public deployments retain the Event Grid default.

- Follow the guide's existing-private-runner flow or its new-VM ARM-first flow; a machine outside the virtual network cannot run the private data-plane hooks
- After the provisioning pipeline is complete, connect to the Test VM through Bastion in the Azure Portal using the username "adp-user" and the VM password. In the ARM-first flow that is the secret in the Key Vault your parameter file references (see [Key Vault for the VM password](docs/privateNetworking.md#key-vault-for-the-vm-password)); with azd it is the value given to `vmUserInitialPassword` at the prompt or with `azd env config set`. You can also run the on-VM steps with `az vm run-command` instead of Bastion; see [run the handoff without Bastion](docs/privateNetworking.md#run-the-handoff-without-bastion)
- Open VS Code or Command Terminal
- Open the bootstrap's checkout, `C:\github\ai-document-processor`, which is at the pinned published commit
- Initialize the same azd environment and import the exact deployment outputs as shown in the guide; do not copy credentials or the private ARM parameter file
- Run azd deploy
    - If this fails, ensure that the variables in .azure/*/.env match your local machine's deployment

### Troubleshooting
- Leverage Log Stream to get real-time logging, which will give visibility into each step in the pipeline
- Leverage Log Analytics Workspace to run queries and see exceptions that occurred in the app
- For deployment issues, use the Development Tools SSH console to inspect the internal file system and get deployment logs
- For public deployment, consider running `azd up --debug 2>&1 | tee debug.log` (bash) or `azd up --debug 2>&1 | Tee-Object -FilePath debug.log` (pwsh) to save detailed deployment logs. For a new private VM, retain the guide's resolved ARM parameter file and separate deployment steps.
- See the [troubleshooting guide](docs/troubleShootingGuide.md) for specific errors and the [operations guide](docs/operations.md) for health checks and stuck cases.


### Common Issues
1. "The deployment pipeline appears to complete without error, but no functions appear in my Azure portal.
- Check Logs > Exceptions
- If there is an issue in `pipeline/configuration/configuration.py`, check authentication to App Configuration.
  - Check that appropriate IAM roles are assigned
  - Check the DefaultAzureCredential settings and ensure that they make sense
- Attempt to deploy the function app locally to confirm that there are no version or ModuleNotFound errors preventing start up.


2. "InternalSubscriptionIsOverQuotaForSku",a
            "message": "Operation cannot be completed without additional quota. See https://aka.ms/antquotahelp for instructions on requesting limit increases. \r\nAdditional details - Location:  \r\nCurrent Limit (Basic VMs): 0 \r\nCurrent Usage: 0\r\nAmount required for this deployment (Basic VMs): 1 \r\n(Minimum) New Limit that you should request to enable this deployment: 1. \r\nNote that if you experience multiple scaling operations failing (in addition to this one) and need to accommodate the aggregate quota requirements of these operations, you will need to request a higher quota limit than the one currently displayed."
- Try different regions and redeploy. The quota dashboard is not accurate. Attempt to deploy in West US2.

## Validation and configuration

With Python 3.11 and Node.js available (Node runs the review-page JavaScript checks),
run `python -m pip install -r pipeline/requirements-dev.txt`, `python -m pytest -q`, and `python -m ruff check pipeline scripts`.
See [pipeline options](docs/pipelineConfiguration.md), [evaluation](docs/evaluation.md), and [dependency compatibility](docs/dependencies.md).

--------------------------------------------------------------------------------
## License

See [LICENSE](LICENSE) for the license and copyright notice.
