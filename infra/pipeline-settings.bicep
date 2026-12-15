@description('Existing function app in this resource group.')
param functionAppName string
param multiModal bool = false
param aiVisionEnabled bool = false
param logContent bool = false
param outputKeepFolders bool = false
param buildCommit string
param openaiApiVersion string = '2024-10-21'
@secure()
@description('Current settings supplied by configurePipeline.py to avoid a self-reference.')
param currentSettings object

resource functionApp 'Microsoft.Web/sites@2024-04-01' existing = {
  name: functionAppName
}

// Preserve runtime, identity and storage settings when changing pipeline options.
resource settings 'Microsoft.Web/sites/config@2024-04-01' = {
  parent: functionApp
  name: 'appsettings'
  properties: union(currentSettings, {
    AOAI_MULTI_MODAL: string(multiModal)
    AI_VISION_ENABLED: string(aiVisionEnabled)
    LOG_CONTENT: string(logContent)
    OUTPUT_KEEP_FOLDERS: string(outputKeepFolders)
    OPENAI_API_VERSION: openaiApiVersion
    BUILD_COMMIT: buildCommit
  })
}

output configuredMultiModal bool = multiModal
