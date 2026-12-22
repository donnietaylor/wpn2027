"""Generates the incident response workflow for Logic Apps Standard (autonomous agent workflow).

Usage (from session1-incident-response/):
    python agent/gen_workflow.py              # writes agent/workflow.json (agent included)
    python agent/gen_workflow.py --placeholder  # writes agent/workflow-placeholder.json

The full workflow has a real Agent action named Investigate with read-only tools.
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
MSI_STORAGE = {"type": "ManagedServiceIdentity", "audience": "https://storage.azure.com"}
TABLE_HEADERS = {"x-ms-version": "2020-12-06", "Accept": "application/json;odata=nometadata"}
SITE_HEALTHY = "@greaterOrEquals(variables('cleanChecks'), 7)"  # 7 checks, 5 seconds apart: 30 seconds clean
WEBAPP = "@{appsetting('IR_TARGET_WEBAPP_ID')}"
ESS = "triggerBody()?['data']?['essentials']"
V = "body('Parse_verdict')"
FIX = "outputs('The_fix')"  # the catalog row of the fix the agent picked, or {} if there is none
FIX_ID = f"coalesce({V}?['fixId'], '')"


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
                "Action": f"@{{if(empty({FIX_ID}), 'escalate', {FIX_ID})}}",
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
    text = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("//")).strip()
    return text.replace("<webAppName>", "@{last(split(appsetting('IR_TARGET_WEBAPP_ID'), '/'))}").replace(
        "<logicAppName>", "@{appsetting('WEBSITE_SITE_NAME')}")


def system_prompt():
    md = open(os.path.join(HERE, "system-prompt.md")).read()
    return re.search(r"```text\n(.*?)```", md, re.S).group(1).strip()


ARM = "https://management.azure.com"
SUB = "@{split(appsetting('IR_TARGET_WEBAPP_ID'), '/')[2]}"
RG = "@{split(appsetting('IR_TARGET_WEBAPP_ID'), '/')[4]}"

NO_INPUT = {"type": "object", "properties": {}}
RG_ID = f"{ARM}/subscriptions/{SUB}/resourceGroups/{RG}"


def metric(name, aggregation, split_by, run_after=None):
    queries = {
        "api-version": "2023-10-01",
        "metricnames": name,
        "aggregation": aggregation,
        "interval": "PT1M",
        "timespan": "@{addMinutes(utcNow(), -10)}/@{utcNow()}",
    }
    if split_by:
        queries["$filter"] = f"{split_by} eq '*'"
    action = {
        "type": "Http",
        "inputs": {
            "method": "GET",
            "uri": f"{ARM}@{{appsetting('IR_DATABASE_ID')}}/providers/Microsoft.Insights/metrics",
            "queries": queries,
            "authentication": MSI_ARM,
        },
    }
    if run_after:
        action["runAfter"] = {run_after: SUCCEEDED}
    return action


AGENT_TOOLS = {
    "get_log_summary": {
        "description": "Errors, warnings and events from every service in the last 10 minutes, grouped by service and message with counts and first and last time. Takes no input.",
        "agentParameterSchema": NO_INPUT,
        "actions": {"Summarize_logs": {k: v for k, v in la_query(read_kql("03-agent-log-summary-tool.kql"), {}).items() if k != "runAfter"}},
    },
    "get_database_health": {
        "description": "Health of the Cosmos DB database in the last 10 minutes, per minute: percentage of throughput used, request units used by each collection, and requests by status code. Also lists who called the database and what it cost, if those logs have arrived. Takes no input.",
        "agentParameterSchema": NO_INPUT,
        "actions": {
            "Throughput_used_percent": metric("NormalizedRUConsumption", "Maximum", None),
            "Request_units_by_collection": metric("TotalRequestUnits", "Total", "CollectionName", "Throughput_used_percent"),
            "Requests_by_status": metric("TotalRequests", "Count", "StatusCode", "Request_units_by_collection"),
            "Database_callers": la_query(read_kql("04-agent-database-callers-tool.kql"), {"Requests_by_status": SUCCEEDED}),
            "Database_result": {
                "type": "Compose",
                "inputs": {
                    "throughputUsedPercent": "@body('Throughput_used_percent')?['value']?[0]?['timeseries']",
                    "requestUnitsByCollection": "@body('Request_units_by_collection')?['value']?[0]?['timeseries']",
                    "requestsByStatusCode": "@body('Requests_by_status')?['value']?[0]?['timeseries']",
                    "callers": "@body('Database_callers')?['tables']",
                },
                "runAfter": {"Database_callers": SUCCEEDED},
            },
        },
    },
    "list_recent_changes": {
        "description": "Azure operations in the resource group in the last 20 minutes, newest first: what was created, changed, started or stopped, when, and by whom. Very recent operations can take a few minutes to show up. Takes no input.",
        "agentParameterSchema": NO_INPUT,
        "actions": {
            "Get_activity_log": {
                "type": "Http",
                "inputs": {
                    "method": "GET",
                    "uri": f"{ARM}/subscriptions/{SUB}/providers/Microsoft.Insights/eventtypes/management/values",
                    "queries": {
                        "api-version": "2015-04-01",
                        "$filter": f"eventTimestamp ge '@{{addMinutes(utcNow(), -20)}}' and eventTimestamp le '@{{utcNow()}}' and resourceGroupName eq '{RG}'",
                        "$select": "eventTimestamp,operationName,caller,status,resourceId",
                    },
                    "authentication": MSI_ARM,
                },
            },
            "Only_completed": {
                "type": "Query",
                "inputs": {
                    "from": "@body('Get_activity_log')?['value']",
                    "where": "@equals(item()?['status']?['value'], 'Succeeded')",
                },
                "runAfter": {"Get_activity_log": SUCCEEDED},
            },
            "Changes_result": {
                "type": "Select",
                "inputs": {
                    "from": "@take(body('Only_completed'), 40)",
                    "select": {
                        "time": "@item()?['eventTimestamp']",
                        "operation": "@item()?['operationName']?['value']",
                        "resource": "@last(split(item()?['resourceId'], '/'))",
                        "caller": "@item()?['caller']",
                    },
                },
                "runAfter": {"Only_completed": SUCCEEDED},
            },
        },
    },
    "list_resources": {
        "description": "Every resource in the resource group: name and type. Takes no input.",
        "agentParameterSchema": NO_INPUT,
        "actions": {
            "Get_resources": {
                "type": "Http",
                "inputs": {"method": "GET", "uri": f"{RG_ID}/resources?api-version=2021-04-01", "authentication": MSI_ARM},
            },
            "Resources_result": {
                "type": "Select",
                "inputs": {
                    "from": "@body('Get_resources')?['value']",
                    "select": {"name": "@item()?['name']", "type": "@item()?['type']"},
                },
                "runAfter": {"Get_resources": SUCCEEDED},
            },
        },
    },
    "find_fixes": {
        "description": "Searches the fix catalog: every remediation the operations team has defined, for every app. Returns every fix for one app: each fix's id, app, the symptom it is meant for, when not to use it, what it does, its target and its risk. An empty or unknown app name returns every fix for every app. Input: app (shop, checkout, payments, login, search, email, inventory, api-gateway, cdn or recommendations; empty string for every app).",
        "agentParameterSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "App name, or an empty string for every app"},
            },
            "required": ["app"],
        },
        "actions": {
            "Get_fix_catalog": {
                "type": "Http",
                "inputs": {"method": "GET", "uri": "@{appsetting('IR_FIX_TABLE_URL')}()", "headers": TABLE_HEADERS, "authentication": MSI_STORAGE},
            },
            "Matching_fixes": {
                "type": "Query",
                "inputs": {
                    "from": "@body('Get_fix_catalog')?['value']",
                    "where": "@or(empty(coalesce(agentParameters('app'), '')), equals(toLower(item()?['App']), toLower(coalesce(agentParameters('app'), ''))))",
                },
                "runAfter": {"Get_fix_catalog": SUCCEEDED},
            },
            "Fixes_or_all": {
                "type": "Compose",
                "description": "An unknown app name finds nothing: return the whole catalog instead, so the agent sees every app.",
                "inputs": "@if(empty(body('Matching_fixes')), body('Get_fix_catalog')?['value'], body('Matching_fixes'))",
                "runAfter": {"Matching_fixes": SUCCEEDED},
            },
            "Fixes_result": {
                "type": "Select",
                "description": "Whether a fix may run without a human, and whether it is connected, is for the gate only: the model does not see it.",
                "inputs": {
                    "from": "@outputs('Fixes_or_all')",
                    "select": {"id": "@item()?['RowKey']", "app": "@item()?['App']", "symptom": "@item()?['Symptom']", "whenNotToUse": "@item()?['WhenNotToUse']",
                               "fix": "@item()?['Fix']", "target": "@item()?['Target']", "risk": "@item()?['Risk']"},
                },
                "runAfter": {"Fixes_or_all": SUCCEEDED},
            },
        },
    },
    "get_container_state": {
        "description": "Whether one container group is running or stopped, and when it last started. Needs the container group's name, from list_resources.",
        "agentParameterSchema": {
            "type": "object",
            "properties": {"containerName": {"type": "string", "description": "Exact name of the container group"}},
            "required": ["containerName"],
        },
        "actions": {
            "Get_container": {
                "type": "Http",
                "inputs": {
                    "method": "GET",
                    "uri": f"{RG_ID}/providers/Microsoft.ContainerInstance/containerGroups/@{{agentParameters('containerName')}}?api-version=2023-05-01",
                    "authentication": MSI_ARM,
                },
            },
            "Container_result": {
                "type": "Compose",
                "description": "Only the state reaches the model, not the container's settings.",
                "inputs": {
                    "name": "@body('Get_container')?['name']",
                    "groupState": "@body('Get_container')?['properties']?['instanceView']?['state']",
                    "currentState": "@body('Get_container')?['properties']?['containers']?[0]?['properties']?['instanceView']?['currentState']",
                },
                "runAfter": {"Get_container": SUCCEEDED},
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
                "fixId": "",
                "target": "",
                "consideredFixes": [],
            })
        },
        "runAfter": {"Only_fired_alerts": SUCCEEDED},
    }
else:
    investigate = {
        "type": "Agent",
        "description": "Reads the alert, calls read-only tools, and returns a JSON verdict. It cannot change anything; remediation happens later behind the Gate.",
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
        "limit": {"count": 15, "timeout": "PT5M"},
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
            "Look_up_fix": {
                "type": "Http",
                "description": "Reads the catalog row of the fix the agent picked. A made-up or empty id finds nothing.",
                "inputs": {
                    "method": "GET",
                    "uri": "@{appsetting('IR_FIX_TABLE_URL')}()",
                    "queries": {"$filter": f"RowKey eq '@{{replace({FIX_ID}, '''', '')}}'"},
                    "headers": TABLE_HEADERS,
                    "authentication": MSI_STORAGE,
                },
                "runAfter": {"Parse_verdict": SUCCEEDED},
            },
            "The_fix": {
                "type": "Compose",
                "inputs": "@if(equals(length(coalesce(body('Look_up_fix')?['value'], json('[]'))), 1), first(body('Look_up_fix')?['value']), json('{}'))",
                "runAfter": {"Look_up_fix": ["Succeeded", "Failed"]},
            },
            "Count_recent_actions": la_query(
                "IncidentAudit_CL | where TimeGenerated > ago(1h) | where Outcome in ('fixed', 'fix-failed') | count",
                {"The_fix": SUCCEEDED},
            ),
            "Clean_checks": {
                "type": "InitializeVariable",
                "description": "Healthy checks in a row after the fix. Used by Wait_until_healthy.",
                "inputs": {"variables": [{"name": "cleanChecks", "type": "integer", "value": 0}]},
                "runAfter": {"Count_recent_actions": SUCCEEDED},
            },
            "Gate": {
                "type": "If",
                "description": "Run the picked fix only if it is in the catalog, may run without a human, is connected, and its target matches the catalog row; plus high confidence, the kill switch off, and under the hourly cap. Every other pick goes to a human.",
                "expression": {
                    "and": [
                        {"equals": [f"@{V}?['confidence']", "high"]},
                        {"equals": [f"@{FIX}?['Autonomous']", True]},
                        {"equals": [f"@{FIX}?['Connected']", True]},
                        {"equals": [f"@{FIX}?['Target']", f"@{V}?['target']"]},
                        {"contains": ["@split(appsetting('IR_ALLOWED_ACTIONS'), ',')", f"@{FIX}?['Action']"]},
                        {"contains": ["@split(appsetting('IR_STOPPABLE_CONTAINERS'), ',')", f"@{V}?['target']"]},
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
                        "expression": f"@{FIX}?['Action']",
                        "cases": {
                            "Stop_container": {
                                "case": "stopContainer",
                                "actions": {
                                    "Stop_the_container": {
                                        "type": "Http",
                                        "inputs": {
                                            "method": "POST",
                                            "uri": f"{RG_ID}/providers/Microsoft.ContainerInstance/containerGroups/@{{{V}?['target']}}/stop?api-version=2023-05-01",
                                            "authentication": MSI_ARM,
                                        },
                                    }
                                },
                            },
                        },
                        "default": {"actions": {}},
                    },
                    "Wait_until_healthy": {
                        "type": "Until",
                        "description": "Requests the site every 5 seconds, for up to 8 minutes, until 7 checks in a row (30 seconds) return HTTP 200. Any other answer starts the count again.",
                        "expression": SITE_HEALTHY,
                        "limit": {"count": 120, "timeout": "PT8M"},
                        "actions": {
                            "Wait_5_seconds": {
                                "type": "Wait",
                                "inputs": {"interval": {"count": 5, "unit": "Second"}},
                            },
                            "Check_site": {
                                "type": "Http",
                                "description": "The home page reads from the database, so HTTP 200 means the site and its database both work. /health does not touch the database.",
                                "inputs": {
                                    "method": "GET",
                                    "uri": "https://@{last(split(appsetting('IR_TARGET_WEBAPP_ID'), '/'))}.azurewebsites.net/",
                                    "retryPolicy": {"type": "none"},
                                },
                                "limit": {"timeout": "PT15S"},
                                "runAfter": {"Wait_5_seconds": SUCCEEDED},
                            },
                            "Site_returned_200": {
                                "type": "If",
                                "expression": {"and": [{"equals": ["@coalesce(outputs('Check_site')?['statusCode'], 0)", 200]}]},
                                "actions": {
                                    "Count_clean_check": {"type": "IncrementVariable", "inputs": {"name": "cleanChecks", "value": 1}},
                                },
                                "else": {"actions": {
                                    "Start_count_again": {"type": "SetVariable", "inputs": {"name": "cleanChecks", "value": 0}},
                                }},
                                "runAfter": {"Check_site": ["Succeeded", "Failed", "TimedOut"]},
                            },
                        },
                        "runAfter": {"Remediate": SUCCEEDED},
                    },
                    "Healthy": {
                        "type": "If",
                        "expression": {"and": [{"equals": [SITE_HEALTHY, True]}]},
                        "actions": {
                            "Close_alert": {
                                "type": "Http",
                                "description": "Uses the alert's address under the resource it fired on, so rights on the resource group are enough.",
                                "inputs": {
                                    "method": "POST",
                                    "uri": f"https://management.azure.com@{{{ESS}?['alertTargetIDs']?[0]}}/providers/Microsoft.AlertsManagement/alerts/@{{last(split({ESS}?['alertId'], '/'))}}/changestate?api-version=2019-05-05-preview&newState=Closed",
                                    "authentication": MSI_ARM,
                                },
                            },
                            "Post_fixed": teams("Post_fixed_card", "Fixed automatically", "Good", [
                                f"Alert: @{{{ESS}?['alertRule']}}",
                                f"Root cause: @{{{V}?['rootCause']}}",
                                f"Fix: @{{{FIX_ID}}}, @{{{FIX}?['Fix']}} (@{{{V}?['target']}}). The site has returned HTTP 200 for 30 seconds and the alert is closed (if it was a real alert).",
                            ], {"Close_alert": ["Succeeded", "Failed"]}),  # a replayed test alert cannot be closed; still report and audit
                            "Audit_fixed": audit("fixed", {"Post_fixed": SUCCEEDED}),
                        },
                        "else": {
                            "actions": {
                                "Post_fix_failed": teams("Post_fix_failed_card", "Fix did not hold: a human is needed", "Attention", [
                                    f"Alert: @{{{ESS}?['alertRule']}}",
                                    f"Root cause guess: @{{{V}?['rootCause']}} (confidence: @{{{V}?['confidence']}})",
                                    f"Fix run: @{{{FIX_ID}}}, @{{{FIX}?['Fix']}} (@{{{V}?['target']}}). The app is still not healthy.",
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
                            f"Proposed fix: @{{if(empty({FIX_ID}), 'none', {FIX_ID})}} @{{{FIX}?['Fix']}} (@{{{V}?['target']}}). Not run: a human has to decide.",
                            f"Fixes it passed on: @{{string({V}?['consideredFixes'])}}",
                            f"Evidence: @{{join({V}?['evidence'], '; ')}}",
                        ], {}),
                        "Audit_escalated": audit(f"@{{if(empty({FIX_ID}), 'escalated', 'not-run')}}", {"Post_escalation": SUCCEEDED}),
                    }
                },
                "runAfter": {"Clean_checks": SUCCEEDED},
            },
        },
        "outputs": {},
    },
    "kind": "Agentic",
}

json.dump(wf, open(out_path, "w"), indent=2)
print("wrote", out_path)
