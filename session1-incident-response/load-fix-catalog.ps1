<#
.SYNOPSIS
  Loads agent/fix-catalog.json into the 'fixcatalog' table in the Logic App's storage account.
  Rows are upserted, and rows no longer in the file are deleted, so the table always matches the file.
  Uses the storage account key (through a short-lived SAS), so it needs no data-plane role.

.EXAMPLE
  ./load-fix-catalog.ps1 -SubscriptionId <SUBSCRIPTION_ID>
#>
param(
  [Parameter(Mandatory)] [string] $SubscriptionId,
  [string] $ResourceGroup = 'rg-ir-demo',
  [string] $Prefix = 'irdemo'
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$sub = @('--subscription', $SubscriptionId)

function Get-Name([string] $type, [string] $pattern) {
  $name = az resource list @sub -g $ResourceGroup --resource-type $type --query "[?starts_with(name, '$pattern')].name | [0]" -o tsv
  if (-not $name) { throw "No $type starting with '$pattern' in $ResourceGroup" }
  $name
}
$storage = Get-Name 'Microsoft.Storage/storageAccounts' "$($Prefix)st"
$names = @{
  '{webApp}'   = Get-Name 'Microsoft.Web/sites' "$Prefix-web-"
  '{database}' = Get-Name 'Microsoft.DocumentDB/databaseAccounts' "$Prefix-cosmos-"
}

$key = az storage account keys list @sub -g $ResourceGroup -n $storage --query '[0].value' -o tsv
$expiry = (Get-Date).ToUniversalTime().AddMinutes(30).ToString('yyyy-MM-ddTHH:mmZ')
$sas = az storage table generate-sas --account-name $storage --account-key $key -n fixcatalog --permission raud --expiry $expiry -o tsv
$base = "https://$storage.table.core.windows.net"
$headers = @{ 'x-ms-version' = '2020-12-06'; Accept = 'application/json;odata=nometadata' }

$fixes = (Get-Content (Join-Path $PSScriptRoot 'agent/fix-catalog.json') -Raw | ConvertFrom-Json).fixes
foreach ($f in $fixes) {
  $target = $f.target
  foreach ($k in $names.Keys) { $target = $target.Replace($k, $names[$k]) }
  $entity = [ordered]@{
    PartitionKey = 'fix'; RowKey = $f.id; App = $f.app; Symptom = $f.symptom; WhenNotToUse = $f.whenNotToUse; Fix = $f.fix; Action = $f.action
    Target = $target; Risk = $f.risk; Autonomous = [bool] $f.autonomous; Connected = [bool] $f.connected
  }
  Invoke-RestMethod -Method Put -Uri "$base/fixcatalog(PartitionKey='fix',RowKey='$($f.id)')?$sas" -Headers $headers `
    -ContentType 'application/json' -Body ($entity | ConvertTo-Json -Compress) | Out-Null
}

$ids = $fixes.id
$stale = (Invoke-RestMethod "$base/fixcatalog()?$sas&`$select=RowKey" -Headers $headers).value | Where-Object { $_.RowKey -notin $ids }
foreach ($row in $stale) {
  Invoke-RestMethod -Method Delete -Uri "$base/fixcatalog(PartitionKey='fix',RowKey='$($row.RowKey)')?$sas" -Headers ($headers + @{ 'If-Match' = '*' }) | Out-Null
}
$connected = @($fixes | Where-Object connected).id -join ', '
Write-Host "Fix catalog: $($fixes.Count) fixes across $(@($fixes.app | Sort-Object -Unique).Count) apps loaded into $storage/fixcatalog ($(@($stale).Count) stale removed). Connected: $connected"
