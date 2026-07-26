"""Configuration loaded from environment / .env."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


@dataclass
class Config:
    llm_provider: str = os.getenv("LLM_PROVIDER", "groq")
    groq_api_key: str = os.getenv("GROQ_API_KEY", "")
    groq_model: str = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "llama3.1")
    ollama_host: str = os.getenv("OLLAMA_HOST", "http://localhost:11434")

    signoz_url: str = os.getenv("SIGNOZ_URL", "http://localhost:8080")
    signoz_mcp_url: str = os.getenv("SIGNOZ_MCP_URL", "http://localhost:8000/mcp")
    signoz_api_key: str = os.getenv("SIGNOZ_API_KEY", "")

    otlp_endpoint: str = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4317")
    otel_service_name: str = os.getenv("OTEL_SERVICE_NAME", "sre-sidekick")

    # Tool names that mutate SigNoz state -> require human confirmation.
    write_tool_markers: tuple[str, ...] = ("create", "update", "delete", "import", "add", "set")

    # Curated subset of the 41 SigNoz tools exposed to the LLM. Keeps the request
    # under Groq's free-tier 12k tokens/min limit AND sharpens tool selection.
    # Covers the full read -> diagnose -> act workflow.
    tool_allowlist: tuple[str, ...] = (
        # --- read / diagnose ---
        # (service latency/errors come from our get_services_health wrapper, which
        #  normalises nanoseconds->ms and fraction->% so numbers are always correct)
        "signoz_get_service_top_operations",
        "signoz_list_metrics",
        "signoz_query_metrics",
        "signoz_search_traces",
        "signoz_search_logs",
        "signoz_list_dashboards",
        "signoz_list_alerts",
        # --- act (write) ---
        # import_dashboard takes a simple template path -> reliable for the LLM,
        # unlike create_dashboard whose deep widget/layout JSON the model mis-formats.
        "signoz_list_dashboard_templates",
        "signoz_import_dashboard",
        # create_latency_alert is our OWN simple wrapper (see agent.py), not a raw MCP tool.
    )

    def is_write_tool(self, tool_name: str) -> bool:
        low = tool_name.lower()
        return any(m in low for m in self.write_tool_markers)


config = Config()
