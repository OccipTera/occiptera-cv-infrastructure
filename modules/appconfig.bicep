// Azure App Configuration: the environment's settings in one place, read by local runs (and, later, the containers) at start-up.
// Free tier: one store per subscription, 1,000 requests a day, no SLA, so it serves dev only (prod keeps its container env).
//
// The deployment writes the values it knows (endpoints, sign-in, CORS, switches) under the environment's label, tagged
// managedBy=bicep; values added by hand in the portal are left alone. Secrets are Key Vault references, never plain values.
// Access is Entra only (no access keys). The deployment writes key-values through the data plane as its own identity
// (Pass-through), so it needs App Configuration Data Owner (scripts/setup-deploy-identities.sh grants it).
param name string
param location string
@description('Label the values are written under: the environment name (dev, prod).')
param label string
@description('Principals that read the store at start-up (App Configuration Data Reader).')
param readerPrincipalIds array = []
@description('Plain values: { SETTING_NAME: \'value\' }. Never a secret.')
param values object = {}
@description('Key Vault references: { SETTING_NAME: \'https://<vault>/secrets/<name>\' }.')
param secretUris object = {}

resource store 'Microsoft.AppConfiguration/configurationStores@2024-05-01' = {
  name: name
  location: location
  sku: { name: 'free' }
  properties: {
    disableLocalAuth: true
    dataPlaneProxy: {
      authenticationMode: 'Pass-through'
      privateLinkDelegation: 'Disabled'
    }
  }
}

resource plain 'Microsoft.AppConfiguration/configurationStores/keyValues@2024-05-01' = [
  for item in items(values): {
    parent: store
    name: '${item.key}$${label}'
    properties: {
      value: string(item.value)
      tags: { managedBy: 'bicep' }
    }
  }
]

resource secrets 'Microsoft.AppConfiguration/configurationStores/keyValues@2024-05-01' = [
  for item in items(secretUris): {
    parent: store
    name: '${item.key}$${label}'
    properties: {
      value: string({ uri: item.value })
      contentType: 'application/vnd.microsoft.appconfig.keyvaultref+json;charset=utf-8'
      tags: { managedBy: 'bicep' }
    }
  }
]

var roleDataReader = '516239f1-63e1-4d78-a4de-a74fb236a071'

resource readers 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for principalId in readerPrincipalIds: {
    scope: store
    name: guid(store.id, principalId, roleDataReader)
    properties: {
      principalId: principalId
      principalType: 'ServicePrincipal'
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDataReader)
    }
  }
]

output endpoint string = store.properties.endpoint
output name string = store.name
