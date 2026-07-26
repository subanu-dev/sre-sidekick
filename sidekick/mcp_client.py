"""Client for the self-hosted SigNoz MCP server (Streamable HTTP transport).

Discovers the 40+ SigNoz tools dynamically (query traces/metrics/logs, manage
dashboards & alerts) so the agent is never hard-coded to a fixed tool list.
"""
from __future__ import annotations

from contextlib import AsyncExitStack
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from .config import config


def _first_sentence(text: str | None, limit: int = 200) -> str:
    if not text:
        return ""
    text = text.strip().split("\n")[0]
    if "." in text:
        text = text.split(".")[0] + "."
    return text[:limit]


def _compress_schema(schema: dict | None) -> dict:
    """Recursively drop token-heavy fields (description/examples/title/default) from a
    JSON schema, keeping only the structural keys the LLM needs to build valid args."""
    if not schema:
        return {"type": "object", "properties": {}}
    drop = {"description", "examples", "example", "title", "default", "$schema"}

    def prune(node):
        if isinstance(node, dict):
            return {k: prune(v) for k, v in node.items() if k not in drop}
        if isinstance(node, list):
            return [prune(x) for x in node]
        return node

    return prune(schema)


class SigNozMCP:
    def __init__(self) -> None:
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self.tools: list[Any] = []

    async def connect(self) -> None:
        self._stack = AsyncExitStack()
        headers = {"SIGNOZ-API-KEY": config.signoz_api_key}
        read, write, _ = await self._stack.enter_async_context(
            streamablehttp_client(config.signoz_mcp_url, headers=headers)
        )
        self._session = await self._stack.enter_async_context(ClientSession(read, write))
        await self._session.initialize()
        result = await self._session.list_tools()
        self.tools = result.tools

    def tool_names(self) -> list[str]:
        return [t.name for t in self.tools]

    def openai_tools(self) -> list[dict]:
        """Expose a curated, compressed set of MCP tools in the Groq function-calling schema.

        Filtering to config.tool_allowlist and stripping verbose nested descriptions keeps
        the request small enough for Groq's free-tier token/min budget.
        """
        allow = set(config.tool_allowlist)
        specs = []
        for t in self.tools:
            if allow and t.name not in allow:
                continue
            specs.append(
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": _first_sentence(t.description),
                        "parameters": _compress_schema(t.inputSchema),
                    },
                }
            )
        return specs

    async def call_tool(self, name: str, arguments: dict) -> str:
        assert self._session is not None, "MCP session not connected"
        result = await self._session.call_tool(name, arguments)
        parts: list[str] = []
        for block in result.content:
            text = getattr(block, "text", None)
            parts.append(text if text is not None else str(block))
        out = "\n".join(parts).strip()
        if getattr(result, "isError", False):
            return f"[tool error] {out}"
        return out or "[tool returned no content]"

    async def close(self) -> None:
        if self._stack is not None:
            await self._stack.aclose()
            self._stack = None
            self._session = None
