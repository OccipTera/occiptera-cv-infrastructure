// API container app: external HTTPS ingress, managed identity. One replica always runs unless minReplicas is 0 (dev): then it
// sleeps when nobody calls it, and an open live stream (SSE) keeps it awake.
param name string
param location string
param environmentId string
param identityId string
param identityClientId string
param image string
param registryServer string
param env array = []
@description('Secrets the container reads from Key Vault with its identity: { name, keyVaultUrl, identity }. An env entry uses one with secretRef.')
param secrets array = []
param cpu string = '0.5'
param memory string = '1Gi'
param minReplicas int = 1
param maxReplicas int = 3

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: name
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identityId}': {} }
  }
  properties: {
    managedEnvironmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
        allowInsecure: false
      }
      secrets: secrets
      registries: [
        { server: registryServer, identity: identityId }
      ]
    }
    template: {
      containers: [
        {
          name: 'api'
          image: image
          resources: { cpu: json(cpu), memory: memory }
          env: concat(env, [
            { name: 'AZURE_CLIENT_ID', value: identityClientId }
          ])
          probes: [
            // The first start creates tables, queues and containers (several storage calls): give it time before the liveness
            // probe may restart the replica.
            { type: 'Startup', httpGet: { path: '/health/live', port: 8000 }, periodSeconds: 5, failureThreshold: 36 }
            { type: 'Liveness', httpGet: { path: '/health/live', port: 8000 } }
          ]
        }
      ]
      scale: {
        minReplicas: minReplicas
        maxReplicas: maxReplicas
        rules: [
          { name: 'http', http: { metadata: { concurrentRequests: '50' } } }
        ]
      }
    }
  }
}

output fqdn string = app.properties.configuration.ingress.fqdn
