# AI Document Processor (ADP) - Official Deployment Guide

> This guide describes deployment options, environment variables and infrastructure.
> For the step-by-step public installation see the [README](../README.md#deployment-instructions);
> for private endpoints see [private networking](privateNetworking.md); for human review see
> [human review](humanReview.md); for day-to-day operation see [operations](operations.md).

---

## Table of Contents

1. [Overview](#overview)
2. [Architecture](#architecture)
3. [Key Components](#key-components)
4. [Deployment Options](#deployment-options)
5. [Quick Start Deployment](#quick-start-deployment)
6. [Infrastructure Details](#infrastructure-details)
7. [Pipeline Activities](#pipeline-activities)
8. [Configuration System](#configuration-system)
9. [Event Grid Integration](#event-grid-integration)
10. [Multi-Modal & Audio Support](#multi-modal--audio-support)
11. [Local Development](#local-development)
12. [Troubleshooting](#troubleshooting)
13. [Recent Changes & Improvements](#recent-changes--improvements)

---

## Overview

The AI Document Processor (ADP) is an Azure-based accelerator that automates document and file processing using Large Language Models (LLMs). The solution uses **Azure Durable Functions** with the function chaining pattern to orchestrate a multi-step pipeline that:

1. Ingests documents (PDF, Word, audio, images) from blob storage
2. Extracts content using Azure Document Intelligence or Speech-to-Text
3. Processes content with Azure OpenAI (via AI Foundry)
4. Writes structured output (JSON) to blob storage

Audio transcription does not currently work in the deployed configuration; see
[audio processing](#audio-processing).

### Business Value

- **Developer Foundation** - Scaffolding for custom document processing workflows
- **Automated Infrastructure** - Bicep templates provision all Azure resources
- **RBAC Configuration** - Managed identities with proper role assignments out-of-the-box
- **Dual Hosting Options** - Dedicated App Service or Flex Consumption plans

---

## Architecture

### Azure Resources Provisioned

| Resource | Purpose |
|----------|---------|
| **Azure Function App** | Hosts the Durable Functions processing pipeline |
| **Azure AI Foundry** | Provides the Azure OpenAI model deployment (gpt-5-mini, GlobalStandard) |
| **Azure AI Services** | Document Intelligence and Speech-to-Text capabilities |
| **Azure Storage Account (Data)** | `bronze` input, `silver` model output, `gold` released output, `prompts` prompt and review-rule files |
| **Azure Storage Account (Func)** | Function App deployment and runtime storage |
| **Azure App Configuration** | Centralized configuration management |
| **Azure Key Vault** | Secrets management |
| **Azure Cosmos DB** | Conversation history, prompts and human review records |
| **Application Insights** | Monitoring and logging |
| **Event Grid System Topic** | Blob trigger events for document processing (public installations) |

### Network Isolation (Optional)

When `networkIsolation=true`:
- All resources deploy with Private Endpoints
- Virtual Network with subnets for AI, App Services, Database
- Private DNS Zones for all services
- Optional VPN Gateway and Bastion Host for access

---

## Key Components

### Function App Structure (`pipeline/`)

```
pipeline/
├── function_app.py          # Triggers, the HTTP start route and the orchestrator
├── review_api.py            # Review API routes and the optional review page
├── review_page.html         # Optional review page
├── health.py                # GET /api/health
├── maintenance.py           # Optional daily Durable history cleanup
├── configuration/
│   └── configuration.py     # Azure App Configuration integration
├── activities/
│   ├── callAiFoundry.py     # Standard AOAI text processing
│   ├── callFoundryMultiModal.py  # Multi-modal PDF/image processing
│   ├── runDocIntel.py       # Document Intelligence OCR
│   ├── speechToText.py      # Audio transcription
│   ├── writeToBlob.py       # Output to blob storage
│   ├── evaluateReview.py    # Apply review rules
│   ├── updateReview.py      # Save the review record
│   ├── releaseReview.py     # Release output to gold
│   └── notifyReview.py      # Send review notifications
└── pipelineUtils/           # Blob, Cosmos, OpenAI, prompt and review helpers
```

### Trigger Types

1. **Blob trigger** (`start_orchestrator_on_blob`)
   - Triggers on new blobs in the `bronze` container
   - Source set by `BLOB_TRIGGER_SOURCE`: `EventGrid` (default, public installations) or
     `LogsAndContainerScan` (private Dedicated)
2. **Private Flex timer** (`scan_private_bronze`)
   - Used instead of the blob trigger when `BLOB_TRIGGER_SOURCE=PrivateTimerScan` (private Flex Consumption)
   - Lists `bronze` once a minute over the storage private endpoint
3. **HTTP start** (`POST /api/client`)
   - Starts the pipeline for a blob already in `bronze`; body `{"name": "<blob name>"}`
   - Returns 202 with the instance ID; 404 with a JSON `error` when no such blob is
     in `bronze`; 400 with a JSON `error` when the body is not a JSON object with a
     non-empty `name`
   - Useful for testing and external integrations
4. **Review API** (`/api/reviews...`, `/api/review`) and **health** (`GET /api/health`);
   see [human review](humanReview.md) and [operations](operations.md)
5. **History cleanup timer** (`cleanupHistory`), daily at 03:00 UTC when `HISTORY_RETENTION_DAYS` is above 0

---

## Deployment Options

### Hosting Plan Selection

| Parameter | `Dedicated` | `FlexConsumption` |
|-----------|-------------|-------------------|
| **VM Type** | Dedicated App Service Plan | Serverless |
| **Scaling** | Manual or Auto-scale rules | Automatic 0-100 instances |
| **Cold Starts** | None (Always On) | Possible |
| **SSH Access** | Available | Not available |
| **Debugging** | Easier | More difficult |
| **SKU Options** | `FUNCTION_APP_SKU`: B1, B2, S1, S2 (default), S3, P1v2, P2v2, P3v2 | FC1 (fixed) |

For Dedicated, set the plan size before provisioning, or change it later and
provision again:

```bash
azd env set FUNCTION_APP_SKU P1v2
azd provision
```

Leaving `FUNCTION_APP_SKU` unset or empty deploys `S2`. Flex Consumption ignores it. The template also accepts `FC1`, the Flex Consumption plan, but not with Dedicated hosting: the preprovision hook refuses `FC1` with `Dedicated`, and in the ARM-first flow you must not combine them.

Dedicated templates enable Always On. The predeploy, postprovision and postdeploy
checks read the actual hosting plan and require the live setting to be `true`
before continuing. They fail without changing it when it is disabled or unreadable.
Flex Consumption does not require this Dedicated setting.

Organizational automation can change the setting after deployment. If automatic
blob processing or timers stop after idle time, or evaluation acknowledges uploads
but never receives outputs, inspect the live configuration and Activity Log:

```bash
az functionapp config show --resource-group <RESOURCE_GROUP> --name <FUNCTION_APP> --query alwaysOn
```

Confirm the Dedicated hosting plan, identify the writer with the platform owner,
and resolve the automation or policy that changes the setting before an authorized
configuration repair. Re-run the preflight with the selected azd environment:
`azd hooks run predeploy`. A successful run after a manual repair
does not prove that a fresh deployment preserves the setting. See Microsoft's
[Dedicated hosting guidance](https://learn.microsoft.com/azure/azure-functions/dedicated-plan#always-on).

### Network Isolation

| Parameter | `false` | `true` |
|-----------|---------|--------|
| **Endpoints** | Public | Private only |
| **Security** | Auth-protected | VNet + Auth |
| **Complexity** | Simple | More complex |
| **VM Required** | No | Recommended |

A private installation must provision from a machine inside the virtual network.
Follow [private networking](privateNetworking.md) instead of the Quick Start below.

---

## Quick Start Deployment

### Prerequisites

- Azure CLI (`az`)
- Azure Developer CLI (`azd`)
- Python 3.11+
- Azure Functions Core Tools

### Deployment Steps

This Quick Start is for public endpoints only. For private endpoints
(`AZURE_NETWORK_ISOLATION=true`), do not use it: follow
[Automatic ingestion with private endpoints](privateNetworking.md); the first
provision must run from a machine inside the virtual network.

```bash
# 1. Sign in to the intended tenant and subscription
az login --tenant <tenant-id>
az account set --subscription <subscription-id>
azd auth login --tenant-id <tenant-id>

# 2. Create the environment and pre-configure values to avoid interactive prompts
azd env new <environment-name>
azd env set AZURE_TENANT_ID <tenant-id>          # read by the deployment hooks
azd env set AZURE_NETWORK_ISOLATION false
azd env set AZURE_DEPLOY_VM false
azd env set FUNCTION_APP_HOST_PLAN FlexConsumption   # or Dedicated; required
azd env set AOAI_LOCATION "eastus2"             # Defaults to deployment region if not set
azd env set HUMAN_REVIEW_ENABLED false          # set true to enable human review; see humanReview.md

# 3. Deploy infrastructure and code
azd up

# 4. When prompted (if not pre-configured), provide:
#    - Subscription, Azure region and resource group
#    - Hosting plan, network isolation and VM deployment
#    - VM password (required by the template even without a VM)
```

azd fills `AZURE_PRINCIPAL_ID` from the signed-in account. To run without prompts,
also set the VM password with
`azd env config set infra.parameters.vmUserInitialPassword "<value>"` and use
`azd up --no-prompt`; the [README](../README.md#deployment-instructions) has a
complete non-interactive example.

### Environment Variables Reference

All parameters can be set via `azd env set <VAR> <VALUE>` before running `azd up` or `azd provision` to avoid interactive prompts.

For a service-principal or managed-identity deployment, set
`AZURE_PRINCIPAL_TYPE=ServicePrincipal`; the default is `User`. Supply the
principal's object ID as `AZURE_PRINCIPAL_ID`, not its application/client ID.
Direct Bicep callers can set `principalType` and, when assigning a different
`userPrincipalId`, its matching `userPrincipalType`. This changes the identity
type on existing role assignments without changing their names, scopes or roles.

| Variable | Default | Description |
|----------|---------|-------------|
| `AZURE_LOCATION` | *(prompted)* | Azure region for all resources (e.g., `eastus2`) |
| `AOAI_LOCATION` | Same as `AZURE_LOCATION` | AI Foundry/OpenAI region. If not set, defaults to the same region as `AZURE_LOCATION`. Use short names (e.g., `eastus2`, `westeurope`) |
| `AZURE_NETWORK_ISOLATION` | `false` | Enable VNet isolation with private endpoints |
| `AZURE_DEPLOY_VM` | `false` | Deploy a Windows VM for accessing network-isolated resources via Bastion |
| `AZURE_DEPLOY_VPN` | `false` | Deploy a VPN Gateway for on-premises connectivity |
| `AZURE_VM_SIZE` | `Standard_D8s_v5` | VM SKU for the test VM (e.g., `Standard_D4s_v5`, `Standard_D2s_v3`) |
| `AZURE_VM_ANTIMALWARE` | `true` | Install Microsoft AntiMalware extension on the VM. **Set to `false`** in network-isolated VNets without outbound internet access to prevent deployment failures |
| `VM_SOURCE_REPOSITORY` | `Azure/ai-document-processor` | GitHub owner/repository containing the VM installer and release source |
| `VM_SOURCE_COMMIT` | *(required for VM deployment)* | Published full 40-character Git commit; the VM downloads its installer and checks out this same commit |
| `AZURE_TENANT_ID` | *(none)* | Tenant of the deployment. The deployment hooks require it in the azd environment |
| `FUNCTION_APP_HOST_PLAN` | *(required; prompted if unset)* | `FlexConsumption` (serverless, uses Container Apps quota) or `Dedicated` (uses App Service Plan VM quota). With `--no-prompt` it must be set |
| `FUNCTION_APP_SKU` | `S2` | Dedicated App Service plan size: `B1`, `B2`, `S1`, `S2`, `S3`, `P1v2`, `P2v2` or `P3v2`. Ignored by Flex Consumption |
| `BLOB_TRIGGER_SOURCE` | `EventGrid` | `EventGrid` for public installations; `LogsAndContainerScan` (Dedicated) or `PrivateTimerScan` (Flex Consumption) with network isolation. See [private networking](privateNetworking.md) |
| `OPENAI_DEPLOYMENT_CAPACITY` | `100` | Capacity of the `gpt-5-mini` GlobalStandard deployment. Lower it to match regional quota |
| `HUMAN_REVIEW_ENABLED` | `false` | Turn on the human review step. See [human review](humanReview.md) for its other settings |
| `COSMOS_ANALYTICAL_STORAGE` | `false` | Keep Cosmos DB analytical storage on an existing account that was created with it. Leave `false` for new installations; Azure rejects enabling it when an account is created |

### Post-Deployment

The VM bootstrap selects its assigned managed identity explicitly and verifies
the tenant, client and principal IDs. That identity receives Reader on the
deployment resource group, Website Contributor on its Function app, Storage Blob
Data Contributor on the data storage account and App Configuration Data Owner on
the App Configuration store. These support the private hooks and `azd deploy`, not
infrastructure changes. Bootstrap commands have bounded timeouts and do not reboot the VM from
inside the Custom Script Extension. Inspect the extension output before a
separate restart if the installed tools require one. `infra/install.ps1` checks
Azure VM metadata and must not be run on a developer workstation.

The `azd up` command runs these hooks automatically (see `azure.yaml`):
1. **preprovision** - Checks that the hosting plan, network isolation and `BLOB_TRIGGER_SOURCE` form a supported combination
2. **postprovision** - Checks the live hosting plan (and Always On for Dedicated), seeds a private App Configuration store, and uploads `data/prompts.yaml` and `data/review.yaml` to the `prompts` container when they are missing
3. **predeploy** - Repeats the hosting and ingestion checks
4. **postdeploy** - Stamps `BUILD_COMMIT` on the app, creates or verifies the Event Grid subscription (public installations), and runs the evaluation when `EVAL_ON_DEPLOY=true`

The hooks run Python; install their prerequisites as described in
[evaluation](evaluation.md#check-every-deployment). To re-run one by hand, use
`azd hooks run <hook name>`. azd prints the postdeploy hook's output, but shows
the other hooks' output only when they fail. To confirm the postprovision uploads,
list the `prompts` container
(`az storage blob list --auth-mode login --account-name <data storage account> --container-name prompts --query "[].name" -o tsv`);
it should contain `prompts.yaml` and `review.yaml`. The deployment time azd reports
covers the code deployment only; the evaluation that the postdeploy hook runs
afterwards (when `EVAL_ON_DEPLOY=true`) adds its own time.

---

## Infrastructure Details

### AI Foundry Integration

The template deploys AI Foundry through `infra/modules/ai/ai-foundry.bicep`, a
local module built on the Azure Verified Module (AVM) cognitive-services account
module. It lets the template disable public access on private installations while
the private endpoint is created separately:

```bicep
module aiFoundry './modules/ai/ai-foundry.bicep' = {
  params: {
    baseName: aiFoundryBaseName  // max 12 chars
    publicNetworkAccess: _networkIsolation ? 'Disabled' : 'Enabled'
    aiFoundryConfiguration: {
      accountName: aiFoundryName
      location: _aoaiLocation  // resolves to AOAI_LOCATION if set, else falls back to location
      disableLocalAuth: false
    }
    aiModelDeployments: [
      {
        name: 'gpt-5-mini'
        model: { format: 'OpenAI', name: 'gpt-5-mini', version: '2025-08-07' }
        sku: { name: 'GlobalStandard', capacity: openaiDeploymentCapacity }  // OPENAI_DEPLOYMENT_CAPACITY, default 100
      }
    ]
  }
}
```

### Function App Configuration

The Function App uses **User-Assigned Managed Identity** for all Azure service authentication:

```bicep
var commonAppSettings = {
  AZURE_TENANT_ID: subscription().tenantId
  AZURE_CLIENT_ID: uaiFrontendMsi.outputs.clientId
  APP_CONFIGURATION_URI: 'https://${appConfigName}.azconfig.io'
  AzureWebJobsStorage__credential: 'managedidentity'
  AzureWebJobsStorage__clientId: uaiFrontendMsi.outputs.clientId
  DataStorage__credential: 'managedidentity'
  DataStorage__clientId: uaiFrontendMsi.outputs.clientId
}
```

### Storage Accounts

Two storage accounts are provisioned:

1. **Data Storage** (`st{suffix}data`)
   - `bronze` - Input documents
   - `silver` - Model output
   - `gold` - Output released by human review (rule release or a person's approval)
   - `prompts` - Prompt and review-rule files

2. **Function Storage** (`st{suffix}func`)
   - `app-package` - Deployed function code
   - Function runtime tables and queues

---

## Pipeline Activities

### Document Processing Flow

```
Bronze Container (Input)
         │
         ▼
┌─────────────────────────────────────┐
│   File Type Detection               │
│   (PDF, DOCX, PNG, MP3, WAV, etc.) │
└─────────────────────────────────────┘
         │
         ├─── Document ───▶ runDocIntel.py (OCR)
         │                       │
         ├─── Audio ──────▶ speechToText.py (Transcription)
         │                       │
         └─── Multi-Modal ─▶ callFoundryMultiModal.py (Vision API)
                                 │
                                 ▼
                    ┌─────────────────────┐
                    │  callAiFoundry.py   │
                    │  (LLM Processing)   │
                    └─────────────────────┘
                                 │
                                 ▼
                    ┌─────────────────────┐
                    │   writeToBlob.py    │
                    │  (Silver Container) │
                    └─────────────────────┘
```

### Supported File Types

| Category | Extensions |
|----------|------------|
| **Documents** | PDF, DOCX, DOC, XLSX, PPTX, JPG, JPEG, PNG, TIFF, BMP |
| **Audio** | WAV, MP3, OPUS, OGG, FLAC, WMA, AAC, WEBM |

---

## Configuration System

### Azure App Configuration

All runtime configuration is centralized in Azure App Configuration:

```python
from configuration import Configuration

config = Configuration()

# Retrieve values (with Key Vault secret resolution)
openai_endpoint = config.get_value("OPENAI_API_BASE")
openai_model = config.get_value("OPENAI_MODEL")
```

### Configuration Priority

1. Environment variables (when `allow_environment_variables=true`)
2. Azure App Configuration values
3. Key Vault secrets (automatically resolved)

### Key Configuration Values

| Key | Description |
|-----|-------------|
| `OPENAI_API_BASE` | AI Foundry/OpenAI endpoint URL |
| `OPENAI_MODEL` | Model name (e.g., gpt-5-mini) |
| `OPENAI_API_VERSION` | API version; provisioning sets `2024-10-21` |
| `DATA_STORAGE_ENDPOINT` | Blob storage endpoint |
| `DATA_STORAGE_ACCOUNT_NAME` | Data storage account name |
| `AI_SERVICES_ENDPOINT` | Document Intelligence / Speech endpoint |
| `COSMOS_DB_URI` | Cosmos DB endpoint URL |
| `COSMOS_DB_DATABASE_NAME` | Cosmos DB database name |
| `COSMOS_DB_CONVERSATION_HISTORY_CONTAINER` | Container for conversation history |
| `FINAL_OUTPUT_CONTAINER` | Output container name (default: silver) |
| `PROMPT_FILE` | Prompt configuration filename (prompts.yaml) |
| `AOAI_MULTI_MODAL` | Enable multi-modal processing (true/false) |

Human review settings are listed in [human review](humanReview.md#settings-reference).

---

## Event Grid Integration

### Architecture

The solution uses a **System Topic** pattern for EventGrid, which is more reliable than direct storage event subscriptions:

1. **Bicep creates** the System Topic on the storage account
2. **postDeploy script** creates the Event Subscription after function deployment
3. **Webhook endpoint** uses the `blobs_extension` system key

### Why System Topic Pattern?

- Pre-created topic ensures reliable event routing
- Better webhook validation timeout handling
- Follows Microsoft's official quickstart pattern

### Event Subscription Details

```
Endpoint: https://{functionAppName}.azurewebsites.net/runtime/webhooks/blobs
  ?functionName=Host.Functions.start_orchestrator_on_blob
  &code={blobs_extension_key}

Filter: /blobServices/default/containers/bronze/
Events: Microsoft.Storage.BlobCreated
```

---

## Multi-Modal & Audio Support

### Multi-Modal Processing

Enable multi-modal processing (PDF images + vision API):

```yaml
# Set in Azure App Configuration or environment
AOAI_MULTI_MODAL: "true"
```

When enabled, PDFs are converted to images page-by-page and sent to the vision-capable model.

### Audio Processing

**Known limitation:** audio transcription does not currently work in the deployed
configuration. The AI Services account is deployed with outbound network access
restricted (the default of the Azure Verified Module the template uses) and no
allowed destinations, so the Speech service cannot fetch the audio file from
storage. The step fails with
`Speech submission failed: HTTP 403 Forbidden: No permission to access this outbound connection.`
and the document ends as a failed step. This predates the human review changes.
See [troubleshooting](troubleShootingGuide.md#audio-files-fail-with-no-permission-to-access-this-outbound-connection).

Audio files are automatically detected and routed to Azure AI Services Speech-to-Text:

```python
# Automatic based on file extension
audio_extensions = ['wav', 'mp3', 'opus', 'ogg', 'flac', 'wma', 'aac', 'webm']
```

---

## Local Development

### Setup

1. **Fetch remote settings and start the function app:**
   ```powershell
   ./scripts/startLocal.ps1
   ```

2. **Verify `local.settings.json`** contains required connection strings

3. **For quick restarts after setup, skip settings and dependency setup:**
   ```powershell
   ./scripts/startLocal.ps1 -SkipSettings -SkipVenv
   ```

### Local Settings Requirements

```json
{
  "IsEncrypted": false,
  "Values": {
    "AzureWebJobsStorage": "...",
    "FUNCTIONS_WORKER_RUNTIME": "python",
    "AZURE_FUNCTIONS_ENVIRONMENT": "Development",
    "APP_CONFIGURATION_URI": "https://{appconfig}.azconfig.io",
    "DataStorage": "..."
  }
}
```

### Testing

Use `test_client.ipynb` to start the pipeline over `POST /api/client` locally or against the deployed app.

---

## Troubleshooting

#### EventGrid Subscription Creation Fails

**Symptom:** the postdeploy hook fails to create the subscription

**Solutions:**
1. Wait 2-3 minutes after deployment for function to initialize
2. Re-run the hook: `azd hooks run postdeploy`
3. Check function app is running: Azure Portal > Function App > Functions
4. If the hook reports another pipeline listener, follow
   [troubleshooting](troubleShootingGuide.md)

#### Function Cold Start Timeout

**Symptom:** Webhook validation timeout during EventGrid subscription

**Solution:** Re-run `azd hooks run postdeploy` once the app has started, or use the Dedicated hosting plan.

#### Missing blobs_extension Key

**Symptom:** Cannot retrieve system key from function app

**Solutions:**
1. Ensure function code is deployed (`azd deploy`)
2. Verify blob trigger function exists in portal
3. Check function app logs for initialization errors

#### Authentication Errors

**Symptom:** 401/403 errors accessing Azure services

**Solutions:**
1. Verify managed identity role assignments in Azure Portal
2. Check App Configuration connection
3. For local dev: Ensure Azure CLI is logged in (`az login`)

### Diagnostic Commands

```powershell
# Check function app status
az functionapp show -n $functionAppName -g $resourceGroup --query state

# List functions
az functionapp function list -n $functionAppName -g $resourceGroup

# View system keys
az functionapp keys list -n $functionAppName -g $resourceGroup

# Check Event Grid subscription
az eventgrid system-topic event-subscription list -g $resourceGroup --system-topic-name $topicName
```

---

## Local Quota & SKU Diagnostic Scripts

The `commandUtils/quota/` directory contains helper scripts for diagnosing Azure quota and VM SKU availability issues before deploying.

The scripts run under Bash on Linux and macOS and under Git Bash on Windows. Git
Bash rewrites arguments that begin with `/`, which breaks `/subscriptions/...`
scopes; the scripts turn this off for their own commands. When you run one of the
`az quota` commands they print yourself in Git Bash, prefix it with
`MSYS_NO_PATHCONV=1`.

### `check-asp-quota.sh` — App Service Plan Quota Check

Validates which App Service Plan SKUs are available on your subscription using the Azure Quota API (`az quota`).

**Prerequisites:**
```bash
az extension add --name quota
az provider register --namespace Microsoft.Quota
```

**Usage:**
```bash
./commandUtils/quota/check-asp-quota.sh                          # Current subscription + eastus2
./commandUtils/quota/check-asp-quota.sh -l westus2               # Specify location
./commandUtils/quota/check-asp-quota.sh -s <subscription-id>     # Specify subscription
./commandUtils/quota/check-asp-quota.sh -l eastus2 -s <sub-id>   # Both
```

**When to use:** If you receive an `InternalSubscriptionIsOverQuotaForSku` error when deploying a Dedicated App Service Plan, run this script to see which App Service SKUs have available quota in a given region before retrying.

---

### `check-vm-quota.sh` — VM SKU Family Quota Check

Validates which VM SKU families are available on your subscription using the Azure Quota API.

**Prerequisites:**
```bash
az extension add --name quota
az provider register --namespace Microsoft.Quota
```

**Usage:**
```bash
./commandUtils/quota/check-vm-quota.sh                          # Current subscription + eastus2
./commandUtils/quota/check-vm-quota.sh -l westus2               # Specify location
./commandUtils/quota/check-vm-quota.sh -s <subscription-id>     # Specify subscription
./commandUtils/quota/check-vm-quota.sh -l eastus2 -s <sub-id>   # Both
```

**When to use:** Run before deploying the jumpbox VM (`AZURE_DEPLOY_VM=true`) to verify that the selected `AZURE_VM_SIZE` family has quota in the target region.

---

### `find-vm-sku.sh` — Find Available VM SKU

Finds an available VM SKU in a given Azure region based on filters (vCPU count, architecture, encryption-at-host, etc.). Replicates the behavior of the Terraform `Azure/avm-utl-sku-finder/azapi` module.

**Prerequisites:** Azure CLI (`az`) authenticated + `jq >= 1.6`

**Usage:**
```bash
./commandUtils/quota/find-vm-sku.sh --location <region> [options]

Options:
  --location <region>             Azure region (required). E.g. eastus2
  --min-vcpus <n>                 Minimum vCPU count (default: 1)
  --max-vcpus <n>                 Maximum vCPU count (default: 999)
  --arch <x64|Arm64>              CPU architecture (default: x64)
  --encryption-at-host <true|false>
  --accelerated-networking <true|false>
  --name-pattern <regex>          Regex applied to SKU name (e.g. "Standard_D[0-9]+s_v[34]$")
  --exclude-zone-restrictions     Only return SKUs with no zone restrictions
  --all                           Print all matching SKUs with details
```

**Examples:**
```bash
# Find a secure 2-vCPU SKU (equivalent to Terraform vm_sku module):
./commandUtils/quota/find-vm-sku.sh \
  --location eastus2 \
  --min-vcpus 2 --max-vcpus 2 \
  --encryption-at-host true \
  --accelerated-networking true

# Find and set the VM size environment variable:
VM_SKU=$(./commandUtils/quota/find-vm-sku.sh --location eastus2 --min-vcpus 2 --max-vcpus 2)
azd env set AZURE_VM_SIZE "$VM_SKU"
```

**Exit codes:** `0` — at least one match found | `1` — no match found

**When to use:** When the default `Standard_D8s_v5` is not available in your region, use this script to find an alternative SKU with the required capabilities, then set it via `azd env set AZURE_VM_SIZE <result>`.

---

## Recent Changes & Improvements

### Infrastructure Fixes & Enhancements (April 2025)

1. **AI Foundry PE Race Condition Fix**
   - Moved private endpoint creation out of the AVM module into a dedicated `aiFoundryPe` module
   - Added `dependsOn: [aiFoundry]` to prevent `AccountProvisioningStateInvalid` errors
   - Extended `private-endpoint.bicep` to support multiple DNS zones via new `dnsZoneIds` array parameter

2. **FlexConsumption Subnet Delegation Fix**
   - VNet module now conditionally sets `Microsoft.App/environments` delegation for FlexConsumption
   - Falls back to `Microsoft.Web/serverFarms` for Dedicated plans
   - Added `functionAppHostPlan` parameter to the VNet module

3. **aoaiLocation Simplified**
   - Removed the hardcoded `@allowed` list (was causing format mismatch between `eastus2` and `East US 2`)
   - Parameter accepts empty string; resolved via `var _aoaiLocation = !empty(aoaiLocation) ? aoaiLocation : location`
   - When `AOAI_LOCATION` is set: uses that value; when not set: azd passes `""` and Bicep falls back to `location`
   - This ensures the default always works correctly regardless of whether the env var is present

4. **VM Size Configurable via Environment Variable**
   - Added `AZURE_VM_SIZE` env var mapped to `vmSize` parameter
   - Wired through `main.parameters.json`, `deploy.sh`, and `deploy.ps1`
   - Default: `Standard_D8s_v5`

5. **VM AntiMalware Extension Toggle**
   - New `vmAntiMalware` parameter (default: `true`) with `AZURE_VM_ANTIMALWARE` env var
   - Set to `false` for network-isolated environments without outbound internet to prevent `VMAgentStatusCommunicationError`

### Infrastructure (Bicep) — Original

1. **AI Foundry Migration**
   - Migrated from standalone Azure OpenAI to AI Foundry AVM pattern
   - Uses `br/public:avm/ptn/ai-ml/ai-foundry:0.6.0`
   - `includeAssociatedResources: false` to use existing resources

2. **Function Storage AVM**
   - Migrated to `br/public:avm/res/storage/storage-account:0.25.0`
   - Disabled shared key access (`allowSharedKeyAccess: false`)
   - Managed identity authentication only

3. **Event Grid System Topic**
   - System topic created in Bicep for reliability
   - Event subscription created in postDeploy script
   - Outputs `BRONZE_SYSTEM_TOPIC_NAME` for script consumption

4. **Hosting Plan Flexibility**
   - Supports both `Dedicated` and `FlexConsumption`
   - Automatic app settings based on plan type
   - SKU validation by plan type

### Pipeline Code

1. **Multi-Modal Support**
   - Added `callFoundryMultiModal.py` for PDF vision processing
   - PDF pages converted to base64 images using PyMuPDF

2. **Audio Processing**
   - Added `speechToText.py` for audio transcription
   - Uses Azure AI Services batch transcription API

3. **Configuration Module**
   - Centralized configuration via Azure App Configuration
   - Automatic Key Vault secret resolution
   - Environment-aware credential selection

4. **Improved Blob Trigger**
   - Uses EventGrid source for reliable triggering
   - Structured `BlobMetadata` class for consistent data passing

### Scripts

1. **postDeploy.ps1/sh**
   - Run `scripts/deployHooks.py deploy`: stamp `BUILD_COMMIT`, create or verify the Event Grid subscription, optionally evaluate
   - Idempotent - an existing subscription to this app is kept

2. **startLocal.ps1/sh**
   - Downloads function app settings for local development
   - Automatically formats `local.settings.json`
   - Sets up the Python virtual environment and starts the Functions host

---

## Additional Resources

- [Azure Durable Functions Documentation](https://docs.microsoft.com/en-us/azure/azure-functions/durable/)
- [Azure AI Foundry Documentation](https://learn.microsoft.com/en-us/azure/ai-studio/)
- [Event Grid Blob Storage Events](https://docs.microsoft.com/en-us/azure/event-grid/event-schema-blob-storage)
- [Azure Verified Modules (AVM)](https://aka.ms/avm)

