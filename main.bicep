// CV Foundry — infrastructure: monitoring, identities, storage, Redis, Key Vault, registry, the Container Apps
// environment, the API, the SPA, and the queue-driven worker Jobs (media on CPU, tracking and training on the T4 profile).
// Compiled and linted clean (CI checks it on every change); not yet deployed: run a what-if first (infra/README.md).
targetScope = 'resourceGroup'

@description('Short environment name, e.g. dev or prod. Used in resource names.')
param envName string
param location string = resourceGroup().location
param apiImage string
@description('Fewest API replicas. 0: the API sleeps when nobody calls it, and the first request after that waits for it to start.')
@minValue(0)
param apiMinReplicas int = 1
@description('Most media jobs (probes, quality checks, exports) running at once.')
@minValue(1)
param mediaMaxExecutions int = 3
@description('Most playback copies being made at once.')
@minValue(1)
param playbackMaxExecutions int = 2
@description('Make smaller playback copies of heavy videos (costs compute and storage). Written to the settings store, so it needs enableAppConfiguration.')
param playbackCopyEnabled bool = false
@description('Origins allowed for direct browser blob access (SPA hostnames).')
param corsOrigins array = []
param storageSku string = 'Standard_LRS'
param enableGpuProfile bool = true
@description('Azure Cache for Redis for the cache and the live streams. Off: the API keeps its streams in memory (one replica, lost on restart) and has no cache.')
param enableRedis bool = true
@description('Let users run work on their own machines (the connector API, run tokens, the private bundle container). Off by default.')
param enableMachines bool = false
@description('A second Static Web App (Free) for the company site. Off by default.')
param enableSite bool = false
@secure()
@description('Signs run tokens when enableMachines is on: at least 32 random bytes, passed in by the deployment pipeline (RUN_TOKEN_SIGNING_KEY).')
param runTokenSigningKey string = ''
@secure()
@description('Signs the video playback tickets: at least 32 random bytes, one value per environment, passed in by the deployment pipeline (VIDEO_TICKET_SECRET). Empty: nothing is written for it.')
param videoTicketSecret string = ''
@description('The web app address a connector is told when it pairs (its tray opens it). Empty: the static web app default address.')
param webAppUrl string = ''
@description('Worker images (the API image is apiImage). Placeholders until CI pushes them.')
param mediaImage string
param trackingImage string
param trainingImage string
@description('Sign-in: the tenant issuer(s), the SPA/API client id and the API audience (see docs/auth.md).')
param authIssuers array
param authClientId string
param authApiAudience string
@description('An App Configuration store (Free tier) holding the settings of this environment, one set per service label. The Free tier has no SLA and allows 1,000 requests a day: on in dev only.')
param enableAppConfiguration bool = false
@description('Monthly cost budget for this resource group, in the subscription currency. 0 creates none.')
param budgetAmount int = 0
@description('Who is e-mailed at 80 % and 100 % of the budget (and when 100 % is forecast).')
param budgetContacts array = []
@description('The month the budget starts, as YYYY-MM-01. Required when there is a budget, and fixed once it exists: Azure refuses to change it.')
param budgetStartDate string = ''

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

module redis 'modules/redis.bicep' = if (enableRedis) {
  name: 'redis'
  params: { name: '${base}-${take(unique, 6)}', location: location }
}

module keyvault 'modules/keyvault.bicep' = {
  name: 'keyvault'
  params: {
    name: take('${base}-kv-${unique}', 24)
    location: location
    readerPrincipalIds: [identities.outputs.apiPrincipalId, identities.outputs.workerPrincipalId]
    redisPrimaryKey: redis.?outputs.primaryKey ?? ''
    enableRedis: enableRedis
    enableMachines: enableMachines
    runTokenSigningKey: runTokenSigningKey
    videoTicketSecret: videoTicketSecret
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

module site 'modules/swa.bicep' = if (enableSite) {
  name: 'site'
  params: { name: '${base}-site' }
}

var connectorWebUrl = empty(webAppUrl) ? 'https://${swa.outputs.defaultHostname}' : webAppUrl

// The store's name and address are known from the names alone. The API needs the address, and the store's values need the API's address,
// so the address cannot come from the module's output without a cycle.
var appConfigName = '${base}-appcs-${take(unique, 6)}'
var appConfigEndpoint = 'https://${appConfigName}.azconfig.io'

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
    minReplicas: apiMinReplicas
    // Without Redis the in-memory streams only work inside one process, so there is never more than one API replica.
    maxReplicas: enableRedis ? 3 : 1
    secrets: concat(enableRedis ? [
      { name: 'redis-key', keyVaultUrl: keyvault.outputs.redisKeySecretUri, identity: identities.outputs.apiId }
    ] : [], enableMachines ? [
      { name: 'run-token-key', keyVaultUrl: keyvault.outputs.runTokenKeySecretUri, identity: identities.outputs.apiId }
    ] : [], !empty(videoTicketSecret) ? [
      { name: 'video-ticket-key', keyVaultUrl: keyvault.outputs.videoTicketSecretUri, identity: identities.outputs.apiId }
    ] : [])
    env: concat(enableRedis ? [
      { name: 'CACHE_ENABLED', value: 'true' }
      { name: 'REDIS_HOST', value: redis!.outputs.hostName }
      { name: 'REDIS_PORT', value: string(redis!.outputs.sslPort) }
      { name: 'REDIS_SSL', value: 'true' }
      { name: 'REDIS_PASSWORD', secretRef: 'redis-key' }
    ] : [
      { name: 'CACHE_ENABLED', value: 'false' }
      { name: 'REALTIME_BACKEND', value: 'memory' }
    ], [
      // Names must match what the API reads (the API repository's .env.example and docs/configuration.md).
      { name: 'AZURE_TABLE_ACCOUNT_URL', value: storage.outputs.tableEndpoint }
      { name: 'AZURE_BLOB_ACCOUNT_URL', value: storage.outputs.blobEndpoint }
      { name: 'AZURE_QUEUE_ACCOUNT_URL', value: storage.outputs.queueEndpoint }
      { name: 'REALTIME_ENABLED', value: 'true' }
      { name: 'CORS_ORIGINS', value: join(corsOrigins, ',') }
      { name: 'AUTH_MODE', value: 'oidc' }
      { name: 'AUTH_ISSUERS', value: join(authIssuers, ',') }
      { name: 'AUTH_CLIENT_ID', value: authClientId }
      { name: 'AUTH_API_AUDIENCE', value: authApiAudience }
      { name: 'AUTH_REQUIRE_PRODUCTION', value: 'true' }
      { name: 'API_DOCS_ENABLED', value: 'false' }
      { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: monitoring.outputs.appInsightsConnectionString }
    ], enableAppConfiguration ? [
      // The API's settings file defaults to the local emulator (connection strings, no sign-in). The store's api set replaces those
      // (Container Apps drops an empty env value, so the env alone cannot clear them), and the API reads it as its own identity.
      { name: 'APP_CONFIG_ENDPOINT', value: appConfigEndpoint }
    ] : [], enableMachines ? [
      // Machines: the connector API, run tokens signed with the Key Vault secret, and the address a connector and its
      // workers reach this API on (the app's default domain: the module cannot read its own output).
      { name: 'COMPUTE_MACHINES_ENABLED', value: 'true' }
      { name: 'RUN_TOKEN_SIGNING_KEY', secretRef: 'run-token-key' }
      { name: 'API_PUBLIC_URL', value: 'https://${base}-api.${acaEnv.outputs.defaultDomain}' }
      { name: 'WEB_APP_URL', value: connectorWebUrl }
    ] : [], !empty(videoTicketSecret) ? [
      // Every restart and replica verifies the same video playback tickets.
      { name: 'VIDEO_TICKET_SECRET', secretRef: 'video-ticket-key' }
    ] : [])
  }
}

// Queue workers. They call the API back with a token from their managed identity, so WORKER_SHARED_SECRET is not set anywhere
// (which turns the shared-secret path off). The identity needs the API app's `Worker` role: see infra/README.md.
var workerApiUrl = 'https://${api.outputs.fqdn}'
var workerApiScope = '${authApiAudience}/.default'

module mediaJob 'modules/worker-job.bicep' = {
  name: 'job-media'
  params: {
    name: '${base}-media'
    location: location
    environmentId: acaEnv.outputs.environmentId
    identityId: identities.outputs.workerId
    identityClientId: identities.outputs.workerClientId
    image: mediaImage
    registryServer: acr.outputs.loginServer
    workloadProfileName: 'Consumption'
    cpu: '2'
    memory: '4Gi'
    queueNames: ['jobs-media']
    storageAccountName: storage.outputs.accountName
    queueEndpoint: storage.outputs.queueEndpoint
    blobEndpoint: storage.outputs.blobEndpoint
    apiUrl: workerApiUrl
    apiScope: workerApiScope
    maxExecutions: mediaMaxExecutions
    replicaTimeoutSeconds: 3600
  }
}

// Playback copies (#74 stage 3): the same media-worker image on its own queue, so a long copy never holds up probes, quality
// checks or exports. 4 vCPU and 8 GiB, up to 40 minutes per copy. Nothing is queued unless PLAYBACK_COPY_ENABLED is on (playbackCopyEnabled).
module playbackJob 'modules/worker-job.bicep' = {
  name: 'job-media-playback'
  params: {
    name: '${base}-media-playback'
    location: location
    environmentId: acaEnv.outputs.environmentId
    identityId: identities.outputs.workerId
    identityClientId: identities.outputs.workerClientId
    image: mediaImage
    registryServer: acr.outputs.loginServer
    workloadProfileName: 'Consumption'
    cpu: '4'
    memory: '8Gi'
    queueNames: ['jobs-playback']
    storageAccountName: storage.outputs.accountName
    queueEndpoint: storage.outputs.queueEndpoint
    blobEndpoint: storage.outputs.blobEndpoint
    apiUrl: workerApiUrl
    apiScope: workerApiScope
    // The copy's own limit is 40 minutes (PLAYBACK_COPY_TIMEOUT_SECONDS below); the job outlives it by 20 minutes, so the worker can
    // read the index, report a timeout and clean up before the platform stops it. The job is short on purpose (#254): a replica that
    // never starts working was billed for the whole timeout (two of them, 4.3 hours each, cost CA$7.71 in dev). The longest real copy
    // took 5.5 minutes. Each copy running costs up to $0.432 an hour (two at once unless the parameter file says otherwise).
    maxExecutions: playbackMaxExecutions
    replicaTimeoutSeconds: 3600
    env: [
      { name: 'PLAYBACK_COPY_TIMEOUT_SECONDS', value: '2400' }
    ]
  }
}

module trackingJob 'modules/worker-job.bicep' = if (enableGpuProfile) {
  name: 'job-tracking'
  params: {
    name: '${base}-tracking'
    location: location
    environmentId: acaEnv.outputs.environmentId
    identityId: identities.outputs.workerId
    identityClientId: identities.outputs.workerClientId
    image: trackingImage
    registryServer: acr.outputs.loginServer
    workloadProfileName: 'gpu-t4'
    cpu: '8'
    memory: '56Gi'
    queueNames: ['jobs-tracking', 'jobs-reanchor']
    storageAccountName: storage.outputs.accountName
    queueEndpoint: storage.outputs.queueEndpoint
    blobEndpoint: storage.outputs.blobEndpoint
    apiUrl: workerApiUrl
    apiScope: workerApiScope
    maxExecutions: 2
    replicaTimeoutSeconds: 14400
  }
}

module trainingJob 'modules/worker-job.bicep' = if (enableGpuProfile) {
  name: 'job-training'
  params: {
    name: '${base}-training'
    location: location
    environmentId: acaEnv.outputs.environmentId
    identityId: identities.outputs.workerId
    identityClientId: identities.outputs.workerClientId
    image: trainingImage
    registryServer: acr.outputs.loginServer
    workloadProfileName: 'gpu-t4'
    cpu: '8'
    memory: '56Gi'
    queueNames: ['jobs-training']
    storageAccountName: storage.outputs.accountName
    queueEndpoint: storage.outputs.queueEndpoint
    blobEndpoint: storage.outputs.blobEndpoint
    apiUrl: workerApiUrl
    apiScope: workerApiScope
    maxExecutions: 1
    replicaTimeoutSeconds: 86400
  }
}

// The environment's settings, one set per service under the service's label (the label in that service's appsettings.json): api,
// media-worker, tracking-worker, training-worker. The service reads its label and the unlabelled keys, and they override its file.
// Keep each set in step with that file: a setting the file defaults for a bare machine (Azurite, no sign-in) and this environment
// changes must be here, and an empty value clears a file default (the emulator connection strings). The containers do not read the
// store yet; their env stays the source until it is switched over.
// Not in the store: process settings (WORKER_MODE, WORKER_QUEUES, ...), the identity's AZURE_CLIENT_ID, and
// APPLICATIONINSIGHTS_CONNECTION_STRING (platform).
var appConfigApi = union({
  AZURE_TABLE_ACCOUNT_URL: storage.outputs.tableEndpoint
  AZURE_BLOB_ACCOUNT_URL: storage.outputs.blobEndpoint
  AZURE_QUEUE_ACCOUNT_URL: storage.outputs.queueEndpoint
  AZURE_TABLE_AUTH_MODE: 'managed_identity'
  AZURE_BLOB_AUTH_MODE: 'managed_identity'
  AZURE_STORAGE_CONNECTION_STRING: ''
  AZURE_BLOB_CONNECTION_STRING: ''
  AZURE_QUEUE_CONNECTION_STRING: ''
  BLOB_PUBLIC_ACCOUNT_URL: storage.outputs.blobEndpoint
  REALTIME_ENABLED: 'true'
  CORS_ORIGINS: join(corsOrigins, ',')
  AUTH_MODE: 'oidc'
  AUTH_ISSUERS: join(authIssuers, ',')
  AUTH_CLIENT_ID: authClientId
  AUTH_API_AUDIENCE: authApiAudience
  AUTH_REQUIRE_PRODUCTION: 'true'
  API_DOCS_ENABLED: 'false'
  PLAYBACK_COPY_ENABLED: playbackCopyEnabled ? 'true' : 'false'
}, enableRedis ? {
  CACHE_ENABLED: 'true'
  REALTIME_BACKEND: 'redis'
  REDIS_HOST: redis!.outputs.hostName
  REDIS_PORT: string(redis!.outputs.sslPort)
  REDIS_SSL: 'true'
} : {
  CACHE_ENABLED: 'false'
  REALTIME_BACKEND: 'memory'
}, enableMachines ? {
  COMPUTE_MACHINES_ENABLED: 'true'
  API_PUBLIC_URL: 'https://${base}-api.${acaEnv.outputs.defaultDomain}'
  WEB_APP_URL: connectorWebUrl
} : {})

// What every worker needs: its queue and blob accounts, the emulator defaults cleared, and the API it reports to.
var appConfigWorker = {
  AZURE_QUEUE_ACCOUNT_URL: storage.outputs.queueEndpoint
  AZURE_BLOB_ACCOUNT_URL: storage.outputs.blobEndpoint
  AZURE_BLOB_AUTH_MODE: 'managed_identity'
  AZURE_BLOB_CONNECTION_STRING: ''
  AZURE_QUEUE_CONNECTION_STRING: ''
  WORKER_API_URL: workerApiUrl
  WORKER_API_SCOPE: workerApiScope
}

var appConfigValues = {
  api: appConfigApi
  'media-worker': appConfigWorker
  'tracking-worker': appConfigWorker
  'training-worker': appConfigWorker
}

var appConfigSecretUris = {
  api: union(enableRedis ? {
    REDIS_PASSWORD: keyvault.outputs.redisKeySecretUri
  } : {}, enableMachines ? {
    RUN_TOKEN_SIGNING_KEY: keyvault.outputs.runTokenKeySecretUri
  } : {}, !empty(videoTicketSecret) ? {
    VIDEO_TICKET_SECRET: keyvault.outputs.videoTicketSecretUri
  } : {})
}

module appconfig 'modules/appconfig.bicep' = if (enableAppConfiguration) {
  name: 'appconfig'
  params: {
    name: appConfigName
    location: location
    readerPrincipalIds: [identities.outputs.apiPrincipalId, identities.outputs.workerPrincipalId]
    valuesByLabel: appConfigValues
    secretUrisByLabel: appConfigSecretUris
  }
}

module budget 'modules/budget.bicep' = if (budgetAmount > 0 && !empty(budgetContacts)) {
  name: 'budget'
  params: {
    name: '${base}-budget'
    amount: budgetAmount
    contactEmails: budgetContacts
    startDate: budgetStartDate
  }
}

output workerIdentityPrincipalId string = identities.outputs.workerPrincipalId
output apiUrl string = 'https://${api.outputs.fqdn}'
output spaHostname string = swa.outputs.defaultHostname
output siteHostname string = enableSite ? site!.outputs.defaultHostname : ''
output registryLoginServer string = acr.outputs.loginServer
output storageAccount string = storage.outputs.accountName
output appConfigEndpoint string = enableAppConfiguration ? appconfig!.outputs.endpoint : ''
