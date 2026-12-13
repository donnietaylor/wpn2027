# Automating Incident Response with Azure AI

Workplace Ninjas US 2027 · Donnie

Incident response is slow because it waits for the right person to be awake. This session builds a pipeline that **detects** an anomaly, **finds the root cause** with an AI agent, **runs an allow-listed fix**, **verifies** it worked, and only pages a human when it is unsure or the fix did not hold.

## Architecture

```mermaid
flowchart LR
    A[1 Signal<br/>App Service + App Insights<br/>to Log Analytics] --> B[2 Detect<br/>Log search alert<br/>dynamic threshold]
    B -->|action group<br/>common alert schema| C[3 Reason<br/>Logic Apps agent<br/>+ Azure OpenAI]
    C --> D{4 Gate<br/>high confidence?<br/>allow-listed?}
    D -->|yes| E[5 Act<br/>restart / swap slot /<br/>restore setting]
    E --> F{6 Verify<br/>failure rate normal?}
    F -->|yes| G[7 Record<br/>close alert, audit row,<br/>Teams summary]
    D -->|no| H[Human on Teams]
    F -->|no| H
```

Only step 3 uses AI. The agent has read-only tools; every change runs through deterministic Logic Apps steps behind the gate.

## What's in this folder

| Path | What it is |
| --- | --- |
| `slides/` | The session deck |
| `infra/main.bicep` | Everything the demo runs on: Log Analytics, Application Insights, web app with staging slot, Azure OpenAI, Logic Apps Standard with a managed identity and least-privilege roles, alert rule, action group, audit table |
| `app/` | The demo web app. It fails with HTTP 500 when its `APP_CONFIG` setting is invalid |
| `kql/` | The anomaly query, the alert rule query, the agent tool queries, the verify query and the audit queries |
| `agent/workflow.json` | The incident workflow: trigger, gate, remediation, verify, close, Teams, audit. The AI step is a placeholder you replace with the Agent action |
| `agent/` (other files) | System prompt, tool definitions, verdict schema, and the step-by-step build guide |

## Deploy it

Prerequisites: an Azure subscription, Azure CLI with Bicep, and quota for the model in `main.bicep` (default `gpt-4o-mini`, GlobalStandard) in your region.

```bash
az group create -n rg-ir-demo -l eastus2
az deployment group create -g rg-ir-demo -f infra/main.bicep -p infra/main.bicepparam

# Deploy the app to production and to the staging slot (staging holds the known-good config)
cd app && zip -r ../app.zip server.js package.json && cd ..
az webapp deploy -g rg-ir-demo -n <webAppName> --src-path app.zip --type zip
az webapp deploy -g rg-ir-demo -n <webAppName> --slot staging --src-path app.zip --type zip
```

Then follow [agent/build-guide.md](agent/build-guide.md) to create the workflow, wire the action group to it, and add the agent.

**Give the alert time to learn.** Dynamic thresholds learn from history. Send steady traffic to the app for several days before you rely on the alert. If you want results today, deploy with `useDynamicThreshold=false`.

## Guardrails before production

1. **Allow-list.** The agent can only pick from named actions; it never makes free-form changes.
2. **Confidence gate.** Weak or conflicting evidence goes to a human.
3. **Least privilege.** The managed identity is scoped to one web app for changes, plus read access for logs and changes.
4. **Rate limit.** `IR_MAX_ACTIONS_PER_HOUR` stops a runaway loop.
5. **Kill switch.** Set `IR_KILL_SWITCH=true` on the Logic App to stop every action.
6. **Audit trail.** Every alert, verdict, action and outcome lands in `IncidentAudit_CL`.

## Start on Monday

1. Pick one noisy alert.
2. Turn on the common alert schema in its action group.
3. Wire a read-only agent that posts a root-cause guess to Teams (keep `IR_ALLOWED_ACTIONS` empty).
4. Turn on one action after two weeks of correct guesses.

## Service status

Checked December 2026. Recheck before you build: log search alerts with dynamic thresholds are generally available (June 2026); Logic Apps agent workflows on the Consumption plan are in preview; the Azure Copilot Observability Agent's autonomous operations are in public preview.

## References

- [Create autonomous agent workflows in Azure Logic Apps](https://learn.microsoft.com/azure/logic-apps/create-autonomous-agent-workflows)
- [Agent workflows concepts](https://learn.microsoft.com/azure/logic-apps/agent-workflows-concepts)
- [Common alert schema](https://learn.microsoft.com/azure/azure-monitor/alerts/alerts-common-schema)
- [scheduledQueryRules Bicep reference](https://learn.microsoft.com/azure/templates/microsoft.insights/scheduledqueryrules)
- [Detect anomalies with KQL in Azure Monitor](https://learn.microsoft.com/azure/azure-monitor/logs/kql-machine-learning-azure-monitor)
- [Observability Agent autonomous operations](https://learn.microsoft.com/azure/azure-monitor/aiops/observability-agent-autonomous-operations)
