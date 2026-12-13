using './main.bicep'

param prefix = 'irdemo'
param useDynamicThreshold = true
// After building the workflow, paste its HTTP trigger URL here (or pass it on the command line) and redeploy.
param logicAppTriggerUrl = ''
