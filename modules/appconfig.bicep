// Azure App Configuration: the environment's settings, read by the services at start-up (local runs now, the containers later).
// Free tier: no charge, 1,000 requests a day (a service reads the store once when it starts; a deployment writes one request per
// value), 10 MB, no SLA, so it serves dev only (prod keeps its container env). The Developer tier is not free: it is billed by the
// day. Azure refuses to move a store down to Free, so an existing store on a paid tier has to be deleted before the deployment
// that recreates it (README.md); everything it holds comes from these templates.
//
// The deployment writes the values it knows (endpoints, sign-in, CORS, switches) once per service label (api, media-worker, ...),
// tagged managedBy=bicep; values added by hand in the portal are left alone. Secrets are Key Vault references, never plain values.
// An empty plain value is allowed: it clears a default of the service's own settings file (an emulator connection string).
// Access is Entra only (no access keys). The deployment writes key-values through the data plane as its own identity
// (Pass-through), so it needs App Configuration Data Owner (scripts/setup-deploy-identities.sh grants it).
param name string
param location string
@description('Principals that read the store at start-up (App Configuration Data Reader).')
param readerPrincipalIds array = []
@description('Plain values by service label: { api: { SETTING_NAME: value }, media-worker: { ... } }. Never a secret.')
param valuesByLabel object = {}
@description('Key Vault references by service label: { api: { SETTING_NAME: https://<vault>/secrets/<name> } }.')
param secretUrisByLabel object = {}

var plainEntries = flatten(map(items(valuesByLabel), byLabel => map(items(byLabel.value), kv => { label: byLabel.key, key: kv.key, value: string(kv.value) })))
var secretEntries = flatten(map(items(secretUrisByLabel), byLabel => map(items(byLabel.value), kv => { label: byLabel.key, key: kv.key, uri: string(kv.value) })))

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
  for item in plainEntries: {
    parent: store
    name: '${item.key}$${item.label}'
    properties: {
      value: item.value
      tags: { managedBy: 'bicep' }
    }
  }
]

resource secrets 'Microsoft.AppConfiguration/configurationStores/keyValues@2024-05-01' = [
  for item in secretEntries: {
    parent: store
    name: '${item.key}$${item.label}'
    properties: {
      value: string({ uri: item.uri })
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
