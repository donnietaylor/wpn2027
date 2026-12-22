# Build the incident workflow

`deploy.ps1` deploys `workflow.json` as the workflow `ir-agent`, with the Agent already in it. This guide explains what is inside, how to rebuild a tool or the whole agent by hand, and how to test.

## What the workflow does

| Step | Action | Notes |
| --- | --- | --- |
| Trigger | `When_an_alert_fires` | HTTP request with the common alert schema, called by the action group |
| Filter | `Only_fired_alerts` | Resolved notifications end the run |
| Reason | `Investigate` (Agent) | Azure OpenAI over managed identity (connection `agent` in `logicapp/connections.json`), instructions from `system-prompt.md`, the tools in `tools.md`, at most 15 turns or 5 minutes |
| Parse | `Parse_verdict` | `json()` of the agent's **Last Assistant Message**, `outputs('Investigate')?['lastAssistantMessage']`, checked against `verdict-schema.json` |
| Safety net | `Agent_did_not_answer` | If the agent fails, times out, or returns an invalid verdict: Teams card and audit row, nothing changed |
| Gate | `Gate` | High confidence, allow-listed action and target, kill switch off, under the hourly cap |
| Act, verify, record | `Remediate`, `Wait_until_healthy`, `Healthy` | Stop the container the agent named; request the site every 5 seconds until it has returned HTTP 200 for 30 seconds in a row (8 minutes at most); close the alert, post to Teams, write the audit row |

The workflow kind is `Agentic` (the **Autonomous agents** type in the portal). It is stateful, so run history is kept.

## Rebuild one tool (on stage)

Deploy with `-IncludeLiveWorkflow` to get `ir-agent-live`, a second finished copy of `ir-agent` with all six tools. The alert does not call it, so you can take it apart safely.

1. Open `ir-agent-live` in the designer and walk through the six tools.
2. To rebuild one, delete `get_log_summary` (one action, one query) and add it back from `tools.md`. Or do not save, and the finished copy stays as it was.
3. To restore the copy after saving changes, run `deploy.ps1` again with `-IncludeLiveWorkflow`.

## Build the whole agent by hand

Deploy with `-Placeholder` to a test resource group. `ir-agent` then has a Compose placeholder named `Investigate` that returns a fixed low-confidence verdict.

1. Open `ir-agent` in the designer. Delete the `Investigate` Compose.
2. Add an **Agent** action after `Only_fired_alerts` and rename it `Investigate`, so `Parse_verdict` keeps working unchanged.
3. Connection: pick the existing `agent` connection (Azure OpenAI, managed identity). Model: the deployed `gpt-5-mini`.
4. **Instructions for agent**: paste the prompt from `system-prompt.md`. **User instructions**: `An alert fired. Investigate it and reply with the JSON verdict only.` followed by the trigger body token.
5. Add the tools from `tools.md`. Only `get_container_state` takes an agent parameter.
6. Set `Parse_verdict` to run after `Investigate`. Save.

## Test without waiting for a real alert

Post a sample common-schema payload to the trigger URL:

```powershell
$triggerUrl = az rest --subscription <SUBSCRIPTION_ID> --method post --uri "<listCallbackUrl URI printed by deploy.ps1>" --query value -o tsv
Invoke-RestMethod -Method Post -Uri $triggerUrl -ContentType 'application/json' -InFile ./sample-alert.json
```

Use a payload where `data.essentials.monitorCondition` is `Fired` and `alertTargetIDs` contains the Log Analytics workspace resource ID (the alert rule scope). With a replayed alert, `Close_alert` fails because the alert does not exist; the workflow still reports and audits.

## What the gate checks

| Check | Source |
| --- | --- |
| Confidence is `high` | Agent verdict |
| The picked `fixId` is exactly one row in the fix catalog | `fixcatalog` table (`Look_up_fix`) |
| That row may run without a human (`Autonomous`) and is wired up (`Connected`) | Fix catalog row |
| The verdict's target matches the row's target | Fix catalog row |
| The row's action is in `IR_ALLOWED_ACTIONS` | App setting (default `stopContainer`) |
| Target is in `IR_STOPPABLE_CONTAINERS` | App setting (default `reporting-job`) |
| Kill switch is off | App setting `IR_KILL_SWITCH` |
| Fewer than `IR_MAX_ACTIONS_PER_HOUR` fixes run in the last hour | `IncidentAudit_CL` table |

Anything that fails the gate goes to Teams for a human, and every outcome is written to `IncidentAudit_CL`: `fixed`, `fix-failed`, `not-run` (a fix was picked but the gate refused it) or `escalated` (no fix picked).

The gate has one branch for every fix, not one per fix: it reads the picked row and switches on its `Action`. To add a fix, add a row to `fix-catalog.json` and run `load-fix-catalog.ps1`. To let a new kind of action run, add a case to the `Remediate` switch and the permission it needs, then mark its rows `connected`.

## Changing the workflow

Edit the KQL files, `system-prompt.md` or `verdict-schema.json`, then regenerate:

```bash
python agent/gen_workflow.py                 # agent/workflow.json
python agent/gen_workflow.py --placeholder   # agent/workflow-placeholder.json
python agent/gen_workflow.py --model <deployment> --model-version <version>   # if you change modelName in main.bicep
```

The Agent action's JSON is not a documented stable schema yet. `workflow.json` follows the shape the designer produces today (checked against Microsoft's Logic Apps agent samples, December 2026). If the designer reports a problem when you open it, rebuild the agent by hand as above and export the workflow.
