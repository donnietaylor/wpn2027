// Automating Incident Response with Azure AI - reference environment
// Deploys: Log Analytics, Application Insights, a demo web app, a Cosmos DB database,
// Azure OpenAI, Logic Apps Standard (managed identity), a log search alert rule,
// an action group, and an audit table with a data collection rule.
//
// Deploy everything (infra, app, workflow, action group wiring) with ../deploy.ps1.
// By hand:
//   az group create -n rg-ir-demo -l eastus2 --subscription <SUBSCRIPTION_ID>
//   az deployment group create -g rg-ir-demo --subscription <SUBSCRIPTION_ID> -f main.bicep -p main.bicepparam
//
// Two-phase: the action group needs the workflow's trigger URL, which exists only after
// the workflow is deployed. Deploy once with logicAppTriggerUrl empty, deploy the workflow,
// then redeploy with the trigger URL. deploy.ps1 does both passes.

targetScope = 'resourceGroup'

@description('Short prefix for resource names (3-8 lowercase letters/numbers).')
@minLength(3)
@maxLength(8)
param prefix string = 'irdemo'

param location string = resourceGroup().location

@description('Region for Azure OpenAI, if different from the main region.')
param openAiLocation string = location

@description('Model deployed for the agent. Check regional availability before the event.')
param modelName string = 'gpt-5-mini'
param modelVersion string = '2025-08-07'
param modelCapacity int = 50

@description('Use a dynamic threshold (true) or a static threshold (false) on the alert rule.')
param useDynamicThreshold bool = true

@description('true: the service anomaly alert is on and the failed-requests alert is off. false: the reverse. Never both, or one incident starts two runs. The anomaly alert needs about 6 hours of steady traffic before it is reliable.')
param anomalyAlert bool = false

@description('Static threshold: failed requests per 5 minutes. Used only when useDynamicThreshold is false.')
param staticThreshold int = 10

@description('Teams channel webhook URL (Teams Workflows "Post to a channel when a webhook request is received"). Optional.')
@secure()
param teamsWebhookUrl string = ''

@description('HTTP trigger callback URL of the incident workflow. Leave empty on the first deployment.')
@secure()
param logicAppTriggerUrl string = ''

var suffix = uniqueString(resourceGroup().id)
var names = {
  workspace: '${prefix}-law-${suffix}'
  appInsights: '${prefix}-appi-${suffix}'
  webPlan: '${prefix}-web-plan-${suffix}'
  webApp: '${prefix}-web-${suffix}'
  openAi: '${prefix}-aoai-${suffix}'
  storage: take('${prefix}st${suffix}', 24)
  laPlan: '${prefix}-la-plan-${suffix}'
  logicApp: '${prefix}-la-${suffix}'
  actionGroup: '${prefix}-ag'
  alertRule: '${prefix}-failed-requests-anomaly'
  anomalyRule: '${prefix}-service-anomaly'
  dcr: '${prefix}-dcr-audit'
  cosmos: '${prefix}-cosmos-${suffix}'
}

// Built-in role definition IDs
var roles = {
  logAnalyticsReader: '73c42c96-874c-492b-b04d-ab87d138a893'
  monitoringContributor: '749f88d5-cbae-40b8-bcfc-e573ddc772fa'
  reader: 'acdd72a7-3385-48ef-bd42-f606fba81ae7'
  openAiUser: '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
  metricsPublisher: '3913510d-42f4-4e42-8a64-420c390055eb'
  tableDataReader: '76199698-9eea-4c19-bc75-cec21354c6b6'
}

// ---------- Signal ----------
resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: names.workspace
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: names.appInsights
  location: location
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: workspace.id
  }
}

resource webPlan 'Microsoft.Web/serverfarms@2023-12-01' = {
  name: names.webPlan
  location: location
  kind: 'linux'
  sku: { name: 'S1' }
  properties: { reserved: true }
}

var webAppSettings = [
  { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: appInsights.properties.ConnectionString }
  { name: 'ApplicationInsightsAgent_EXTENSION_VERSION', value: '~3' }
  { name: 'COSMOS_ENDPOINT', value: cosmos.properties.documentEndpoint }
  { name: 'SCM_DO_BUILD_DURING_DEPLOYMENT', value: 'false' }
]

resource webApp 'Microsoft.Web/sites@2023-12-01' = {
  name: names.webApp
  location: location
  kind: 'app,linux'
  identity: { type: 'SystemAssigned' }
  properties: {
    serverFarmId: webPlan.id
    httpsOnly: true
    siteConfig: {
      linuxFxVersion: 'NODE|20-lts'
      appCommandLine: 'node server.js'
      alwaysOn: true
      minTlsVersion: '1.2'
      appSettings: webAppSettings
    }
  }
}

// ---------- Database ----------
// 400 RU/s shared by both containers: whatever uses it up starves everything else in the database.
resource cosmos 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' = {
  name: names.cosmos
  location: location
  kind: 'GlobalDocumentDB'
  properties: {
    databaseAccountOfferType: 'Standard'
    locations: [ { locationName: location, failoverPriority: 0 } ]
    consistencyPolicy: { defaultConsistencyLevel: 'Session' }
    disableLocalAuth: true // managed identities only, no keys
  }

  resource shop 'sqlDatabases' = {
    name: 'shop'
    properties: {
      resource: { id: 'shop' }
      options: { throughput: 400 }
    }

    resource products 'containers' = {
      name: 'products'
      properties: { resource: { id: 'products', partitionKey: { paths: [ '/category' ], kind: 'Hash' } } }
    }

    resource reports 'containers' = {
      name: 'reports'
      properties: { resource: { id: 'reports', partitionKey: { paths: [ '/period' ], kind: 'Hash' } } }
    }
  }

  // The web app reads and writes data (Cosmos DB Built-in Data Contributor)
  resource webAppData 'sqlRoleAssignments' = {
    name: guid(cosmos.id, webApp.id, 'data')
    properties: {
      principalId: webApp.identity.principalId
      roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002'
      scope: cosmos.id
    }
  }
}

// One log row per database request: who made it and what it cost (CDBDataPlaneRequests table)
resource cosmosDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: cosmos
  properties: {
    workspaceId: workspace.id
    logAnalyticsDestinationType: 'Dedicated'
    logs: [ { category: 'DataPlaneRequests', enabled: true } ]
  }
}

// HTTP logs as a second signal source (AppServiceHTTPLogs table)
resource webAppDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-log-analytics'
  scope: webApp
  properties: {
    workspaceId: workspace.id
    logs: [
      { category: 'AppServiceHTTPLogs', enabled: true }
      { category: 'AppServiceConsoleLogs', enabled: true }
    ]
  }
}

// ---------- Reason: Azure OpenAI ----------
resource openAi 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: names.openAi
  location: openAiLocation
  kind: 'OpenAI'
  sku: { name: 'S0' }
  properties: {
    customSubDomainName: names.openAi
    publicNetworkAccess: 'Enabled'
  }
}

resource modelDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: openAi
  name: modelName
  sku: {
    name: 'GlobalStandard'
    capacity: modelCapacity
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: modelName
      version: modelVersion
    }
  }
}

// ---------- Record: audit table + DCR (Logs Ingestion API) ----------
resource auditTable 'Microsoft.OperationalInsights/workspaces/tables@2022-10-01' = {
  parent: workspace
  name: 'IncidentAudit_CL'
  properties: {
    schema: {
      name: 'IncidentAudit_CL'
      columns: [
        { name: 'TimeGenerated', type: 'datetime' }
        { name: 'AlertId', type: 'string' }
        { name: 'AlertRule', type: 'string' }
        { name: 'TargetResourceId', type: 'string' }
        { name: 'RootCause', type: 'string' }
        { name: 'Confidence', type: 'string' }
        { name: 'Action', type: 'string' }
        { name: 'Outcome', type: 'string' }
        { name: 'Evidence', type: 'dynamic' }
      ]
    }
    retentionInDays: 30
  }
}

resource auditDcr 'Microsoft.Insights/dataCollectionRules@2023-03-11' = {
  name: names.dcr
  location: location
  kind: 'Direct'
  properties: {
    streamDeclarations: {
      'Custom-IncidentAudit': {
        columns: [
          { name: 'TimeGenerated', type: 'datetime' }
          { name: 'AlertId', type: 'string' }
          { name: 'AlertRule', type: 'string' }
          { name: 'TargetResourceId', type: 'string' }
          { name: 'RootCause', type: 'string' }
          { name: 'Confidence', type: 'string' }
          { name: 'Action', type: 'string' }
          { name: 'Outcome', type: 'string' }
          { name: 'Evidence', type: 'dynamic' }
        ]
      }
    }
    destinations: {
      logAnalytics: [
        { name: 'workspace', workspaceResourceId: workspace.id }
      ]
    }
    dataFlows: [
      {
        streams: [ 'Custom-IncidentAudit' ]
        destinations: [ 'workspace' ]
        transformKql: 'source'
        outputStream: 'Custom-IncidentAudit_CL'
      }
    ]
  }
  dependsOn: [ auditTable ]
}

// ---------- Logic Apps Standard ----------
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: names.storage
  location: location
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    minimumTlsVersion: 'TLS1_2'
    allowBlobPublicAccess: false
  }
}

// The fix catalog: every remediation the workflow knows, across all apps (agent/fix-catalog.json, loaded by deploy.ps1)
resource tableService 'Microsoft.Storage/storageAccounts/tableServices@2023-05-01' = {
  parent: storage
  name: 'default'
}

resource fixTable 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-05-01' = {
  parent: tableService
  name: 'fixcatalog'
}

var storageConnection = 'DefaultEndpointsProtocol=https;AccountName=${storage.name};AccountKey=${storage.listKeys().keys[0].value};EndpointSuffix=${environment().suffixes.storage}'

resource laPlan 'Microsoft.Web/serverfarms@2023-12-01' = {
  name: names.laPlan
  location: location
  sku: {
    name: 'WS1'
    tier: 'WorkflowStandard'
  }
}

resource logicApp 'Microsoft.Web/sites@2023-12-01' = {
  name: names.logicApp
  location: location
  kind: 'functionapp,workflowapp'
  identity: { type: 'SystemAssigned' }
  properties: {
    serverFarmId: laPlan.id
    httpsOnly: true
    siteConfig: {
      netFrameworkVersion: 'v8.0'
      appSettings: [
        { name: 'APP_KIND', value: 'workflowApp' }
        { name: 'FUNCTIONS_EXTENSION_VERSION', value: '~4' }
        { name: 'FUNCTIONS_WORKER_RUNTIME', value: 'dotnet' }
        { name: 'AzureWebJobsStorage', value: storageConnection }
        { name: 'WEBSITE_CONTENTAZUREFILECONNECTIONSTRING', value: storageConnection }
        { name: 'WEBSITE_CONTENTSHARE', value: toLower(names.logicApp) }
        { name: 'AzureFunctionsJobHost__extensionBundle__id', value: 'Microsoft.Azure.Functions.ExtensionBundle.Workflows' }
        { name: 'AzureFunctionsJobHost__extensionBundle__version', value: '[1.*, 2.0.0)' }
        { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: appInsights.properties.ConnectionString }
        // Values the workflow reads with appsetting('...')
        { name: 'IR_TARGET_WEBAPP_ID', value: webApp.id }
        { name: 'IR_WORKSPACE_ID', value: workspace.properties.customerId }
        { name: 'IR_OPENAI_ENDPOINT', value: openAi.properties.endpoint }
        { name: 'IR_OPENAI_DEPLOYMENT', value: modelDeployment.name }
        { name: 'IR_OPENAI_RESOURCE_ID', value: openAi.id } // read by logicapp/connections.json
        { name: 'IR_DCR_ENDPOINT', value: auditDcr.properties.endpoints.logsIngestion }
        { name: 'IR_DCR_IMMUTABLE_ID', value: auditDcr.properties.immutableId }
        { name: 'IR_ALLOWED_ACTIONS', value: 'stopContainer' }
        { name: 'IR_STOPPABLE_CONTAINERS', value: 'reporting-job' } // the only containers the workflow may stop
        { name: 'IR_DATABASE_ID', value: cosmos.id }
        { name: 'IR_MAX_ACTIONS_PER_HOUR', value: '3' }
        { name: 'IR_KILL_SWITCH', value: 'false' } // set to true to stop every remediation action
        { name: 'IR_TEAMS_WEBHOOK_URL', value: teamsWebhookUrl }
        { name: 'IR_FIX_TABLE_URL', value: '${storage.properties.primaryEndpoints.table}${fixTable.name}' } // the fix catalog, read by find_fixes and the gate
      ]
    }
  }
}

// ---------- Least-privilege role assignments for the Logic App identity ----------
resource raWorkspace 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(workspace.id, logicApp.id, roles.logAnalyticsReader)
  scope: workspace
  properties: {
    principalId: logicApp.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.logAnalyticsReader)
  }
}

// Reader on the resource group: the agent's resource, change and metric tools
resource raReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, logicApp.id, roles.reader)
  properties: {
    principalId: logicApp.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.reader)
  }
}

// Monitoring Contributor on the resource group: close alerts after a verified fix
resource raMonitoring 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, logicApp.id, roles.monitoringContributor)
  properties: {
    principalId: logicApp.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.monitoringContributor)
  }
}

resource raOpenAi 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(openAi.id, logicApp.id, roles.openAiUser)
  scope: openAi
  properties: {
    principalId: logicApp.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.openAiUser)
  }
}

resource raDcr 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(auditDcr.id, logicApp.id, roles.metricsPublisher)
  scope: auditDcr
  properties: {
    principalId: logicApp.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.metricsPublisher)
  }
}

// Storage Table Data Reader on the fix catalog table only: the find_fixes tool and the gate read it
resource raFixTable 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(fixTable.id, logicApp.id, roles.tableDataReader)
  scope: fixTable
  properties: {
    principalId: logicApp.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.tableDataReader)
  }
}

// ---------- Detect ----------
resource actionGroup 'Microsoft.Insights/actionGroups@2023-01-01' = {
  name: names.actionGroup
  location: 'global'
  properties: {
    groupShortName: take(prefix, 12)
    enabled: true
    webhookReceivers: empty(logicAppTriggerUrl) ? [] : [
      {
        name: 'incident-workflow'
        serviceUri: logicAppTriggerUrl
        useCommonAlertSchema: true
      }
    ]
  }
}

var failedRequestsQuery = 'AppRequests | where AppRoleName == "${names.webApp}" | where Success == false'

resource alertRule 'Microsoft.Insights/scheduledQueryRules@2026-03-01' = {
  name: names.alertRule
  location: location
  kind: 'LogAlert'
  properties: {
    displayName: 'Failed requests anomaly (${webApp.name})'
    description: 'Failed request count outside its learned normal band. Routed to the incident response workflow.'
    severity: 2
    enabled: !anomalyAlert
    scopes: [ workspace.id ] // AppRequests is the workspace table name; an App Insights scope would need 'requests'
    evaluationFrequency: useDynamicThreshold ? 'PT5M' : 'PT1M'
    windowSize: 'PT5M'
    autoMitigate: false // the workflow closes the alert after a verified fix
    muteActionsDuration: 'PT10M' // failures from before the fix stay in the window for a while; do not start a second run for them
    criteria: {
      allOf: [
        useDynamicThreshold ? {
          query: failedRequestsQuery
          timeAggregation: 'Count'
          criterionType: 'DynamicThresholdCriterion'
          operator: 'GreaterThan'
          alertSensitivity: 'Medium'
          failingPeriods: {
            numberOfEvaluationPeriods: 1
            minFailingPeriodsToAlert: 1
          }
        } : {
          query: failedRequestsQuery
          timeAggregation: 'Count'
          criterionType: 'StaticThresholdCriterion'
          operator: 'GreaterThan'
          threshold: staticThreshold
          failingPeriods: {
            numberOfEvaluationPeriods: 1
            minFailingPeriodsToAlert: 1
          }
        }
      ]
    }
    actions: {
      actionGroups: [ actionGroup.id ]
    }
  }
}

output webAppName string = webApp.name
output cosmosAccountName string = cosmos.name
output webAppUrl string = 'https://${webApp.properties.defaultHostName}'
output logicAppName string = logicApp.name
output workspaceId string = workspace.properties.customerId
output workspaceResourceId string = workspace.id
output alertRuleName string = alertRule.name
output openAiEndpoint string = openAi.properties.endpoint
output actionGroupName string = actionGroup.name

// Learns each service's own normal error rate from the last 6 hours and fires for a service that breaks its pattern
// (series_decompose_anomalies). Payments, email and inventory always log some errors; only a break from their own
// normal counts. One alert per service: the Service dimension tells the workflow which one.
var serviceAnomalyQuery = replace(replace('''
let web = '__WEB__';
let la = '__LA__';
union
  (AppRequests | where AppRoleName == web and Success == false | project TimeGenerated, Service = 'shop'),
  (AppTraces | where SeverityLevel >= 3 and AppRoleName !in (la, web) | project TimeGenerated, Service = AppRoleName)
| make-series Errors = count() default = 0 on TimeGenerated from bin(ago(6h), 1m) to bin(now(), 1m) step 1m by Service
| extend (Anomaly, Score, Baseline) = series_decompose_anomalies(Errors, 3.0, 0, 'linefit')
| mv-expand TimeGenerated to typeof(datetime), Errors to typeof(long), Anomaly to typeof(int), Score to typeof(double)
| where TimeGenerated >= ago(6m) and Anomaly == 1 and Errors >= 6
| summarize FirstAnomaly = min(TimeGenerated), PeakErrorsPerMinute = max(Errors), Score = round(max(Score), 1) by Service
''', '__WEB__', webApp.name), '__LA__', logicApp.name)

resource anomalyRule 'Microsoft.Insights/scheduledQueryRules@2026-03-01' = {
  name: names.anomalyRule
  location: location
  kind: 'LogAlert'
  properties: {
    displayName: 'Service error anomaly'
    description: 'A service is logging errors far outside its own normal pattern. The Service dimension names it. Routed to the incident response workflow.'
    severity: 2
    enabled: anomalyAlert
    scopes: [ workspace.id ]
    evaluationFrequency: 'PT5M' // a 1-minute check cannot use union, which this query needs to watch every service
    windowSize: 'PT5M'
    overrideQueryTimeRange: 'PT6H' // the query learns from 6 hours of history
    autoMitigate: false // the workflow closes the alert after a verified fix
    muteActionsDuration: 'PT10M' // the anomaly stays in the last minutes for a while after the fix; do not start a second run
    criteria: {
      allOf: [
        {
          query: serviceAnomalyQuery
          timeAggregation: 'Count'
          dimensions: [ { name: 'Service', operator: 'Include', values: [ '*' ] } ]
          operator: 'GreaterThan'
          threshold: 0
          failingPeriods: {
            numberOfEvaluationPeriods: 1
            minFailingPeriodsToAlert: 1
          }
        }
      ]
    }
    actions: {
      actionGroups: [ actionGroup.id ]
    }
  }
}
