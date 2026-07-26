"""Create the 'SRE Sidekick — Agent Health' dashboard in SigNoz.

Visualises the agent's OWN telemetry (token usage + estimated cost over time) from the
gen_ai.* metrics it emits — making the self-observability loop visible as a dashboard.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sidekick.mcp_client import SigNozMCP  # noqa: E402


def _metric_widget(wid: str, title: str, metric: str, unit: str, legend: str) -> dict:
    return {
        "id": wid,
        "title": title,
        "description": "",
        "panelTypes": "graph",
        "yAxisUnit": unit,
        "opacity": "1",
        "nullZeroValues": "zero",
        "timePreferance": "GLOBAL_TIME",
        "query": {
            "queryType": "builder",
            "builder": {
                "queryFormulas": [],
                "queryData": [
                    {
                        "aggregations": [
                            {
                                "metricName": metric,
                                "reduceTo": "sum",
                                "spaceAggregation": "sum",
                                "temporality": None,
                                "timeAggregation": "rate",
                            }
                        ],
                        "dataSource": "metrics",
                        "disabled": False,
                        "expression": "A",
                        "filter": {"expression": ""},
                        "functions": [],
                        "groupBy": [],
                        "having": [],
                        "legend": legend,
                        "limit": None,
                        "orderBy": [],
                        "queryName": "A",
                        "stepInterval": 60,
                    }
                ],
            },
        },
    }


async def main() -> None:
    w1 = _metric_widget("agent-tokens", "Agent token usage (rate)",
                        "gen_ai.client.token.usage", "short", "tokens/s")
    w2 = _metric_widget("agent-cost", "Agent estimated cost (rate)",
                        "gen_ai.client.cost.usd", "none", "usd/s")
    payload = {
        "title": "SRE Sidekick — Agent Health",
        "description": "The agent's own token usage and estimated LLM cost — self-observability.",
        "tags": ["sidekick", "gen-ai", "self-observability"],
        "layout": [
            {"h": 6, "w": 6, "x": 0, "y": 0, "i": "agent-tokens", "moved": False, "static": False},
            {"h": 6, "w": 6, "x": 6, "y": 0, "i": "agent-cost", "moved": False, "static": False},
        ],
        "widgets": [w1, w2],
        "variables": {},
    }
    mcp = SigNozMCP()
    await mcp.connect()
    out = await mcp.call_tool("signoz_create_dashboard", payload)
    print(out[:500])
    await mcp.close()


if __name__ == "__main__":
    asyncio.run(main())
