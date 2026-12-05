// Key Vault (RBAC mode) for the few secrets that cannot be identity-based.
param name string
param location string
param readerPrincipalIds array
@secure()
@description('The Redis access key, stored as a secret the API container reads through its identity.')
param redisPrimaryKey string = ''
@description('False when there is no Redis: no secret is stored.')
param enableRedis bool = true
@description('True when users may run work on their own machines: the key that signs run tokens is stored.')
param enableMachines bool = false
@secure()
@description('Signs the run tokens a worker on a user machine presents to the API (at least 32 random bytes). Supplied by the deployment pipeline, never by a file.')
param runTokenSigningKey string = ''
@secure()
@description('Signs the video playback tickets (at least 32 random bytes). Supplied by the deployment pipeline, never by a file. Empty: the stored secret is left as it is.')
param videoTicketSecret string = ''

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: name
  location: location
  properties: {
    sku: { family: 'A', name: 'standard' }
    tenantId: tenant().tenantId
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 14
    publicNetworkAccess: 'Enabled'
  }
}

var roleSecretsUser = '4633458b-17de-408a-b874-0445c86b69e6'

resource readers 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for principalId in readerPrincipalIds: {
    scope: vault
    name: guid(vault.id, principalId, roleSecretsUser)
    properties: {
      principalId: principalId
      principalType: 'ServicePrincipal'
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleSecretsUser)
    }
  }
]

resource redisKey 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = if (enableRedis) {
  parent: vault
  name: 'redis-primary-key'
  properties: {
    value: redisPrimaryKey
  }
}

resource runTokenKey 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = if (enableMachines) {
  parent: vault
  name: 'run-token-signing-key'
  properties: {
    value: runTokenSigningKey
  }
}

resource videoTicket 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = if (!empty(videoTicketSecret)) {
  parent: vault
  name: 'video-ticket-secret'
  properties: {
    value: videoTicketSecret
  }
}

output runTokenKeySecretUri string = runTokenKey.?properties.secretUri ?? ''
output redisKeySecretUri string = redisKey.?properties.secretUri ?? ''
output videoTicketSecretUri string = videoTicket.?properties.secretUri ?? ''
output vaultUri string = vault.properties.vaultUri
output vaultName string = vault.name
