// The reporting job that overloads the database. deploy.ps1 deploys it and stops it straight away.
//   break:  az container start -g <rg> -n reporting-job --subscription <SUBSCRIPTION_ID>
//   reset:  az container stop  -g <rg> -n reporting-job --subscription <SUBSCRIPTION_ID>
param location string = resourceGroup().location
param cosmosAccountName string
param logicAppName string

resource cosmos 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' existing = { name: cosmosAccountName }
resource logicApp 'Microsoft.Web/sites@2023-12-01' existing = { name: logicAppName }

resource job 'Microsoft.ContainerInstance/containerGroups@2023-05-01' = {
  name: 'reporting-job'
  location: location
  identity: { type: 'SystemAssigned' }
  properties: {
    osType: 'Linux'
    restartPolicy: 'Never'
    containers: [
      {
        name: 'job'
        properties: {
          image: 'mcr.microsoft.com/azurelinux/base/nodejs:20'
          command: [ 'node', '/job/job.js' ]
          environmentVariables: [ { name: 'COSMOS_ENDPOINT', value: cosmos.properties.documentEndpoint } ]
          resources: { requests: { cpu: json('0.5'), memoryInGB: json('0.5') } }
          volumeMounts: [ { name: 'code', mountPath: '/job', readOnly: true } ]
        }
      }
    ]
    volumes: [ { name: 'code', secret: { 'job.js': loadFileAsBase64('../job/job.js') } } ]
  }
}

// Read and write data in this Cosmos DB account (Cosmos DB Built-in Data Contributor)
resource jobData 'Microsoft.DocumentDB/databaseAccounts/sqlRoleAssignments@2024-05-15' = {
  parent: cosmos
  name: guid(cosmos.id, job.id, 'data')
  properties: {
    principalId: job.identity.principalId
    roleDefinitionId: '${cosmos.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002'
    scope: cosmos.id
  }
}

// The Logic App can control this one container and no other (Azure Container Instances Contributor)
resource stopJob 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(job.id, logicApp.id, 'aci-contributor')
  scope: job
  properties: {
    principalId: logicApp.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '5d977122-f97e-4b4d-a52f-6b43003ddb4d')
  }
}
