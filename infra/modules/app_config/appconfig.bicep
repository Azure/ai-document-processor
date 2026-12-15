/** Inputs **/
@description('Location for all resources')
param name string

@description('MSI id for resource.')
param identityId string?

@description('Location for all resources')
param location string

@description('Resource suffix for all resources')
param resourceToken string

@description('Tags for all resources')
param tags object

@description('Keys to add to App Configuration')
param appSettings array

@description('Secret Keys to add to App Configuration')
param secureAppSettings array

@description('Whether to enable public network access. Defaults to Enabled.')
@allowed([
  'Enabled'
  'Disabled'
])
param publicNetworkAccess string = 'Enabled'

@description('Identity that seeds a private store from its private network.')
param provisioningPrincipalId string = ''
@allowed(['User', 'ServicePrincipal'])
param provisioningPrincipalType string = 'User'
param runtimePrincipalId string = ''

@description('App Configuration')
resource main 'Microsoft.AppConfiguration/configurationStores@2024-05-01' = {
  identity: {
    type: identityId == null ? 'SystemAssigned' : 'UserAssigned'
    userAssignedIdentities: identityId == null
      ? null
      : {
          '${identityId}': {}
        }
  }
  location: location
  name: name
  properties: {
    disableLocalAuth: false
    enablePurgeProtection: true
    encryption: {}
    publicNetworkAccess: publicNetworkAccess
    softDeleteRetentionInDays: 7
  }
  sku: {
    name: 'standard'
  }
  tags: tags
}

resource keyValue 'Microsoft.AppConfiguration/configurationStores/keyValues@2024-05-01' = [for (config, i) in appSettings: if (publicNetworkAccess == 'Enabled') {
  parent: main
  name: config.name
  properties: {
    contentType: ''
    tags: {}
    value: config.value
  }
}
]

resource secureKeyValue 'Microsoft.AppConfiguration/configurationStores/keyValues@2024-05-01' = [for (config, i) in secureAppSettings: if (publicNetworkAccess == 'Enabled') {
  parent: main
  name: config.name
  properties: {
    contentType: 'application/vnd.microsoft.appconfig.keyvaultref+json;charset=utf-8'
    tags: {}
    value: config.value
  }
}
]

var roles = loadJsonContent('../../roles.json')
var ownerRole = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.integration.appConfigurationDataOwner)
resource seedAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (publicNetworkAccess == 'Disabled' && !empty(provisioningPrincipalId)) {
  name: guid(main.id, provisioningPrincipalId, ownerRole)
  scope: main
  properties: {
    roleDefinitionId: ownerRole
    principalId: provisioningPrincipalId
    principalType: provisioningPrincipalType
  }
}

var readerRole = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.integration.appConfigurationDataReader)
resource runtimeAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (publicNetworkAccess == 'Disabled' && !empty(runtimePrincipalId)) {
  name: guid(main.id, runtimePrincipalId, readerRole)
  scope: main
  properties: {
    roleDefinitionId: readerRole
    principalId: runtimePrincipalId
    principalType: 'ServicePrincipal'
  }
}

// Ordinary settings and Key Vault reference URIs only; never resolved secret values.
// The private-network provisioner reads this deployment output without logging it.
var ordinarySeedSettings = [for config in appSettings: {
  key: config.name
  value: string(config.value)
  contentType: ''
}]
var referenceSeedSettings = [for config in secureAppSettings: {
  key: config.name
  value: config.value
  contentType: 'application/vnd.microsoft.appconfig.keyvaultref+json;charset=utf-8'
}]
output privateSeed object = publicNetworkAccess == 'Disabled' ? {
  endpoint: main.properties.endpoint
  resourceId: main.id
  tenantId: subscription().tenantId
  provisioningPrincipalId: provisioningPrincipalId
  settings: concat(ordinarySeedSettings, referenceSeedSettings)
} : {}

@description('App Configuration resource Id')
output id string = main.id
@description('App Configuration resource Name')
output name string = main.name
@description('App Configuration resource EndPoint')
output endpoint string = main.properties.endpoint
