<#
.SYNOPSIS
  Deploys the whole incident response demo: infrastructure, web app, database, reporting job,
  the incident workflow with its AI agent, and the alert -> workflow wiring.

.EXAMPLE
  ./deploy.ps1 -SubscriptionId <SUBSCRIPTION_ID>

.EXAMPLE
  # Placeholder AI step (no agent), static alert threshold for same-day testing
  ./deploy.ps1 -SubscriptionId <SUBSCRIPTION_ID> -Placeholder -StaticThreshold

.NOTES
  Needs PowerShell 7+, Azure CLI signed in (az login), and model quota for
  gpt-5-mini (GlobalStandard) in the chosen region. Every az call is pinned to
  -SubscriptionId, so the CLI's current default subscription does not matter.
#>
param(
  [Parameter(Mandatory)] [string] $SubscriptionId,
  [string] $ResourceGroup = 'rg-ir-demo',
  [string] $Location = 'eastus2',
  [string] $Prefix = 'irdemo',
  [string] $TeamsWebhookUrl = '',
  [string] $WorkflowName = 'ir-agent',
  [switch] $Placeholder,          # deploy the workflow with the Compose placeholder instead of the Agent
  [switch] $IncludeLiveWorkflow,  # also deploy 'ir-agent-live', a second finished copy to walk through or rebuild on stage
  [switch] $StaticThreshold,      # static alert threshold instead of dynamic (dynamic needs days of history)
  [switch] $SkipApp               # skip the web app code deploy
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$root = $PSScriptRoot
$sub = @('--subscription', $SubscriptionId)
$work = Join-Path ([IO.Path]::GetTempPath()) "irdemo-$([guid]::NewGuid().ToString('N').Substring(0,8))"
New-Item -ItemType Directory -Path $work | Out-Null

function Step($text) { Write-Host "`n==> $text" -ForegroundColor Cyan }

function Wait-Healthy([string] $url) {
  for ($i = 1; $i -le 30; $i++) {
    try { if ((Invoke-WebRequest $url -SkipHttpErrorCheck -TimeoutSec 15).StatusCode -eq 200) { Write-Host "  healthy: $url"; return } } catch { }
    Start-Sleep 10
  }
  throw "$url did not return HTTP 200. Check the app logs with: az webapp log tail"
}

function Deploy-Infra([string] $triggerUrl) {
  # Parameters go through a JSON file: the trigger URL contains characters that break on the command line.
  $params = @{
    '$schema'      = 'https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#'
    contentVersion = '1.0.0.0'
    parameters     = @{
      prefix              = @{ value = $Prefix }
      useDynamicThreshold = @{ value = -not $StaticThreshold }
      teamsWebhookUrl     = @{ value = $TeamsWebhookUrl }
      logicAppTriggerUrl  = @{ value = $triggerUrl }
    }
  }
  $file = Join-Path $work 'params.json'
  $params | ConvertTo-Json -Depth 5 | Set-Content -Path $file -Encoding utf8
  $out = az deployment group create @sub -g $ResourceGroup -n "irdemo-$(Get-Date -Format yyyyMMddHHmmss)" `
    -f (Join-Path $root 'infra/main.bicep') -p "@$file" --query properties.outputs -o json | ConvertFrom-Json
  Remove-Item $file
  return $out
}

Step "Checking Azure CLI sign-in for subscription $SubscriptionId"
$account = az account show @sub -o json | ConvertFrom-Json
Write-Host "Subscription: $($account.name) ($($account.id)), tenant $($account.tenantId)"

Step "Resource group $ResourceGroup in $Location"
az group create @sub -n $ResourceGroup -l $Location -o none

Step 'Infrastructure, pass 1 (alert not wired to the workflow yet)'
$out = Deploy-Infra ''
$webApp = $out.webAppName.value
$logicApp = $out.logicAppName.value
Write-Host "Web app: $webApp   Logic App: $logicApp"

if (-not $SkipApp) {
  Step 'Web app code'
  $appZip = Join-Path $work 'app.zip'
  Compress-Archive -Path (Join-Path $root 'app/server.js'), (Join-Path $root 'app/package.json') -DestinationPath $appZip
  # No CLI status tracking: on a new site it reports the crash from before the code existed
  # ('node server.js' with no server.js) as a failed deploy. Check /health instead.
  az webapp deploy @sub -g $ResourceGroup -n $webApp --src-path $appZip --type zip --track-status false -o none
  Wait-Healthy "https://$webApp.azurewebsites.net/health"
}

Step 'Fix catalog (agent/fix-catalog.json into the fixcatalog table)'
& (Join-Path $root 'load-fix-catalog.ps1') -SubscriptionId $SubscriptionId -ResourceGroup $ResourceGroup -Prefix $Prefix

Step "Workflow '$WorkflowName' ($(if ($Placeholder) { 'placeholder AI step' } else { 'with the Agent' }))"
$pkg = Join-Path $work 'logicapp'
New-Item -ItemType Directory -Path (Join-Path $pkg $WorkflowName) | Out-Null
Copy-Item (Join-Path $root 'logicapp/host.json'), (Join-Path $root 'logicapp/connections.json') $pkg
$wfFile = if ($Placeholder) { 'agent/workflow-placeholder.json' } else { 'agent/workflow.json' }
Copy-Item (Join-Path $root $wfFile) (Join-Path $pkg "$WorkflowName/workflow.json")
if ($IncludeLiveWorkflow) {
  New-Item -ItemType Directory -Path (Join-Path $pkg 'ir-agent-live') | Out-Null
  Copy-Item (Join-Path $root 'agent/workflow.json') (Join-Path $pkg 'ir-agent-live/workflow.json')
}
$laZip = Join-Path $work 'logicapp.zip'
Compress-Archive -Path (Join-Path $pkg '*') -DestinationPath $laZip
az logicapp deployment source config-zip @sub -g $ResourceGroup -n $logicApp --src $laZip -o none

# Creating the container also starts it, so do this while the alert is not wired to the workflow.
Step 'Reporting job (deployed, then stopped)'
az deployment group create @sub -g $ResourceGroup -n reporting-job -f (Join-Path $root 'infra/job.bicep') `
  -p cosmosAccountName=$($out.cosmosAccountName.value) logicAppName=$logicApp -o none
az container stop @sub -g $ResourceGroup -n reporting-job -o none

Step 'Reading the workflow trigger URL'
$callbackUri = "https://management.azure.com/subscriptions/$SubscriptionId/resourceGroups/$ResourceGroup/providers/Microsoft.Web/sites/$logicApp" +
  "/hostruntime/runtime/webhooks/workflow/api/management/workflows/$WorkflowName/triggers/When_an_alert_fires/listCallbackUrl?api-version=2018-11-01"
$triggerUrl = $null
for ($i = 1; $i -le 12 -and -not $triggerUrl; $i++) {
  try {
    $PSNativeCommandUseErrorActionPreference = $false
    $triggerUrl = az rest @sub --method post --uri $callbackUri --query value -o tsv 2>$null
  } finally { $PSNativeCommandUseErrorActionPreference = $true }
  if (-not $triggerUrl) { Write-Host "  workflow runtime still starting, retry $i/12 in 15s"; Start-Sleep 15 }
}
if (-not $triggerUrl) { throw "Could not read the trigger URL. Open $WorkflowName in the portal, check it saved without errors, and rerun." }

$workflowsUri = $callbackUri -replace '/workflows/.*$', '/workflows?api-version=2018-11-01'
foreach ($wf in (az rest @sub --method get --uri $workflowsUri -o json | ConvertFrom-Json)) {
  if ($wf.health.state -ne 'Healthy') { throw "Workflow $($wf.name) was rejected: $($wf.health.errorMessage.error.message)" }
  Write-Host "  workflow $($wf.name): Healthy"
}

Step 'Infrastructure, pass 2 (action group calls the workflow)'
$out = Deploy-Infra $triggerUrl

Remove-Item -Recurse -Force $work
Step 'Done'
[pscustomobject]@{
  Subscription        = $SubscriptionId
  ResourceGroup       = $ResourceGroup
  WebApp              = $webApp
  WebAppUrl           = $out.webAppUrl.value
  LogicApp            = $logicApp
  Workflow            = $WorkflowName
  AlertRule           = $out.alertRuleName.value
  WorkspaceResourceId = $out.workspaceResourceId.value
} | Format-List | Out-String | Write-Host
Write-Host 'The trigger URL is a secret. Get it again with:' -ForegroundColor Yellow
Write-Host "  az rest --subscription $SubscriptionId --method post --uri '$callbackUri' --query value -o tsv"
if (-not $StaticThreshold) {
  Write-Host 'Dynamic thresholds need history: send steady traffic for several days before relying on the alert.' -ForegroundColor Yellow
}
