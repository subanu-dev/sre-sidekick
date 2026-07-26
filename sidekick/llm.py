"""LLM provider abstraction (default: Groq free tier; Ollama for fully-offline).

Both providers speak the OpenAI-compatible chat/tool-calling schema, so the agent
loop stays provider-agnostic — swap by changing LLM_PROVIDER in .env, no code change.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import httpx

from .config import config

_MAX_RETRIES = 4


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class ChatResult:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    raw_message: dict = field(default_factory=dict)


def _clean_assistant_message(msg: Any) -> dict:
    """Rebuild a minimal assistant message (role/content/tool_calls) — provider SDKs
    add fields like 'annotations'/'reasoning' that the API rejects on the way back in."""
    out: dict = {"role": "assistant", "content": msg.content or ""}
    tcs = getattr(msg, "tool_calls", None) or []
    if tcs:
        out["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.function.name, "arguments": tc.function.arguments},
            }
            for tc in tcs
        ]
    return out


def _parse_tool_calls(message: Any) -> list[ToolCall]:
    calls = []
    for tc in getattr(message, "tool_calls", None) or []:
        try:
            args = json.loads(tc.function.arguments or "{}")
        except json.JSONDecodeError:
            args = {}
        calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args))
    return calls


class LLM:
    def __init__(self) -> None:
        self.provider = config.llm_provider
        self.model = config.groq_model if self.provider == "groq" else config.ollama_model
        if self.provider == "groq":
            from groq import AsyncGroq

            self._client = AsyncGroq(api_key=config.groq_api_key)

    async def complete(self, messages: list[dict], tools: list[dict] | None = None) -> ChatResult:
        if self.provider == "groq":
            return await self._complete_groq(messages, tools)
        return await self._complete_ollama(messages, tools)

    async def _complete_groq(self, messages: list[dict], tools: list[dict] | None) -> ChatResult:
        from groq import RateLimitError

        kwargs: dict = {"model": self.model, "messages": messages, "temperature": 0.2}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        # Free-tier tokens/minute can be hit mid-conversation; back off and retry.
        # A per-DAY limit won't clear for hours, so fail fast instead of stalling.
        for attempt in range(_MAX_RETRIES):
            try:
                resp = await self._client.chat.completions.create(**kwargs)
                break
            except RateLimitError as exc:
                if "per day" in str(exc) or "TPD" in str(exc) or attempt == _MAX_RETRIES - 1:
                    raise
                await asyncio.sleep(8 * (attempt + 1))
        msg = resp.choices[0].message
        usage = resp.usage
        return ChatResult(
            content=msg.content,
            tool_calls=_parse_tool_calls(msg),
            input_tokens=getattr(usage, "prompt_tokens", 0),
            output_tokens=getattr(usage, "completion_tokens", 0),
            model=self.model,
            raw_message=_clean_assistant_message(msg),
        )

    async def _complete_ollama(self, messages: list[dict], tools: list[dict] | None) -> ChatResult:
        # Ollama exposes an OpenAI-compatible endpoint at /v1/chat/completions.
        payload: dict = {"model": self.model, "messages": messages, "stream": False}
        if tools:
            payload["tools"] = tools
        async with httpx.AsyncClient(timeout=120) as client:
            r = await client.post(f"{config.ollama_host}/v1/chat/completions", json=payload)
            r.raise_for_status()
            data = r.json()
        choice = data["choices"][0]["message"]
        usage = data.get("usage", {})

        class _M:  # minimal shim so _parse_tool_calls works uniformly
            def __init__(self, m):
                self.tool_calls = [
                    type("TC", (), {
                        "id": tc.get("id", f"call_{i}"),
                        "function": type("F", (), {
                            "name": tc["function"]["name"],
                            "arguments": json.dumps(tc["function"].get("arguments", {}))
                            if isinstance(tc["function"].get("arguments"), dict)
                            else tc["function"].get("arguments", "{}"),
                        }),
                    }) for i, tc in enumerate(m.get("tool_calls", []) or [])
                ]

        shim = _M(choice)
        return ChatResult(
            content=choice.get("content"),
            tool_calls=_parse_tool_calls(shim),
            input_tokens=usage.get("prompt_tokens", 0),
            output_tokens=usage.get("completion_tokens", 0),
            model=self.model,
            raw_message=_clean_assistant_message(
                type("Msg", (), {"content": choice.get("content"), "tool_calls": shim.tool_calls})
            ),
        )
