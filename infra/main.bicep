// Applied by `azd provision`: the container registry and the agent's outbound allow-list.
// Deploy into the resource group that holds the Foundry resource.

@description('Resource ID of the existing Foundry project.')
param projectId string
@description('Region for the container registry.')
param location string = resourceGroup().location
param mcpUrl string
param searchEndpoint string
param searchIndex string
@description('Optional report viewer URL.')
param reportHost string = ''
@description('Optional Application Insights resource ID, for traces.')
param appInsightsId string = ''

var accountName = split(projectId, '/')[8]
var insightsPath = split(appInsightsId, '/')

resource account 'Microsoft.CognitiveServices/accounts@2026-09-01' existing = {
  name: accountName
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' existing = {
  parent: account
  name: split(projectId, '/')[10]
}

resource insights 'Microsoft.Insights/components@2020-02-02' existing = if (!empty(appInsightsId)) {
  scope: resourceGroup(insightsPath[2], insightsPath[4])
  name: last(insightsPath)
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'tprm${uniqueString(resourceGroup().id)}'
  location: location
  sku: { name: 'Basic' }
}

// AcrPull, so the Foundry project can pull the image.
var acrPull = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')

resource pull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: registry
  name: guid(registry.id, project.id, acrPull)
  properties: {
    roleDefinitionId: acrPull
    principalId: project.identity.principalId
    principalType: 'ServicePrincipal'
  }
}

var allowed = concat(
  [
    { name: 'allow-model', host: '${accountName}.services.ai.azure.com', path: '/anthropic/*' }
    { name: 'allow-policy-index', host: split(searchEndpoint, '/')[2], path: '/indexes/${searchIndex}/docs/search' }
    { name: 'allow-vendor-mcp', host: split(mcpUrl, '/')[2], path: '/${join(skip(split(mcpUrl, '/'), 3), '/')}' }
  ],
  empty(reportHost) ? [] : [{ name: 'allow-report-publish', host: split(reportHost, '/')[2], path: '/reports' }]
)

resource egress 'Microsoft.CognitiveServices/accounts/raiPolicies@2026-09-01' = {
  parent: account
  name: 'tprm-claude-egress'
  properties: {
    mode: 'Blocking'
    basePolicyName: 'Microsoft.DefaultV2'
    contentFilters: [
      { name: 'Hate', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Prompt' }
      { name: 'Sexual', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Prompt' }
      { name: 'Violence', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Prompt' }
      { name: 'Selfharm', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Prompt' }
      { name: 'Jailbreak', blocking: true, enabled: true, source: 'Prompt' }
      { name: 'Hate', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Completion' }
      { name: 'Sexual', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Completion' }
      { name: 'Violence', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Completion' }
      { name: 'Selfharm', severityThreshold: 'Medium', blocking: true, enabled: true, source: 'Completion' }
    ]
    egressPolicy: {
      mode: 'Enforced'
      defaultAction: 'Deny'
      rules: map(
        concat(
          allowed,
          empty(appInsightsId) ? [] : [
            {
              name: 'allow-telemetry-ingest'
              host: split(split(insights!.properties.ConnectionString, 'IngestionEndpoint=')[1], '/')[2]
              path: '/v2.1/track'
            }
            {
              name: 'allow-live-metrics'
              host: split(split(insights!.properties.ConnectionString, 'LiveEndpoint=')[1], '/')[2]
              path: '/QuickPulseService.svc/*'
            }
          ]
        ),
        rule => {
          name: rule.name
          ruleType: 'Fqdn'
          match: { host: rule.host, path: rule.path }
          action: { actionType: 'Allow' }
        }
      )
    }
  }
}

output AZURE_CONTAINER_REGISTRY_ENDPOINT string = registry.properties.loginServer
// `azd deploy` looks for this name.
output FOUNDRY_PROJECT_ENDPOINT string = 'https://${accountName}.services.ai.azure.com/api/projects/${split(projectId, '/')[10]}'
