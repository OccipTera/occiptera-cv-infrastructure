// Static Web App (Free) hosting the SPA.
param name string
@description('Static Web Apps are available in a limited set of regions.')
param location string = 'eastus2'

resource swa 'Microsoft.Web/staticSites@2023-12-01' = {
  name: name
  location: location
  sku: { name: 'Free', tier: 'Free' }
  properties: {}
}

output defaultHostname string = swa.properties.defaultHostname
