// Storage account: Tables (state), Blob (media/datasets/artifacts/logs), Queues.
param name string
param location string
@allowed(['Standard_LRS', 'Standard_ZRS'])
param skuName string = 'Standard_LRS'
@description('Origins allowed for direct browser uploads/previews.')
param corsOrigins array = []
param apiPrincipalId string
param workerPrincipalId string

var containerNames = [
  'source-videos'
  'tracking-datasets'
  'training-artifacts'
  'job-logs'
  // Browsers upload here (single-blob upload links); verified files are copied
  // to source-videos. Abandoned uploads are removed by the lifecycle rule below.
  'uploads-staging'
  // Run requests and idempotency records.
  'job-requests'
  // The signed runtime bundles a user's connector downloads. Private like every container here (no public access, no account
  // keys): a connector reads them only through short-lived links the API signs for a paired, active machine.
  'compute-bundles'
]

@description('Days before an unfinished or leftover upload in uploads-staging is deleted.')
@minValue(1)
param stagingRetentionDays int = 2
@description('Days before run request files and idempotency records in job-requests are deleted.')
@minValue(1)
param requestRetentionDays int = 14
// The work queues and their poison queues, and nothing else: the workers may change messages on every queue listed here.
var queueNames = [
  'jobs-tracking'
  'jobs-reanchor'
  'jobs-training'
  'jobs-media'
  'jobs-playback'
  'jobs-tracking-poison'
  'jobs-reanchor-poison'
  'jobs-training-poison'
  'jobs-media-poison'
  'jobs-playback-poison'
]

resource account 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: name
  location: location
  kind: 'StorageV2'
  sku: { name: skuName }
  properties: {
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    allowBlobPublicAccess: false
    // No account keys: everything uses managed identity / user-delegation SAS.
    allowSharedKeyAccess: false
    defaultToOAuthAuthentication: true
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: account
  name: 'default'
  properties: {
    cors: {
      corsRules: empty(corsOrigins) ? [] : [
        {
          allowedOrigins: corsOrigins
          allowedMethods: ['GET', 'HEAD', 'PUT', 'OPTIONS']
          // Every header: the links are scoped to one blob and expire, and the browser's upload sends x-ms-* headers that vary
          // with the step. This rule is what the browser relies on in the cloud (the API cannot change CORS with a managed identity).
          allowedHeaders: ['*']
          exposedHeaders: ['*']
          maxAgeInSeconds: 3600
        }
      ]
    }
  }
}

resource containers 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = [
  for c in containerNames: {
    parent: blobService
    name: c
    properties: { publicAccess: 'None' }
  }
]

// Clean-up rules: an upload that was never finished, a staging copy
// that was never removed, and old run requests do not pile up. Unfinished block
// uploads that are never committed are dropped by the service after a week.
resource lifecycle 'Microsoft.Storage/storageAccounts/managementPolicies@2023-05-01' = {
  parent: account
  name: 'default'
  properties: {
    policy: {
      rules: [
        {
          name: 'expire-upload-staging'
          enabled: true
          type: 'Lifecycle'
          definition: {
            filters: {
              blobTypes: ['blockBlob']
              prefixMatch: ['uploads-staging/']
            }
            actions: {
              baseBlob: {
                delete: {
                  daysAfterModificationGreaterThan: stagingRetentionDays
                }
              }
            }
          }
        }
        {
          name: 'expire-job-requests'
          enabled: true
          type: 'Lifecycle'
          definition: {
            filters: {
              blobTypes: ['blockBlob']
              prefixMatch: ['job-requests/']
            }
            actions: {
              baseBlob: {
                delete: {
                  daysAfterModificationGreaterThan: requestRetentionDays
                }
              }
            }
          }
        }
      ]
    }
  }
}

resource queueService 'Microsoft.Storage/storageAccounts/queueServices@2023-05-01' = {
  parent: account
  name: 'default'
}

resource queues 'Microsoft.Storage/storageAccounts/queueServices/queues@2023-05-01' = [
  for q in queueNames: {
    parent: queueService
    name: q
  }
]

// Built-in role definition ids.
var roleTableContributor = '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3'
var roleBlobContributor = 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
var roleQueueContributor = '974c5e8b-45b9-4653-ba55-5f855dd0fb88'
var roleBlobDelegator = 'db58b8e5-c6ad-4a2a-8342-4190687cbf4a'
// Lets the job scaler read how many messages are waiting (queue length) with the workers' identity. Confirm the id in the
// portal (Storage Queue Data Reader) if the deployment reports an unknown role definition.
var roleQueueReader = '19e7f393-937e-4f77-808e-94535e297925'

var apiRoles = [roleTableContributor, roleBlobContributor, roleQueueContributor, roleBlobDelegator]
// Workers stay off Tables (they use the worker API). Blob contributor
// is the interim grant until per-job SAS replaces it. On the whole account they only read queues; what they may do with
// messages is granted queue by queue below.
var workerRoles = [roleQueueReader, roleBlobContributor]

resource apiAssignments 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for role in apiRoles: {
    scope: account
    name: guid(account.id, apiPrincipalId, role)
    properties: {
      principalId: apiPrincipalId
      principalType: 'ServicePrincipal'
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', role)
    }
  }
]

resource workerAssignments 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for role in workerRoles: {
    scope: account
    name: guid(account.id, workerPrincipalId, role)
    properties: {
      principalId: workerPrincipalId
      principalType: 'ServicePrincipal'
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', role)
    }
  }
]

// A worker extends its message while it works and adds a failed one to the poison queue. Message Processor allows neither,
// so this is Queue Data Contributor, on each queue and never on the account.
resource workerQueueAssignments 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for (q, i) in queueNames: {
    scope: queues[i]
    name: guid(queues[i].id, workerPrincipalId, roleQueueContributor)
    properties: {
      principalId: workerPrincipalId
      principalType: 'ServicePrincipal'
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleQueueContributor)
    }
  }
]

output accountName string = account.name
output tableEndpoint string = account.properties.primaryEndpoints.table
output blobEndpoint string = account.properties.primaryEndpoints.blob
output queueEndpoint string = account.properties.primaryEndpoints.queue
