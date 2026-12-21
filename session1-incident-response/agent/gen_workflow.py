"""Generates the incident response workflow for Logic Apps Standard (autonomous agent workflow).

Usage (from session1-incident-response/):
    python agent/gen_workflow.py              # writes agent/workflow.json (agent included)
    python agent/gen_workflow.py --placeholder  # writes agent/workflow-placeholder.json

The full workflow has a real Agent action named Investigate with three read-only tools.
The placeholder variant swaps the agent for a Compose that returns a fixed low-confidence verdict,
so the trigger, gate, verify and Teams steps can be tested (or the agent built live on stage).
Both variants read the verdict the same way, so the rest of the workflow is identical.

Model and deployment names must match infra/main.bicep (modelName / modelVersion).
"""
import argparse, json, os, re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

ap = argparse.ArgumentParser()
ap.add_argument("--placeholder", action="store_true", help="Compose placeholder instead of the Agent action")
ap.add_argument("--model", default="gpt-5-mini", help="Model deployment name (main.bicep modelName)")
ap.add_argument("--model-version", default="2025-08-07", help="Model version (main.bicep modelVersion)")
ap.add_argument("--out", help="Output path")
args = ap.parse_args()
out_path = args.out or os.path.join(HERE, "workflow-placeholder.json" if args.placeholder else "workflow.json")

MSI_LA = {"type": "ManagedServiceIdentity", "audience": "https://api.loganalytics.io"}
MSI_ARM = {"type": "ManagedServiceIdentity", "audience": "https://management.azure.com"}
MSI_MON = {"type": "ManagedServiceIdentity", "audience": "https://monitor.azure.com"}
WEBAPP = "@{appsetting('IR_TARGET_WEBAPP_ID')}"
ESS = "triggerBody()?['data']?['essentials']"
V = "body('Parse_verdict')"


def la_query(query, run_after):
    return {
        "type": "Http",
        "inputs": {
            "method": "POST",
            "uri": "https://api.loganalytics.io/v1/workspaces/@{appsetting('IR_WORKSPACE_ID')}/query",
            "headers": {"Content-Type": "application/json"},
            "body": {"query": query},
            "authentication": MSI_LA,
        },
        "runAfter": run_after,
    }


def teams(card_name, title, color, lines, run_after):
    body = [{"type": "TextBlock", "text": title, "weight": "Bolder", "size": "Medium", "color": color, "wrap": True}]
    body += [{"type": "TextBlock", "text": l, "wrap": True} for l in lines]
    return {
        "type": "If",
        "expression": {"and": [{"not": {"equals": ["@appsetting('IR_TEAMS_WEBHOOK_URL')", ""]}}]},
        "actions": {
            card_name: {
                "type": "Http",
                "inputs": {
                    "method": "POST",
                    "uri": "@{appsetting('IR_TEAMS_WEBHOOK_URL')}",
                    "headers": {"Content-Type": "application/json"},
                    "body": {
                        "type": "message",
                        "attachments": [{
                            "contentType": "application/vnd.microsoft.card.adaptive",
                            "content": {
                                "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                                "type": "AdaptiveCard",
                                "version": "1.4",
                                "body": body,
                            },
                        }],
                    },
                },
            }
        },
        "else": {"actions": {}},
        "runAfter": run_after,
    }


def audit(outcome, run_after):
    return {
        "type": "Http",
        "inputs": {
            "method": "POST",
            "uri": "@{appsetting('IR_DCR_ENDPOINT')}/dataCollectionRules/@{appsetting('IR_DCR_IMMUTABLE_ID')}/streams/Custom-IncidentAudit?api-version=2023-01-01",
            "headers": {"Content-Type": "application/json"},
            "body": [{
                "TimeGenerated": "@{utcNow()}",
                "AlertId": f"@{{{ESS}?['alertId']}}",
                "AlertRule": f"@{{{ESS}?['alertRule']}}",
                "TargetResourceId": WEBAPP,
                "RootCause": f"@{{{V}?['rootCause']}}",
                "Confidence": f"@{{{V}?['confidence']}}",
                "Action": f"@{{{V}?['action']}}",
                "Outcome": outcome,
                "Evidence": f"@{V}?['evidence']",
            }],
            "authentication": MSI_MON,
        },
        "runAfter": run_after,
    }


SUCCEEDED = ["Succeeded"]

verdict_schema = json.load(open(os.path.join(HERE, "verdict-schema.json")))


def read_kql(name):
    """KQL file without its // comment lines."""
    text = open(os.path.join(ROOT, "kql", name)).read()
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("//")).strip()


def system_prompt():
    md = open(os.path.join(HERE, "system-prompt.md")).read()
    return re.search(r"```text\n(.*?)```", md, re.S).group(1).strip()


ARM = "https://management.azure.com"
SUB = "@{split(appsetting('IR_TARGET_WEBAPP_ID'), '/')[2]}"
RG = "@{split(appsetting('IR_TARGET_WEBAPP_ID'), '/')[4]}"

AGENT_TOOLS = {
    "query_failed_requests": {
        "description": "Returns failed requests to the web app from the last 30 minutes, grouped by result code and operation, with sample error messages. Takes no input.",
        "agentParameterSchema": {"type": "object", "properties": {}},
        "actions": {
            "Query_failed_requests": {
                "type": "Http",
                "inputs": {
                    "method": "POST",
                    "uri": "https://api.loganalytics.io/v1/workspaces/@{appsetting('IR_WORKSPACE_ID')}/query",
                    "headers": {"Content-Type": "application/json"},
                    "body": {"query": read_kql("03-agent-failed-requests-tool.kql")},
                    "authentication": MSI_LA,
                },
            }
        },
    },
    "list_recent_changes": {
        "description": "Lists changes to the web app in the last 2 hours: Azure Activity Log operations (who changed what, for example app settings writes, restarts, slot swaps) and Azure Resource Graph property changes. Takes no input.",
        "agentParameterSchema": {"type": "object", "properties": {}},
        "actions": {
            "Get_activity_log": {
                "type": "Http",
                "inputs": {
                    "method": "GET",
                    "uri": f"{ARM}/subscriptions/{SUB}/providers/Microsoft.Insights/eventtypes/management/values",
                    "queries": {
                        "api-version": "2015-04-01",
                        "$filter": f"eventTimestamp ge '@{{addHours(utcNow(), -2)}}' and eventTimestamp le '@{{utcNow()}}' and resourceGroupName eq '{RG}'",
                        "$select": "eventTimestamp,operationName,caller,status,resourceId",
                    },
                    "authentication": MSI_ARM,
                },
            },
            "Only_this_web_app": {
                "type": "Query",
                "inputs": {
                    "from": "@body('Get_activity_log')?['value']",
                    "where": "@startsWith(toLower(item()?['resourceId']), toLower(appsetting('IR_TARGET_WEBAPP_ID')))",
                },
                "runAfter": {"Get_activity_log": SUCCEEDED},
            },
            "Get_resource_changes": {
                "type": "Http",
                "inputs": {
                    "method": "POST",
                    "uri": f"{ARM}/providers/Microsoft.ResourceGraph/resources?api-version=2024-04-01",
                    "headers": {"Content-Type": "application/json"},
                    "body": {
                        "subscriptions": [SUB],
                        "query": read_kql("04-agent-recent-changes-tool.kql").replace("<webAppId>", "@{appsetting('IR_TARGET_WEBAPP_ID')}"),
                    },
                    "authentication": MSI_ARM,
                },
                "runAfter": {"Only_this_web_app": SUCCEEDED},
            },
            "Slim_activity_log": {
                "type": "Select",
                "inputs": {
                    "from": "@body('Only_this_web_app')",
                    "select": {
                        "time": "@item()?['eventTimestamp']",
                        "operation": "@item()?['operationName']?['value']",
                        "status": "@item()?['status']?['value']",
                        "caller": "@item()?['caller']",
                        "resourceId": "@item()?['resourceId']",
                    },
                },
                "runAfter": {"Get_resource_changes": SUCCEEDED},
            },
            "Changes_result": {
                "type": "Compose",
                "inputs": {
                    "activityLog": "@body('Slim_activity_log')",
                    "resourceChanges": "@body('Get_resource_changes')?['data']",
                },
                "runAfter": {"Slim_activity_log": SUCCEEDED},
            },
        },
    },
    "compare_app_config": {
        "description": "Returns only the APP_CONFIG app setting from the production slot and from the staging slot (the known-good copy) so they can be compared. Takes no input.",
        "agentParameterSchema": {"type": "object", "properties": {}},
        "actions": {
            "List_production_settings": {
                "type": "Http",
                "inputs": {
                    "method": "POST",
                    "uri": f"{ARM}{WEBAPP}/config/appsettings/list?api-version=2023-12-01",
                    "authentication": MSI_ARM,
                },
            },
            "List_staging_settings": {
                "type": "Http",
                "inputs": {
                    "method": "POST",
                    "uri": f"{ARM}{WEBAPP}/slots/staging/config/appsettings/list?api-version=2023-12-01",
                    "authentication": MSI_ARM,
                },
                "runAfter": {"List_production_settings": SUCCEEDED},
            },
            "Config_result": {
                "type": "Compose",
                "description": "Only APP_CONFIG reaches the model; other settings and secrets never do.",
                "inputs": {
                    "production": "@{body('List_production_settings')?['properties']?['APP_CONFIG']}",
                    "staging": "@{body('List_staging_settings')?['properties']?['APP_CONFIG']}",
                },
                "runAfter": {"List_staging_settings": SUCCEEDED},
            },
        },
    },
}

if args.placeholder:
    investigate = {
        "type": "Compose",
        "description": "PLACEHOLDER for the Agent action (see agent/build-guide.md). Returns a fixed verdict in the same shape as the agent's output, so the workflow runs end to end without AI.",
        "inputs": {
            "lastAssistantMessage": json.dumps({
                "rootCause": "Placeholder verdict: the agent has not been added yet",
                "evidence": ["Placeholder: replace this Compose with the Agent action"],
                "confidence": "low",
                "action": "escalate",
            })
        },
        "runAfter": {"Only_fired_alerts": SUCCEEDED},
    }
else:
    investigate = {
        "type": "Agent",
        "description": "Reads the alert, calls three read-only tools, and returns a JSON verdict. It cannot change anything; remediation happens later behind the Gate.",
        "inputs": {
            "parameters": {
                "deploymentId": args.model,
                "messages": [
                    {"role": "system", "content": system_prompt()},
                    {"role": "user", "content": "An alert fired. Investigate it and reply with the JSON verdict only.\n\nAlert (Azure Monitor common alert schema):\n@{string(triggerBody()?['data'])}"},
                ],
                "agentModelType": "AzureOpenAI",
                "agentModelSettings": {
                    "deploymentModelProperties": {"name": args.model, "format": "OpenAI", "version": args.model_version},
                    "agentHistoryReductionSettings": {
                        "agentHistoryReductionType": "maximumTokenCountReduction",
                        "maximumTokenCount": 128000,
                    },
                },
            },
            "modelConfigurations": {"model1": {"referenceName": "agent"}},
        },
        "tools": AGENT_TOOLS,
        "limit": {"count": 10, "timeout": "PT10M"},
        "runAfter": {"Only_fired_alerts": SUCCEEDED},
    }


def agent_failed_branch():
    """If the agent errors, times out or returns something that is not a valid verdict, a human is told."""
    return {
        "type": "Scope",
        "description": "Runs only when the agent or the verdict parse fails. Nothing is changed; a human is paged.",
        "actions": {
            "Post_agent_failure": teams("Post_agent_failure_card", "Agent could not decide: a human is needed", "Attention", [
                f"Alert: @{{{ESS}?['alertRule']}} fired at @{{{ESS}?['firedDateTime']}}",
                "The AI step failed or returned an invalid verdict. No action was taken. Check the workflow run history.",
            ], {}),
            "Audit_agent_failure": {
                "type": "Http",
                "inputs": {
                    "method": "POST",
                    "uri": "@{appsetting('IR_DCR_ENDPOINT')}/dataCollectionRules/@{appsetting('IR_DCR_IMMUTABLE_ID')}/streams/Custom-IncidentAudit?api-version=2023-01-01",
                    "headers": {"Content-Type": "application/json"},
                    "body": [{
                        "TimeGenerated": "@{utcNow()}",
                        "AlertId": f"@{{{ESS}?['alertId']}}",
                        "AlertRule": f"@{{{ESS}?['alertRule']}}",
                        "TargetResourceId": WEBAPP,
                        "RootCause": "",
                        "Confidence": "",
                        "Action": "escalate",
                        "Outcome": "agent-failed",
                    }],
                    "authentication": MSI_MON,
                },
                "runAfter": {"Post_agent_failure": SUCCEEDED},
            },
        },
        "runAfter": {"Parse_verdict": ["Failed", "Skipped", "TimedOut"]},
    }

wf = {
    "definition": {
        "$schema": "https://schema.management.azure.com/providers/Microsoft.Logic/schemas/2016-06-01/workflowdefinition.json#",
        "contentVersion": "1.0.0.0",
        "triggers": {
            "When_an_alert_fires": {
                "type": "Request",
                "kind": "Http",
                "inputs": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "schemaId": {"type": "string"},
                            "data": {
                                "type": "object",
                                "properties": {
                                    "essentials": {
                                        "type": "object",
                                        "properties": {
                                            "alertId": {"type": "string"},
                                            "alertRule": {"type": "string"},
                                            "severity": {"type": "string"},
                                            "monitorCondition": {"type": "string"},
                                            "firedDateTime": {"type": "string"},
                                            "alertTargetIDs": {"type": "array", "items": {"type": "string"}},
                                        },
                                    },
                                    "alertContext": {"type": "object"},
                                },
                            },
                        },
                    }
                },
            }
        },
        "actions": {
            "Only_fired_alerts": {
                "type": "If",
                "expression": {"and": [{"equals": [f"@{ESS}?['monitorCondition']", "Fired"]}]},
                "actions": {},
                "else": {"actions": {"Ignore_resolved": {"type": "Terminate", "inputs": {"runStatus": "Cancelled"}}}},
                "runAfter": {},
            },
            "Investigate": investigate,
            "Parse_verdict": {
                "type": "ParseJson",
                "description": "The agent's final message is the verdict as JSON text. Code fences are stripped in case the model adds them.",
                "inputs": {
                    "content": "@json(trim(replace(replace(string(outputs('Investigate')?['lastAssistantMessage']), '```json', ''), '```', '')))",
                    "schema": verdict_schema,
                },
                "runAfter": {"Investigate": SUCCEEDED},
            },
            "Agent_did_not_answer": agent_failed_branch(),
            "Count_recent_actions": la_query(
                "IncidentAudit_CL | where TimeGenerated > ago(1h) | where Action != 'escalate' | count",
                {"Parse_verdict": SUCCEEDED},
            ),
            "Gate": {
                "type": "If",
                "description": "Act only on high confidence, an allow-listed action, the kill switch off, and under the hourly action cap.",
                "expression": {
                    "and": [
                        {"equals": [f"@{V}?['confidence']", "high"]},
                        {"contains": ["@split(appsetting('IR_ALLOWED_ACTIONS'), ',')", f"@{V}?['action']"]},
                        {"equals": ["@toLower(appsetting('IR_KILL_SWITCH'))", "false"]},
                        {"less": [
                            "@coalesce(body('Count_recent_actions')?['tables']?[0]?['rows']?[0]?[0], 0)",
                            "@int(appsetting('IR_MAX_ACTIONS_PER_HOUR'))",
                        ]},
                    ]
                },
                "actions": {
                    "Remediate": {
                        "type": "Switch",
                        "expression": f"@{V}?['action']",
                        "cases": {
                            "Restart": {
                                "case": "restart",
                                "actions": {
                                    "Restart_app": {
                                        "type": "Http",
                                        "inputs": {
                                            "method": "POST",
                                            "uri": f"https://management.azure.com{WEBAPP}/restart?api-version=2023-12-01",
                                            "authentication": MSI_ARM,
                                        },
                                    }
                                },
                            },
                            "Swap_slot": {
                                "case": "swapSlot",
                                "actions": {
                                    "Swap_slot_back": {
                                        "type": "Http",
                                        "inputs": {
                                            "method": "POST",
                                            "uri": f"https://management.azure.com{WEBAPP}/slotsswap?api-version=2023-12-01",
                                            "headers": {"Content-Type": "application/json"},
                                            "body": {"targetSlot": "staging", "preserveVnet": True},
                                            "authentication": MSI_ARM,
                                        },
                                    }
                                },
                            },
                            "Restore_setting": {
                                "case": "restoreSetting",
                                "actions": {
                                    "Read_production_settings": {
                                        "type": "Http",
                                        "inputs": {
                                            "method": "POST",
                                            "uri": f"https://management.azure.com{WEBAPP}/config/appsettings/list?api-version=2023-12-01",
                                            "authentication": MSI_ARM,
                                        },
                                    },
                                    "Read_staging_settings": {
                                        "type": "Http",
                                        "inputs": {
                                            "method": "POST",
                                            "uri": f"https://management.azure.com{WEBAPP}/slots/staging/config/appsettings/list?api-version=2023-12-01",
                                            "authentication": MSI_ARM,
                                        },
                                        "runAfter": {"Read_production_settings": SUCCEEDED},
                                    },
                                    "Write_known_good_APP_CONFIG": {
                                        "type": "Http",
                                        "description": "Copies APP_CONFIG from the staging slot (known good) to production. Only this one setting changes.",
                                        "inputs": {
                                            "method": "PUT",
                                            "uri": f"https://management.azure.com{WEBAPP}/config/appsettings?api-version=2023-12-01",
                                            "headers": {"Content-Type": "application/json"},
                                            "body": {
                                                "properties": "@setProperty(body('Read_production_settings')?['properties'], 'APP_CONFIG', body('Read_staging_settings')?['properties']?['APP_CONFIG'])"
                                            },
                                            "authentication": MSI_ARM,
                                        },
                                        "runAfter": {"Read_staging_settings": SUCCEEDED},
                                    },
                                },
                            },
                        },
                        "default": {"actions": {}},
                    },
                    "Wait_until_healthy": {
                        "type": "Until",
                        "description": "Checks every 30 seconds, for up to 8 minutes. An app setting change restarts the app, which takes a minute or more, and the 90-second window has to clear the failures from before the fix.",
                        "expression": "@equals(body('Verify_failure_rate')?['tables']?[0]?['rows']?[0]?[3], true)",
                        "limit": {"count": 16, "timeout": "PT8M"},
                        "actions": {
                            "Wait_30_seconds": {
                                "type": "Wait",
                                "inputs": {"interval": {"count": 30, "unit": "Second"}},
                            },
                            "Verify_failure_rate": la_query(read_kql("05-verify-failure-rate.kql"), {"Wait_30_seconds": SUCCEEDED}),
                        },
                        "runAfter": {"Remediate": SUCCEEDED},
                    },
                    "Healthy": {
                        "type": "If",
                        "expression": {"and": [{"equals": ["@body('Verify_failure_rate')?['tables']?[0]?['rows']?[0]?[3]", True]}]},
                        "actions": {
                            "Close_alert": {
                                "type": "Http",
                                "inputs": {
                                    "method": "POST",
                                    "uri": f"https://management.azure.com@{{{ESS}?['alertId']}}/changestate?api-version=2019-05-05-preview&newState=Closed",
                                    "authentication": MSI_ARM,
                                },
                            },
                            "Post_fixed": teams("Post_fixed_card", "Fixed automatically", "Good", [
                                f"Alert: @{{{ESS}?['alertRule']}}",
                                f"Root cause: @{{{V}?['rootCause']}}",
                                f"Action: @{{{V}?['action']}}. Failure rate is back to normal and the alert is closed (if it was a real alert).",
                            ], {"Close_alert": ["Succeeded", "Failed"]}),  # a replayed test alert cannot be closed; still report and audit
                            "Audit_fixed": audit("fixed", {"Post_fixed": SUCCEEDED}),
                        },
                        "else": {
                            "actions": {
                                "Post_fix_failed": teams("Post_fix_failed_card", "Fix did not hold: a human is needed", "Attention", [
                                    f"Alert: @{{{ESS}?['alertRule']}}",
                                    f"Root cause guess: @{{{V}?['rootCause']}} (confidence: @{{{V}?['confidence']}})",
                                    f"Action taken: @{{{V}?['action']}}. The app is still not healthy.",
                                ], {}),
                                "Audit_fix_failed": audit("fix-failed", {"Post_fix_failed": SUCCEEDED}),
                            }
                        },
                        "runAfter": {"Wait_until_healthy": ["Succeeded", "Failed", "TimedOut"]},
                    },
                },
                "else": {
                    "actions": {
                        "Post_escalation": teams("Post_escalation_card", "Needs a human", "Warning", [
                            f"Alert: @{{{ESS}?['alertRule']}}",
                            f"Root cause guess: @{{{V}?['rootCause']}} (confidence: @{{{V}?['confidence']}})",
                            f"Proposed action: @{{{V}?['action']}}. The gate did not allow it to run automatically.",
                            f"Evidence: @{{join({V}?['evidence'], '; ')}}",
                        ], {}),
                        "Audit_escalated": audit("escalated", {"Post_escalation": SUCCEEDED}),
                    }
                },
                "runAfter": {"Count_recent_actions": SUCCEEDED},
            },
        },
        "outputs": {},
    },
    "kind": "Agentic",
}

json.dump(wf, open(out_path, "w"), indent=2)
print("wrote", out_path)
