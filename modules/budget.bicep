// A monthly cost budget on the resource group, with e-mail warnings before and when it is passed. GPU time is the cost that can
// surprise: a stuck run keeps a GPU busy until its timeout, so warn early.
param name string
@description('Monthly amount in the subscription currency.')
@minValue(1)
param amount int
@description('E-mail addresses that get the warnings.')
param contactEmails array
@description('First day of the month the budget starts, as YYYY-MM-01. Azure refuses to change it on an existing budget, so it is a fixed value.')
@minLength(10)
@maxLength(10)
param startDate string

resource budget 'Microsoft.Consumption/budgets@2023-05-01' = {
  name: name
  properties: {
    category: 'Cost'
    amount: amount
    timeGrain: 'Monthly'
    timePeriod: {
      startDate: startDate
    }
    notifications: {
      actual80: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 80
        thresholdType: 'Actual'
        contactEmails: contactEmails
      }
      actual100: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 100
        thresholdType: 'Actual'
        contactEmails: contactEmails
      }
      forecast100: {
        enabled: true
        operator: 'GreaterThan'
        threshold: 100
        thresholdType: 'Forecasted'
        contactEmails: contactEmails
      }
    }
  }
}
