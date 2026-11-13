using '../main.bicep'

param envName = 'prod'
// Placeholder image; CI replaces it after the first image push.
param apiImage = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'
// Set to the SPA origin(s) before go-live.
param corsOrigins = []
param storageSku = 'Standard_ZRS'
param enableGpuProfile = true
