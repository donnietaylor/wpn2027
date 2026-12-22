# Automating Incident Response with Azure AI

Workplace Ninjas US 2027 · Donnie

Incident response is slow because it waits for the right person to be awake. This session builds a pipeline that **detects** an anomaly, **finds the root cause** with an AI agent, **runs an allow-listed fix**, **verifies** it worked, and only pages a human when it is unsure or the fix did not hold.

## Architecture

```mermaid
flowchart LR
    A[1 Signal<br/>App Service + App Insights<br/>to Log Analytics] --> B[2 Detect<br/>Log search alert<br/>dynamic threshold]
    B -->|action group<br/>common alert schema| C[3 Reason<br/>Logic Apps agent<br/>+ Azure OpenAI]
    C --> D{4 Gate<br/>high confidence?<br/>allow-listed?}
    D -->|yes| E[5 Act<br/>stop the container<br/>that caused it]
    E --> F{6 Verify<br/>HTTP 200 for 30 seconds?}
    F -->|yes| G[7 Record<br/>close alert, audit row,<br/>Teams summary]
    D -->|no| H[Human on Teams]
    F -->|no| H
```

Only step 3 uses AI. The agent has read-only tools; every change runs through deterministic Logic Apps steps behind the gate.

## The demo incident

A small web app reads its products from Cosmos DB. A separate container, `reporting-job`, writes large reports to the same database and uses up its throughput. The database starts refusing the app's reads (HTTP 429) and the app returns HTTP 500. Nothing about the app itself is wrong or has changed.

The agent is not told any of this. It gets an alert that says the web app is failing, and has to work back to the job.

```powershell
az container start --subscription <SUBSCRIPTION_ID> -g rg-ir-demo -n reporting-job   # break it
az container stop  --subscription <SUBSCRIPTION_ID> -g rg-ir-demo -n reporting-job   # reset by hand
```

The alert needs requests to count, so send the site steady traffic (about one request a second).

## What's in this folder

| Path | What it is |
| --- | --- |
| `slides/` | The session deck |
| `infra/main.bicep` | Everything the demo runs on: Log Analytics, Application Insights, web app, Cosmos DB database, Azure OpenAI, Logic Apps Standard with a managed identity and least-privilege roles, alert rule, action group, audit table |
| `infra/metric-alert.bicep` | A second alert rule: an Azure Monitor metric alert with a dynamic threshold on the web app's `Http5xx` metric. It has no action group, so it does not start the workflow |
| `app/` | The demo web app. It returns HTTP 500 when the database refuses its reads |
| `job/`, `infra/job.bicep` | The reporting job that overloads the database. Deployed stopped |
| `kql/` | The anomaly query, the alert rule query, the agent tool queries and the audit queries |
| `deploy.ps1` | One-command deploy of everything below |
| `agent/workflow.json` | The incident workflow (Logic Apps Standard autonomous agent workflow): trigger, Agent with read-only tools, gate, remediation, verify, close, Teams, audit |
| `agent/workflow-placeholder.json` | Same workflow with a fixed verdict in place of the Agent, for testing without AI or building the agent by hand from nothing |
| `agent/gen_workflow.py` | Generates both workflow files |
| `agent/fix-catalog.json`, `load-fix-catalog.ps1` | The fix catalog: 30 fixes across 10 apps (only one is wired up to run). Loaded into a `fixcatalog` table in the Logic App's storage account; the agent searches it and picks one fix, the gate decides whether it runs |
| `logicapp/` | `host.json` and `connections.json` (Azure OpenAI over managed identity) for the Logic App |
| `agent/` (other files) | System prompt, tool definitions, verdict schema, and the step-by-step build guide |

## Deploy it

Prerequisites: an Azure subscription, PowerShell 7+, Azure CLI with Bicep (`az bicep install`), and quota for the model in `main.bicep` (default `gpt-5-mini`, GlobalStandard) in your region.

One command deploys the infrastructure, the web app, the stopped reporting job, the incident workflow with its agent, and wires the alert to the workflow:

```powershell
az login
./deploy.ps1 -SubscriptionId <SUBSCRIPTION_ID>                       # resource group rg-ir-demo in eastus2
./deploy.ps1 -SubscriptionId <SUBSCRIPTION_ID> -Location southcentralus -StaticThreshold
```

Every `az` call in the script is pinned to `-SubscriptionId`, so it never lands in whichever subscription your CLI happens to default to. Useful switches: `-Placeholder` deploys the workflow without AI (fixed low-confidence verdict), `-IncludeLiveWorkflow` adds `ir-agent-live`, a second finished copy you can take apart and rebuild without touching the one the alert calls, `-TeamsWebhookUrl` turns on Teams cards.

<details><summary>What the script does, if you want to run it by hand</summary>

1. `az group create` and `az deployment group create -f infra/main.bicep` with `logicAppTriggerUrl` empty.
2. `az webapp deploy` of `app/`.
3. Zips `logicapp/host.json`, `logicapp/connections.json` and `agent/workflow.json` (as `ir-agent/workflow.json`) and runs `az logicapp deployment source config-zip`.
4. Deploys `infra/job.bicep`, then stops the container (creating it also starts it).
5. Runs `load-fix-catalog.ps1`: copies `agent/fix-catalog.json` into the `fixcatalog` table (with a short-lived SAS from the account key, so you need no data role) and removes rows no longer in the file.
6. Reads the trigger URL with `az rest --method post` on `.../hostruntime/runtime/webhooks/workflow/api/management/workflows/ir-agent/triggers/When_an_alert_fires/listCallbackUrl?api-version=2018-11-01`.
7. Redeploys `main.bicep` with that URL so the action group calls the workflow.

</details>

The workflow is generated by `agent/gen_workflow.py` from the KQL files, the system prompt and the verdict schema. Edit those, then run `python agent/gen_workflow.py` (and `--placeholder`) to regenerate.

**Give the alert time to learn.** Dynamic thresholds learn from history. Send steady traffic to the app for several days before you rely on the alert. If you want results today, deploy with `-StaticThreshold`: it alerts on more than 10 failed requests in 5 minutes and checks every minute.

## Guardrails before production

1. **Allow-list.** The agent only picks a fix from the catalog; it never makes changes itself. A fix runs only if its catalog row says it may run without a human and is wired up, its target matches, its action is in `IR_ALLOWED_ACTIONS`, and the target is in `IR_STOPPABLE_CONTAINERS`.
2. **Confidence gate.** Weak or conflicting evidence goes to a human.
3. **Least privilege.** The managed identity can control one container (`reporting-job`), close alerts in the resource group, and read.
4. **Rate limit.** `IR_MAX_ACTIONS_PER_HOUR` stops a runaway loop.
5. **Kill switch.** Set `IR_KILL_SWITCH=true` on the Logic App to stop every action.
6. **Audit trail.** Every alert, verdict, action and outcome lands in `IncidentAudit_CL`.

## Start on Monday

1. Pick one noisy alert.
2. Turn on the common alert schema in its action group.
3. Wire a read-only agent that posts a root-cause guess to Teams (keep `IR_ALLOWED_ACTIONS` empty).
4. Write your runbooks into the fix catalog. Mark one fix `autonomous` and `connected` after two weeks of correct picks.

## Service status

Checked December 2026. Recheck before you build: log search alerts with dynamic thresholds are generally available (June 2026); Logic Apps agent workflows on the Consumption plan are in preview; the Azure Copilot Observability Agent's autonomous operations are in public preview.

## References

- [Create autonomous agent workflows in Azure Logic Apps](https://learn.microsoft.com/azure/logic-apps/create-autonomous-agent-workflows)
- [Agent workflows concepts](https://learn.microsoft.com/azure/logic-apps/agent-workflows-concepts)
- [Common alert schema](https://learn.microsoft.com/azure/azure-monitor/alerts/alerts-common-schema)
- [scheduledQueryRules Bicep reference](https://learn.microsoft.com/azure/templates/microsoft.insights/scheduledqueryrules)
- [Detect anomalies with KQL in Azure Monitor](https://learn.microsoft.com/azure/azure-monitor/logs/kql-machine-learning-azure-monitor)
- [Observability Agent autonomous operations](https://learn.microsoft.com/azure/azure-monitor/aiops/observability-agent-autonomous-operations)
