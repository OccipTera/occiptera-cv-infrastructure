// Smallest Azure Cache for Redis: cache, live log/progress streams, rate limits.
param name string
param location string
@allowed(['Basic', 'Standard'])
param skuName string = 'Basic'
param capacity int = 0

resource redis 'Microsoft.Cache/redis@2024-03-01' = {
  name: name
  location: location
  properties: {
    sku: { name: skuName, family: 'C', capacity: capacity }
    minimumTlsVersion: '1.2'
    enableNonSslPort: false
    redisConfiguration: {
      // Streams are capped per job (MAXLEN); never evict silently.
      'maxmemory-policy': 'noeviction'
    }
  }
}

output hostName string = redis.properties.hostName
output sslPort int = redis.properties.sslPort
