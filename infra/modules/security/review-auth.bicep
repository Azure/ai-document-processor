@description('Existing function app. Authentication is configured separately from application settings.')
param functionAppName string
param clientId string
@description('Optional caller application (client) IDs for the App Service authentication policy.')
param allowedClientIds string[] = []
param tenantId string = subscription().tenantId
@description('Leave empty for bearer-token-only callers; browser sign-in needs a secret setting.')
param clientSecretSettingName string = ''

resource app 'Microsoft.Web/sites@2024-04-01' existing = {
  name: functionAppName
}

resource auth 'Microsoft.Web/sites/config@2024-04-01' = {
  parent: app
  name: 'authsettingsV2'
  properties: {
    platform: {
      enabled: true
      runtimeVersion: '~1'
    }
    globalValidation: {
      requireAuthentication: false
      unauthenticatedClientAction: 'AllowAnonymous'
    }
    httpSettings: {
      requireHttps: true
    }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          clientId: clientId
          openIdIssuer: 'https://login.microsoftonline.com/${tenantId}/v2.0'
          clientSecretSettingName: empty(clientSecretSettingName) ? null : clientSecretSettingName
        }
        validation: {
          allowedAudiences: [clientId, 'api://${clientId}']
          ...(!empty(allowedClientIds) ? {
            defaultAuthorizationPolicy: {
              allowedApplications: allowedClientIds
            }
          } : {})
        }
      }
    }
    login: {
      tokenStore: {
        enabled: true
      }
    }
  }
}
