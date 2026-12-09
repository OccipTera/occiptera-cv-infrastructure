// A queue-driven worker as a Container Apps Job: it scales from zero when a message is waiting and back to zero when the
// queue is empty. One execution handles one message (WORKER_MODE=single), then exits.
//
// The job's managed identity works its queues (modules/storage.bicep grants it, queue by queue) and the blobs, and presents
// an Entra token to the API (WORKER_API_SCOPE); the API only accepts that token if the identity has been given the API app's
// `Worker` role (see infra/README.md).
param name string
param location string
param environmentId string
param identityId string
param identityClientId string
param image string
param registryServer string
@description('Workload profile to run on: Consumption (CPU) or the GPU profile defined in aca-env.bicep.')
param workloadProfileName string = 'Consumption'
param cpu string = '1'
param memory string = '2Gi'
@description('Queues this worker consumes (each also scales it). Must match WORKER_QUEUES.')
param queueNames array
param storageAccountName string
param queueEndpoint string
param blobEndpoint string
@description('Address workers call back (the API), and the scope they ask their identity for.')
param apiUrl string
param apiScope string
@description('Most executions running at once.')
param maxExecutions int = 3
@description('Longest one execution may run, in seconds. Tracking a long video takes a while.')
param replicaTimeoutSeconds int = 14400
@description('Extra environment variables (name/value objects) on top of the common ones.')
param env array = []

resource job 'Microsoft.App/jobs@2025-01-01' = {
  name: name
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identityId}': {} }
  }
  properties: {
    environmentId: environmentId
    workloadProfileName: workloadProfileName
    configuration: {
      triggerType: 'Event'
      replicaTimeout: replicaTimeoutSeconds
      // The queue's own retry (visibility timeout, dequeue count, poison queue) decides about retries; a failed
      // execution must not restart by itself and run the same message twice.
      replicaRetryLimit: 0
      eventTriggerConfig: {
        parallelism: 1
        replicaCompletionCount: 1
        scale: {
          minExecutions: 0
          maxExecutions: maxExecutions
          pollingInterval: 30
          rules: [
            for queue in queueNames: {
              name: 'queue-${queue}'
              type: 'azure-queue'
              metadata: {
                accountName: storageAccountName
                queueName: queue
                queueLength: '1'
              }
              identity: identityId
            }
          ]
        }
      }
      registries: [
        { server: registryServer, identity: identityId }
      ]
    }
    template: {
      containers: [
        {
          name: 'worker'
          image: image
          resources: { cpu: json(cpu), memory: memory }
          env: concat(
            [
              { name: 'AZURE_CLIENT_ID', value: identityClientId }
              { name: 'WORKER_MODE', value: 'single' }
              { name: 'WORKER_QUEUES', value: join(queueNames, ',') }
              { name: 'WORKER_API_URL', value: apiUrl }
              { name: 'WORKER_API_SCOPE', value: apiScope }
              { name: 'AZURE_QUEUE_ACCOUNT_URL', value: queueEndpoint }
              { name: 'AZURE_BLOB_ACCOUNT_URL', value: blobEndpoint }
              // Workers never read or write Tables (the API owns state), so no Tables connection is needed or allowed.
              { name: 'AZURE_TABLE_AUTH_MODE', value: 'disabled' }
            ],
            env
          )
        }
      ]
    }
  }
}

output jobName string = job.name
