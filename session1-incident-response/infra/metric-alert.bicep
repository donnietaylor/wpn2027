// Azure Monitor metric alert rule with a dynamic threshold on the web app's Http5xx metric.
// No action group: it does not start the workflow. Dynamic thresholds need at least 3 days (and 30 samples)
// of metric data before they fire, so it stays unconnected until it has that.
// Deployed by main.bicep. To deploy only this rule:
//   az deployment group create -g rg-ir-demo --subscription <SUBSCRIPTION_ID> -f metric-alert.bicep -p webAppName=<WEB_APP> alertName=irdemo-http5xx-dynamic

param webAppName string
param alertName string

resource webApp 'Microsoft.Web/sites@2023-12-01' existing = {
  name: webAppName
}

resource http5xxAlert 'Microsoft.Insights/metricAlerts@2018-03-01' = {
  name: alertName
  location: 'global'
  properties: {
    description: 'HTTP 5xx responses above the dynamic threshold. Not connected to an action group.'
    severity: 2
    enabled: true
    scopes: [ webApp.id ]
    evaluationFrequency: 'PT1M'
    windowSize: 'PT5M'
    autoMitigate: true
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.MultipleResourceMultipleMetricCriteria'
      allOf: [
        {
          criterionType: 'DynamicThresholdCriterion'
          name: 'Http5xx'
          metricNamespace: 'Microsoft.Web/sites'
          metricName: 'Http5xx'
          timeAggregation: 'Total'
          operator: 'GreaterThan'
          alertSensitivity: 'Medium'
          failingPeriods: {
            numberOfEvaluationPeriods: 1
            minFailingPeriodsToAlert: 1
          }
        }
      ]
    }
    actions: []
  }
}

output alertRuleName string = http5xxAlert.name
