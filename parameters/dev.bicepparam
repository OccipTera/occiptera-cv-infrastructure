using '../main.bicep'

param envName = 'dev'
// Placeholder image; CI replaces it after the first image push.
param apiImage = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'
param corsOrigins = []
param storageSku = 'Standard_LRS'
// Flip to true once GPU quota is approved in the target region.
param enableGpuProfile = false
