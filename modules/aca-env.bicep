// Container Apps environment: Consumption plan + optional serverless T4 GPU profile.
param name string
param location string
param workspaceName string
@description('Add the serverless GPU profile (needs approved GPU quota in the region).')
param enableGpuProfile bool = true

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: workspaceName
}

resource env 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: name
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: workspace.properties.customerId
        sharedKey: workspace.listKeys().primarySharedKey
      }
    }
    workloadProfiles: concat(
      [
        { name: 'Consumption', workloadProfileType: 'Consumption' }
      ],
      enableGpuProfile ? [
        { name: 'gpu-t4', workloadProfileType: 'Consumption-GPU-NC8as-T4' }
      ] : []
    )
  }
}

output environmentId string = env.id
output defaultDomain string = env.properties.defaultDomain
