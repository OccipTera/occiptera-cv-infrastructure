// CV Foundry — foundation infrastructure (plan 02).
// GPU/CPU worker Jobs are added once plans 03 (queues + worker API) and 10
// (images) land; the environment already has the T4 GPU profile for them.
targetScope = 'resourceGroup'

@description('Short environment name, e.g. dev or prod. Used in resource names.')
param envName string
param location string = resourceGroup().location
param apiImage string
@description('Origins allowed for direct browser blob access (SPA hostnames).')
param corsOrigins array = []
param storageSku string = 'Standard_LRS'
param enableGpuProfile bool = true

var base = 'cvf-${envName}'
var unique = uniqueString(resourceGroup().id)

module monitoring 'modules/monitoring.bicep' = {
  name: 'monitoring'
  params: { name: base, location: location }
}

module identities 'modules/identities.bicep' = {
  name: 'identities'
  params: { name: base, location: location }
}

module storage 'modules/storage.bicep' = {
  name: 'storage'
  params: {
    name: 'cvf${envName}${take(unique, 8)}'
    location: location
    skuName: storageSku
    corsOrigins: corsOrigins
    apiPrincipalId: identities.outputs.apiPrincipalId
    workerPrincipalId: identities.outputs.workerPrincipalId
  }
}

module redis 'modules/redis.bicep' = {
  name: 'redis'
  params: { name: '${base}-${take(unique, 6)}', location: location }
}

module keyvault 'modules/keyvault.bicep' = {
  name: 'keyvault'
  params: {
    name: take('${base}-kv-${unique}', 24)
    location: location
    readerPrincipalIds: [identities.outputs.apiPrincipalId, identities.outputs.workerPrincipalId]
  }
}

module acr 'modules/acr.bicep' = {
  name: 'acr'
  params: {
    name: 'cvf${envName}${take(unique, 8)}'
    location: location
    pullPrincipalIds: [identities.outputs.apiPrincipalId, identities.outputs.workerPrincipalId]
  }
}

module acaEnv 'modules/aca-env.bicep' = {
  name: 'aca-env'
  dependsOn: [monitoring]
  params: {
    name: '${base}-env'
    location: location
    workspaceName: '${base}-law'
    enableGpuProfile: enableGpuProfile
  }
}

module swa 'modules/swa.bicep' = {
  name: 'swa'
  params: { name: '${base}-spa' }
}

module api 'modules/api-app.bicep' = {
  name: 'api'
  params: {
    name: '${base}-api'
    location: location
    environmentId: acaEnv.outputs.environmentId
    identityId: identities.outputs.apiId
    identityClientId: identities.outputs.apiClientId
    image: apiImage
    registryServer: acr.outputs.loginServer
    env: [
      // Names must match what the API reads (backend/.env.example, docs/configuration.md).
      { name: 'AZURE_TABLE_ACCOUNT_URL', value: storage.outputs.tableEndpoint }
      { name: 'AZURE_BLOB_ACCOUNT_URL', value: storage.outputs.blobEndpoint }
      { name: 'AZURE_QUEUE_ACCOUNT_URL', value: storage.outputs.queueEndpoint }
      { name: 'CACHE_ENABLED', value: 'true' }
      { name: 'REDIS_HOST', value: redis.outputs.hostName }
      { name: 'REDIS_PORT', value: string(redis.outputs.sslPort) }
      { name: 'REDIS_SSL', value: 'true' }
      { name: 'REALTIME_ENABLED', value: 'true' }
      { name: 'DISPATCH_MODE', value: 'queue' }
      { name: 'CORS_ORIGINS', value: join(corsOrigins, ',') }
      { name: 'AUTH_MODE', value: 'oidc' }
      { name: 'AUTH_REQUIRE_PRODUCTION', value: 'true' }
      { name: 'API_DOCS_ENABLED', value: 'false' }
      { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: monitoring.outputs.appInsightsConnectionString }
    ]
  }
}

output apiUrl string = 'https://${api.outputs.fqdn}'
output spaHostname string = swa.outputs.defaultHostname
output registryLoginServer string = acr.outputs.loginServer
output storageAccount string = storage.outputs.accountName
