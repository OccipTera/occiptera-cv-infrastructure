using '../main.bicep'

param envName = 'dev'
// The deploy workflow sets API_IMAGE, MEDIA_IMAGE, TRACKING_IMAGE and TRAINING_IMAGE; without them (the first deployment,
// before any image is pushed) the apps start with a placeholder image.
param apiImage = readEnvironmentVariable('API_IMAGE', 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest')
// One origin per item: the storage CORS rule takes each item as one origin. localhost:5173 is the web app run locally against dev.
param corsOrigins = ['https://victorious-sky-0b838320f.8.azurestaticapps.net', 'http://localhost:5173']
param storageSku = 'Standard_LRS'
// Flip to true once GPU quota is approved in the target region.
param enableGpuProfile = false
// Off for now: no Redis (Azure Cache for Redis is being retired for new instances; Azure Managed Redis replaces it). The API keeps its
// live streams in memory with one replica. Set to true again once the redis module is moved to Azure Managed Redis.
param enableRedis = false
param mediaImage = readEnvironmentVariable('MEDIA_IMAGE', 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest')
param trackingImage = readEnvironmentVariable('TRACKING_IMAGE', 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest')
param trainingImage = readEnvironmentVariable('TRAINING_IMAGE', 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest')
// Sign-in: fill in from your Entra tenant and the app registrations (docs/auth.md).
param authIssuers = ['https://login.microsoftonline.com/9d217897-0196-4c0e-9802-6c99ce386c25/v2.0']
param authClientId = '2b5e0bb2-85d8-4415-b96b-876fa3914eba'
param authApiAudience = 'api://684fb724-5594-46c4-b3fc-8edbc7b291da'
// A monthly cost budget with e-mail warnings (0 = none). GPU time is the cost to watch.
param budgetAmount = 30
param budgetContacts = ['madusanka.wettewa@gmail.com']
// The month the existing budget started. Never change it: Azure refuses a new start date on an existing budget.
param budgetStartDate = '2026-11-01'
// Run work on users' own machines (the connector API, run tokens, the private bundle container). Needs the GitHub secret RUN_TOKEN_SIGNING_KEY in
// the dev environment BEFORE this is deployed (at least 32 random bytes, for example: openssl rand -base64 48).
param enableMachines = true
// The settings store for local runs against dev (workspace profiles dev and dev-remote). Free tier: one per subscription.
param enableAppConfiguration = true
param runTokenSigningKey = readEnvironmentVariable('RUN_TOKEN_SIGNING_KEY', '')
// Signs the video playback tickets. Needs the GitHub secret VIDEO_TICKET_SECRET in this environment (at least 32 random bytes,
// its own value per environment; the deploy workflow stops without it). Setup and rotation: README.md.
param videoTicketSecret = readEnvironmentVariable('VIDEO_TICKET_SECRET', '')
