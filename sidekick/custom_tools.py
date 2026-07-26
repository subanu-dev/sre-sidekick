"""Custom high-level tools layered over the raw SigNoz MCP tools.

The raw signoz_create_alert schema is deep (composite builder queries, threshold
routing, evaluation windows) and small models mis-format it. These wrappers expose a
tiny, hard-to-misuse surface to the LLM and assemble the correct payload in Python —
a reliability pattern worth its own section in the write-up.
"""
from __future__ import annotations

import json

from .config import config
from .mcp_client import SigNozMCP

_CHANNEL_NAME = "sidekick-webhook"


async def get_services_health(mcp: SigNozMCP, args: dict) -> str:
    """Service health with units already normalised (ms + %), sorted worst-latency first.

    signoz_list_services returns durations in nanoseconds and error rate as a fraction;
    doing the conversion here (not in the LLM) makes the numbers reliably correct.
    """
    time_range = args.get("time_range", "1h")
    raw = await mcp.call_tool("signoz_list_services", {"timeRange": time_range})
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    services = data.get("data", data)
    if isinstance(services, dict):
        services = services.get("services", [])
    rows = []
    for s in services or []:
        # Exclude the agent's own service so "which microservice is slow" stays clean;
        # the agent's self-observability is visible in SigNoz > Services separately.
        if s.get("serviceName") == config.otel_service_name:
            continue
        rows.append(
            {
                "service": s.get("serviceName"),
                "avg_ms": round(s.get("avgDuration", 0) / 1e6, 2),
                "p99_ms": round(s.get("p99", 0) / 1e6, 2),
                # errorRate from SigNoz is already a percentage (e.g. 4.9 == 4.9%).
                "error_pct": round(s.get("errorRate", 0), 2),
                "calls_per_sec": round(s.get("callRate", 0), 2),
                "num_calls": s.get("numCalls", 0),
            }
        )
    rows.sort(key=lambda r: r["p99_ms"], reverse=True)
    return json.dumps({"time_range": time_range, "services": rows})


async def _ensure_channel(mcp: SigNozMCP) -> None:
    """Make sure a notification channel exists (alerts require >=1 channel)."""
    existing = await mcp.call_tool("signoz_list_notification_channels", {})
    if _CHANNEL_NAME in existing:
        return
    await mcp.call_tool(
        "signoz_create_notification_channel",
        {
            "name": _CHANNEL_NAME,
            "type": "webhook",
            # points at the Sidekick web server's webhook -> triggers auto-diagnosis on fire
            "webhook_url": "http://host.docker.internal:8600/webhook/alert",
        },
    )


async def create_metric_alert(mcp: SigNozMCP, args: dict) -> str:
    """Create a SigNoz threshold alert on a metric. Assembles the full payload."""
    metric = args["metric_name"]
    threshold = args["threshold"]
    name = args.get("alert_name") or f"High {metric}"
    severity = args.get("severity", "warning")

    await _ensure_channel(mcp)

    payload = {
        "alert": name,
        "alertType": "METRIC_BASED_ALERT",
        "ruleType": "threshold_rule",
        "schemaVersion": "v2alpha1",
        "condition": {
            "compositeQuery": {
                "queryType": "builder",
                "panelType": "graph",
                "queries": [
                    {
                        "type": "builder_query",
                        "spec": {
                            "name": "A",
                            "signal": "metrics",
                            "aggregations": [
                                {
                                    "metricName": metric,
                                    "timeAggregation": "rate",
                                    "spaceAggregation": "sum",
                                }
                            ],
                            "disabled": False,
                        },
                    }
                ],
            },
            "selectedQueryName": "A",
            "thresholds": {
                "kind": "basic",
                "spec": [
                    {
                        "name": "critical",
                        "target": threshold,
                        "matchType": "1",
                        "op": "1",
                        "channels": [_CHANNEL_NAME],
                    }
                ],
            },
        },
        "evaluation": {"kind": "rolling", "spec": {"evalWindow": "5m", "frequency": "1m"}},
        "labels": {"severity": severity},
    }
    out = await mcp.call_tool("signoz_create_alert", payload)
    if out.startswith("[tool error]"):
        return out
    return f"Created alert '{name}' on metric '{metric}' (threshold {threshold}, notify: {_CHANNEL_NAME})."


def _metric_widget(wid: str, title: str, metric: str, unit: str, legend: str) -> dict:
    return {
        "id": wid, "title": title, "description": "", "panelTypes": "graph",
        "yAxisUnit": unit, "opacity": "1", "nullZeroValues": "zero",
        "timePreferance": "GLOBAL_TIME",
        "query": {"queryType": "builder", "builder": {"queryFormulas": [], "queryData": [{
            "aggregations": [{"metricName": metric, "reduceTo": "sum",
                              "spaceAggregation": "sum", "temporality": None,
                              "timeAggregation": "rate"}],
            "dataSource": "metrics", "disabled": False, "expression": "A",
            "filter": {"expression": ""}, "functions": [], "groupBy": [], "having": [],
            "legend": legend, "limit": None, "orderBy": [], "queryName": "A",
            "stepInterval": 60}]}},
    }


async def create_agent_health_dashboard(mcp: SigNozMCP, args: dict) -> str:
    """Create a SigNoz dashboard of the agent's OWN token usage + cost (self-observability)."""
    payload = {
        "title": "SRE Sidekick — Agent Health",
        "description": "The agent's own token usage and estimated LLM cost — self-observability.",
        "tags": ["sidekick", "gen-ai", "self-observability"],
        "layout": [
            {"h": 6, "w": 6, "x": 0, "y": 0, "i": "agent-tokens", "moved": False, "static": False},
            {"h": 6, "w": 6, "x": 6, "y": 0, "i": "agent-cost", "moved": False, "static": False},
        ],
        "widgets": [
            _metric_widget("agent-tokens", "Agent token usage (rate)",
                           "gen_ai.client.token.usage", "short", "tokens/s"),
            _metric_widget("agent-cost", "Agent estimated cost (rate)",
                           "gen_ai.client.cost.usd", "none", "usd/s"),
        ],
        "variables": {},
    }
    out = await mcp.call_tool("signoz_create_dashboard", payload)
    if out.startswith("[tool error]"):
        return out
    return "Created the 'SRE Sidekick — Agent Health' dashboard (token usage + estimated cost)."


# name -> handler
CUSTOM_HANDLERS = {
    "get_services_health": get_services_health,
    "create_metric_alert": create_metric_alert,
    "create_agent_health_dashboard": create_agent_health_dashboard,
}

# OpenAI/Groq tool schemas for the custom tools (tiny, unambiguous surface).
CUSTOM_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "get_services_health",
            "description": (
                "Health of all services with latency in MILLISECONDS and error rate as a "
                "percentage, sorted worst-latency first. Use this for any question about which "
                "service is slow/unhealthy or to list services."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "time_range": {
                        "type": "string",
                        "description": "Window like 1h, 30m, 24h. Default 1h.",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_agent_health_dashboard",
            "description": (
                "Create a SigNoz dashboard showing the agent's OWN token usage and estimated "
                "cost over time. Use when asked to monitor the agent/sidekick itself."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_metric_alert",
            "description": (
                "Create a SigNoz threshold alert on a metric so the team is notified before "
                "users are affected. First discover a real metric name with signoz_list_metrics."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "metric_name": {
                        "type": "string",
                        "description": "Exact metric to watch, e.g. app.email.latency.count",
                    },
                    "threshold": {
                        "type": "number",
                        "description": "Value above which the alert fires.",
                    },
                    "alert_name": {"type": "string", "description": "Descriptive alert name."},
                    "severity": {
                        "type": "string",
                        "description": "critical | error | warning | info",
                    },
                },
                "required": ["metric_name", "threshold"],
            },
        },
    }
]
