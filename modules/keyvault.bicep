// Key Vault (RBAC mode) for the few secrets that cannot be identity-based.
param name string
param location string
param readerPrincipalIds array
@secure()
@description('The Redis access key, stored as a secret the API container reads through its identity.')
param redisPrimaryKey string = ''
@description('False when there is no Redis: no secret is stored.')
param enableRedis bool = true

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

output redisKeySecretUri string = redisKey.?properties.secretUri ?? ''
output vaultUri string = vault.properties.vaultUri
output vaultName string = vault.name
