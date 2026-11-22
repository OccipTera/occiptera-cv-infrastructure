using '../main.bicep'

param envName = 'prod'
// The deploy workflow sets API_IMAGE, MEDIA_IMAGE, TRACKING_IMAGE and TRAINING_IMAGE; without them (the first deployment,
// before any image is pushed) the apps start with a placeholder image.
param apiImage = readEnvironmentVariable('API_IMAGE', 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest')
// Set to the SPA origin(s) before go-live.
param corsOrigins = []
param storageSku = 'Standard_ZRS'
param enableGpuProfile = true
param enableRedis = true
param mediaImage = readEnvironmentVariable('MEDIA_IMAGE', 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest')
param trackingImage = readEnvironmentVariable('TRACKING_IMAGE', 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest')
param trainingImage = readEnvironmentVariable('TRAINING_IMAGE', 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest')
// Sign-in: fill in from your Entra tenant and the app registrations (docs/auth.md).
param authIssuers = ['https://login.microsoftonline.com/<TENANT_ID>/v2.0']
param authClientId = '<SPA_APPLICATION_CLIENT_ID>'
param authApiAudience = 'api://<API_APPLICATION_ID>'
// A monthly cost budget with e-mail warnings (0 = none). GPU time is the cost to watch.
param budgetAmount = 0
param budgetContacts = []
