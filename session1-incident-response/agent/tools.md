# Agent tools

The agent gets three **read-only** tools. It cannot change anything. Remediation actions run after the agent, inside the **Gate** condition in `workflow.json`, and only for allow-listed actions.

Each tool is one or two HTTP actions using the Logic App's managed identity. In the designer, open the Agent action, select **Add tool**, give it the name and description below, and add the HTTP action(s). App settings like `IR_WORKSPACE_ID` are created by `infra/main.bicep`.

## query_failed_requests

**Description:** Returns failed requests from the last 30 minutes grouped by result code and operation, with sample error messages.

| HTTP setting | Value |
| --- | --- |
| Method | `POST` |
| URI | `https://api.loganalytics.io/v1/workspaces/@{appsetting('IR_WORKSPACE_ID')}/query` |
| Body | `{"query": "<contents of kql/03-agent-failed-requests-tool.kql>"}` |
| Authentication | Managed identity, audience `https://api.loganalytics.io` |

## list_recent_changes

**Description:** Lists Azure resource changes to the web app in the last 2 hours from Azure Resource Graph.

| HTTP setting | Value |
| --- | --- |
| Method | `POST` |
| URI | `https://management.azure.com/providers/Microsoft.ResourceGraph/resources?api-version=2024-04-01` |
| Body | `{"query": "<contents of kql/04-agent-recent-changes-tool.kql with <webAppId> replaced by @{appsetting('IR_TARGET_WEBAPP_ID')}>"}` (without `subscriptions`, it queries every subscription the identity can read) |
| Authentication | Managed identity, audience `https://management.azure.com` |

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
