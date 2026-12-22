# Agent tools

The agent gets six **read-only** tools. It cannot change anything. The fix runs after the agent, inside the **Gate** condition in `workflow.json`.

Each tool is a few HTTP actions using the Logic App's managed identity. `workflow.json` already contains them; `gen_workflow.py` is the source. To build one by hand, open the Agent action in the designer, select **Add tool**, give it the name and description, and add the actions.

| Tool | What it returns | How |
| --- | --- | --- |
| `get_log_summary` | Errors, warnings and events from every service in the last 10 minutes, grouped | Log Analytics query, `kql/03-agent-log-summary-tool.kql` |
| `get_database_health` | Cosmos DB throughput used, request units by collection, requests by status code, and who called the database | Azure Monitor metrics (`NormalizedRUConsumption`, `TotalRequestUnits`, `TotalRequests`) plus `kql/04-agent-database-callers-tool.kql` |
| `list_recent_changes` | Completed Azure operations in the resource group in the last 20 minutes | Activity Log API |
| `list_resources` | Name and type of every resource in the group | Resource Manager API |
| `find_fixes` | Every fix in the fix catalog for one app (or all apps if the name is empty or unknown): id, symptom, when not to use it, what it does, target, risk | Storage Tables read of `fixcatalog` (loaded from `fix-catalog.json`). Whether a fix may run is hidden from the agent |
| `get_container_state` | Whether one container is running and when it started. Takes `containerName` | Container Instances API |

Authentication is managed identity: audience `https://api.loganalytics.io` for log queries, `https://storage.azure.com` for the fix catalog (Storage Table Data Reader on that one table), `https://management.azure.com` for the rest.

The tools return what a person on call would look at. None of them, and nothing in the system prompt, names the cause.

> Keep the agent to about 10 tools or fewer per agent loop, as the Logic Apps docs recommend.
