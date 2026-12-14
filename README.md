# AI Document Processor (ADP)

YouTube Videos: 
- [Overview](https://www.youtube.com/watch?v=Sd6J3MQ4ouc&t=10s) 
- [Deployment Instructions](https://www.youtube.com/watch?v=TkUfFDO-c98)
- [Local Deploy](https://www.youtube.com/watch?v=8G7wWJQLxOU&t=9s)
  
## Description
AI Document Processor Accelerator is designed to help companies leverage LLMs to automate document and file processing tasks. The accelerator uses bicep templates to provision Azure Function App, Storage account,  to manage your documents life cycle from raw PDF, word doc, or .mp3, extract meaningful entities and insights, and write an output report, CSV, or JSON to a blob storage container. 

## Business Value
- *Developer Foundation* -  AI Document Processor is intended to serve as an initial foundation to build your workflow on top of. Developers can write custom logic within the azure functions and leverage existing utility functions to write to blob and call Azure OpenAI models.
- *Automated Infrastructure Provisioning* - The bicep templates spin up the required infrastructure and builds a deployment pipeline for Azure Functions
- *RBAC Configuration* - The bicep templates spin up infrastructure with managed identities and appropriate access to reduce initial overhead tasks such as granting permissions between services. 

## Resources
- Azure OpenAI
- Azure Function App
- App Service Plan
- Azure Storage Account
- Key Vault
- Application insights
- Azure Cognitive Services (Multi-Service)
- Cosmos DB

## Architecture

### Main Components
<img width="835" height="535" alt="image" src="https://github.com/user-attachments/assets/e23c9da1-8102-4d1d-8fa7-ca36f4511230" />


### Data Flow
<img width="935" height="617" alt="image" src="https://github.com/user-attachments/assets/8d7d4aad-961f-4d1a-a6ea-660dbdf6fc43" />

### ZTA Network Architecture
<img width="1840" height="935" alt="image" src="https://github.com/user-attachments/assets/41adbe41-c7de-4cbe-84a8-4110c28f40e4" />



## Pre-Requisites
- az cli
- azd cli
- Python 3.11+
- Azure Functions Core Tools
  
## Deployment Instructions

For private endpoints, use the [private deployment setup](docs/privateNetworking.md)
before provisioning; creating a new jump VM requires its ARM-first handoff.
The `azd up` sequence below applies to public deployment.

Fork and clone this repository, then install the [deployment hook prerequisites](docs/evaluation.md).
Sign in with Azure CLI and Azure Developer CLI for the same tenant and subscription.
The provisioning identity needs permission to create resources and assign the RBAC roles
in the target group. The public route uses Event Grid and authenticated data-plane access
to the new services during provisioning.

For an interactive user, run `azd up` and supply the object ID returned by
`az ad signed-in-user show --query id -o tsv`. For a non-interactive public installation,
the following PowerShell example uses an existing resource group and a service principal
already signed in to both CLIs. Set `ADP_ENVIRONMENT`, `ADP_RESOURCE_GROUP`, `ADP_LOCATION`,
`ADP_MODEL_LOCATION` and `ADP_PROVISIONER_OBJECT_ID` for your deployment. The object ID
belongs to the enterprise application (service principal), distinct from its client ID.
Choose `Dedicated` or `FlexConsumption` for `ADP_HOST_PLAN`.

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$subscription = az account show --query id -o tsv
$tenant = az account show --query tenantId -o tsv
azd env new $env:ADP_ENVIRONMENT --subscription $subscription --location $env:ADP_LOCATION --no-prompt
azd env set "AZURE_RESOURCE_GROUP=$env:ADP_RESOURCE_GROUP" "AZURE_TENANT_ID=$tenant" `
    "AZURE_PRINCIPAL_ID=$env:ADP_PROVISIONER_OBJECT_ID" "AZURE_PRINCIPAL_TYPE=ServicePrincipal" `
    "FUNCTION_APP_HOST_PLAN=$env:ADP_HOST_PLAN" "AOAI_LOCATION=$env:ADP_MODEL_LOCATION" `
    AZURE_NETWORK_ISOLATION=false AZURE_DEPLOY_VM=false AZURE_DEPLOY_VPN=false `
    AI_VISION_ENABLED=false AOAI_MULTI_MODAL=false HUMAN_REVIEW_ENABLED=true --no-prompt
# The template requires this secure input even for public installs without a VM.
# Its disposable value stays in the ignored, local environment configuration.
azd env config set infra.parameters.vmUserInitialPassword ([guid]::NewGuid().ToString('N') + 'aA7!') --no-prompt | Out-Null
azd up --no-prompt
```

Choose a model region with quota for the template's deployment. For authenticated
reviewers, configure [Entra roles and the application registration](docs/humanReview.md#entra-identity-and-roles).
The [review guide](docs/humanReview.md) also covers invoice rules, operator actions and
verification of released output.

#### Deployment Options
 - functionAppHostPlan 
    - Select `Dedicated` - if you want to have a dedicated VM. This gives you a dedicated VM which enables simpler troubleshooting. 
    - Select `FlexConsumption` if you want to have the function app scale based on the workload. The downsides of this is that you will not be able to SSH into your deployed code base, and troubleshooting can be a bit more difficult. Also, you may experience cold starts.
 - Network isolation (See "Network Isolated Deployment" below for more details)
    - Select `false` if you want to deploy the function app on public IPs. This means all traffic will travel over the public internet. The endpoint can still be protected with authentication. This option is simpler and enables easy troubleshooting
    - Select `true` to deploy all resources on private endpoints behind a virtual network. This means all endpoints will not be exposed to the public internet, adding an additional layer of protection. Select this if policy or security consideration requires you to deploy on private endpoints.
 - Deploy VM (See "Network Isolated Deployment" below for more details)
    - Select `false` if you are deploying on public endpoints, it is only needed when deploying on a private network.
    - Select `true` if you are deploying to private endpoints. This will enable you to access your resources behind the virtual network. If you have other means of connecting to your virtual network (e.g. peering to a connectivity Virtual Network with a P2S VPN or S2S connection), then you can proceed without the VM.

### Update the Pipeline for a customer's specific use case
This repository is intended to set up the scaffolding for an Azure OpenAI pipeline. The developer is expected to update the code in the `pipeline/activities` and `pipeline/function_app.py` to meet the customer's needs.
- `pipeline/function_app.py` - contains the standard logic for handling HTTP requests and invoking the pipeline leveraging [Azure Durable functions function chaining pattern](https://learn.microsoft.com/en-us/azure/azure-functions/durable/durable-functions-sequence?tabs=csharp). This file controls the high level orchestration logic for each step in the pipeline, while the logic for each step is contained within the `activities` directory
- `pipeline/activities` - contains each of the steps in the pipeline
  - runDocIntel.py - runs an OCR job on the blob, returns a text string with the content
  - callAiFoundry.py - retrieves prompt instructions and sends prompt instructions + text content from previous step to Azure OpenAI to generate a JSON output that extracts key content from the input blob
  - writeToBlob.py - writes the resulting JSON to blob storage to be consumed by a frontend UI or downloaded as a report

The intent is for this base use case to be updated by the developer to meet the specific customer's use case.

### Run the Pipeline
The default pipeline processes PDFs from the azure storage account bronze container by extracting their text using Azure Document Intelligence, sending the text results to Azure OpenAI along with prompt instructions to create a summary JSON. Then we write the output JSON to blob storage silver container. The system prompt and user prompt can be updated in data/prompts.yaml file, which gets uploaded to the `prompts` container in the Azure Storage account.

- Verify Function App deployment. Navigate to the function app overview page and confirm functions are present
- Update the `prompts.yaml` file in the prompts container of the storage account with your desired prompt instructions for the pipeline
- Use test_client.ipynb to test your function app endpoint
- Pipeline should take ~30 sec to execute
- Results written to silver container of the storage account
- Monitor progress of pipeline using Log Stream

## Start the function locally
Starting the function app locally helps you quickly troubleshoot issues and add custom logic.

- Linux / WSL
  - Ensure Storage accounts enable shared key access (Azure Portal > Storage Account > Configuration). May need to refresh page to ensure update was effective
  - Fetch remote settings, set up the virtual environment, and start the function app: `./scripts/startLocal.sh`
  - Check to ensure that blob connection strings are present in `pipeline/local.settings.json`
  - For quick restarts after setup, use `./scripts/startLocal.sh --skip-settings --skip-venv`

- Windows / PWSH
  - Ensure Storage accounts enable shared key access (Azure Portal > Storage Account > Configuration). May need to refresh page to ensure update was effective
  - Fetch remote settings, set up the virtual environment, and start the function app: `./scripts/startLocal.ps1`
  - Check to ensure that blob connection strings are present in `pipeline/local.settings.json`
  - For quick restarts after setup, use `./scripts/startLocal.ps1 -SkipSettings -SkipVenv`

## Network Isolated Deployment (ZTA)
Before provisioning, follow the [private deployment setup](docs/privateNetworking.md)
to select the private ingestion mode for Dedicated or Flex hosting. If creating a jump VM, pin
`VM_SOURCE_REPOSITORY` and `VM_SOURCE_COMMIT` to your published fork and current
40-character commit.
Public deployments retain the Event Grid default.

- Follow the guide's existing-private-runner flow or its new-VM ARM-first flow; the initial external runner cannot execute private data-plane hooks
- After the provisioning pipeline is complete, connect to the Test VM in your Azure Portal using the username "adp-user" and the Password you previously entered
- Open VS Code or Command Terminal
- Open the bootstrap's checkout at its pinned published commit
- Initialize the same azd environment and import the exact deployment outputs as shown in the guide; do not copy credentials or the private ARM parameter file
- Run azd deploy
    - If this fails, ensure that the variables in .azure/*/.env match your local machine's deployment

### Troubleshooting
- Leverage Log Stream to get real-time logging, which will give visibility into each step in the pipeline
- Leverage Log Analytics Workspace to run queries and see exceptions that occurred in the app
- For deployment issues, use the Development Tools SSH console to inspect the internal file system and get deployment logs
- For public deployment, consider running `azd up --debug 2>&1 | tee debug.log` (bash) or `azd up --debug 2>&1 | Tee-Object -FilePath debug.log` (pwsh) to save detailed deployment logs. For a new private VM, retain the guide's resolved ARM parameter file and separate deployment steps.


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

--------------------------------------------------------------------------------
## License

See [LICENSE](LICENSE) for the license and copyright notice.


## Validation and configuration

With Python 3.11 and Node.js available (Node runs the review-page JavaScript checks),
run `python -m pip install -r pipeline/requirements-dev.txt`, `python -m pytest -q`, and `python -m ruff check pipeline scripts`.
See [pipeline options](docs/pipelineConfiguration.md), [evaluation](docs/evaluation.md), and [dependency compatibility](docs/dependencies.md).
