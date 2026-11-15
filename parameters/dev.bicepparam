using '../main.bicep'

param envName = 'dev'
// Placeholder image; CI replaces it after the first image push.
param apiImage = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'
param corsOrigins = []
param storageSku = 'Standard_LRS'
// Flip to true once GPU quota is approved in the target region.
param enableGpuProfile = false
// Placeholders until CI pushes the worker images.
param mediaImage = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'
param trackingImage = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'
param trainingImage = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'
// Sign-in: fill in from your Entra tenant and the app registrations (docs/auth.md).
param authIssuers = ['https://login.microsoftonline.com/<TENANT_ID>/v2.0']
param authClientId = '<SPA_APPLICATION_CLIENT_ID>'
param authApiAudience = 'api://<API_APPLICATION_ID>'
// A monthly cost budget with e-mail warnings (0 = none). GPU time is the cost to watch.
param budgetAmount = 0
param budgetContacts = []
