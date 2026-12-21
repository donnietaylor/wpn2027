# Agent tools

The agent gets three **read-only** tools. It cannot change anything. Remediation actions run after the agent, inside the **Gate** condition in `workflow.json`, and only for allow-listed actions.

Each tool is a few HTTP actions using the Logic App's managed identity. `workflow.json` already contains them. To build them by hand, open the Agent action in the designer, select **Add tool**, give it the name and description below, and add the actions. None of the tools takes agent parameters. Tools that read settings or logs end with a Compose that keeps only what the model needs. App settings like `IR_WORKSPACE_ID` are created by `infra/main.bicep`.

## query_failed_requests

**Description:** Returns failed requests from the last 30 minutes grouped by result code and operation, with sample error messages.

| HTTP setting | Value |
| --- | --- |
| Method | `POST` |
| URI | `https://api.loganalytics.io/v1/workspaces/@{appsetting('IR_WORKSPACE_ID')}/query` |
| Body | `{"query": "<contents of kql/03-agent-failed-requests-tool.kql>"}` |
| Authentication | Managed identity, audience `https://api.loganalytics.io` |

## list_recent_changes

**Description:** Lists changes to the web app in the last 2 hours: Azure Activity Log operations (who changed what, for example app settings writes, restarts, slot swaps) and Azure Resource Graph property changes.

The Activity Log is the strong signal for the demo break: `az webapp config appsettings set` shows up as `Microsoft.Web/sites/config/write` with the caller. Resource Graph change history does not always include app settings.

1. `GET https://management.azure.com/subscriptions/<sub>/providers/Microsoft.Insights/eventtypes/management/values` with `api-version=2015-04-01`, `$filter=eventTimestamp ge '<2 hours ago>' and eventTimestamp le '<now>' and resourceGroupName eq '<rg>'` and `$select=eventTimestamp,operationName,caller,status,resourceId`. Subscription and resource group come from `IR_TARGET_WEBAPP_ID`.
2. Filter array: keep entries whose `resourceId` starts with the web app ID.
3. Select: time, operation, status, caller, resourceId.
4. `POST https://management.azure.com/providers/Microsoft.ResourceGraph/resources?api-version=2024-04-01` with `{"subscriptions": ["<sub>"], "query": "<kql/04-agent-recent-changes-tool.kql with <webAppId> replaced by @{appsetting('IR_TARGET_WEBAPP_ID')}>"}`.
5. Compose: `{"activityLog": <step 3>, "resourceChanges": <step 4 data>}`.

All HTTP actions use managed identity with audience `https://management.azure.com` (Reader on the resource group).

## compare_app_config

**Description:** Returns the APP_CONFIG setting from the production slot and the staging slot so they can be compared.

Two HTTP actions, then a Compose that returns only `APP_CONFIG` (the model never sees other settings or secrets):

1. `POST https://management.azure.com@{appsetting('IR_TARGET_WEBAPP_ID')}/config/appsettings/list?api-version=2023-12-01`
2. `POST https://management.azure.com@{appsetting('IR_TARGET_WEBAPP_ID')}/slots/staging/config/appsettings/list?api-version=2023-12-01`
3. Compose:

```json
{
  "production": "@{body('List_production_settings')?['properties']?['APP_CONFIG']}",
  "staging": "@{body('List_staging_settings')?['properties']?['APP_CONFIG']}"
}
```

Both HTTP actions use managed identity with audience `https://management.azure.com`.

> Keep the agent to about 10 tools or fewer per agent loop, as the Logic Apps docs recommend.
