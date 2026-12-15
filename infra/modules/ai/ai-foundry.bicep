// The Foundry pattern module ties public access to creation of its own private
// endpoint. Keep the same account module and project defaults, but let the caller
// disable public access while creating the endpoint in a subsequent deployment.
import { foundryConfigurationType } from 'br/public:avm/ptn/ai-ml/ai-foundry:0.6.0'
import { deploymentType } from 'br/public:avm/res/cognitive-services/account:0.13.2'

param baseName string
param aiFoundryConfiguration foundryConfigurationType
param aiModelDeployments deploymentType[] = []
@allowed(['Enabled', 'Disabled'])
param publicNetworkAccess string = 'Enabled'
@description('Hosts the account may reach. Outbound access stays restricted to this list; batch transcription reads audio from these hosts.')
param allowedFqdnList string[] = []

var accountName = aiFoundryConfiguration.accountName!
var location = aiFoundryConfiguration.?location ?? resourceGroup().location
var baseUniqueName = substring(uniqueString(subscription().id, resourceGroup().name, baseName), 0, 5)
var resourcesName = toLower(trim(replace(replace(replace(replace(replace(replace('${baseName}${baseUniqueName}', '-', ''), '_', ''), '.', ''), '/', ''), ' ', ''), '*', '')))
var projectName = aiFoundryConfiguration.?project.?name ?? 'proj-${resourcesName}'

module account 'br/public:avm/res/cognitive-services/account:0.13.2' = {
  name: take('avm.res.cognitive-services.account.${accountName}', 64)
  params: {
    name: accountName
    location: location
    kind: 'AIServices'
    sku: aiFoundryConfiguration.?sku ?? 'S0'
    allowProjectManagement: aiFoundryConfiguration.?allowProjectManagement ?? true
    managedIdentities: { systemAssigned: true }
    deployments: aiModelDeployments
    customSubDomainName: accountName
    disableLocalAuth: aiFoundryConfiguration.?disableLocalAuth ?? true
    publicNetworkAccess: publicNetworkAccess
    restrictOutboundNetworkAccess: true
    allowedFqdnList: allowedFqdnList
    networkAcls: {
      defaultAction: 'Allow'
      bypass: 'AzureServices'
    }
    privateEndpoints: []
    roleAssignments: aiFoundryConfiguration.?roleAssignments
  }
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2025-07-01-preview' = {
  name: '${accountName}/${projectName}'
  location: location
  tags: {}
  identity: { type: 'SystemAssigned' }
  properties: {
    displayName: aiFoundryConfiguration.?project.?displayName ?? '${baseName} Default Project'
    description: aiFoundryConfiguration.?project.?desc ?? 'This is the default project for AI Foundry.'
  }
  dependsOn: [account]
}

output aiServicesName string = account.outputs.name
output aiProjectName string = projectName
output principalId string = account.outputs.systemAssignedMIPrincipalId!
