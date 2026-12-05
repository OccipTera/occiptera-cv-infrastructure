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
// Required when the budget is on: the first day of the month it is created in, as YYYY-MM-01. Keep that value from then on:
// Azure refuses a new start date on an existing budget.
param budgetStartDate = ''
// Run work on users' own machines. Off until the connector exists; then set true and add the GitHub secret RUN_TOKEN_SIGNING_KEY
// (at least 32 random bytes, for example: openssl rand -base64 48).
param enableMachines = false
param runTokenSigningKey = readEnvironmentVariable('RUN_TOKEN_SIGNING_KEY', '')
// Signs the video playback tickets. Needs the GitHub secret VIDEO_TICKET_SECRET in this environment (at least 32 random bytes,
// its own value per environment; the deploy workflow stops without it). Setup and rotation: README.md.
param videoTicketSecret = readEnvironmentVariable('VIDEO_TICKET_SECRET', '')
