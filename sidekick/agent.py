"""The SRE Sidekick agent loop: LLM reasoning ⇄ SigNoz MCP tools.

- READ tools run autonomously.
- WRITE tools (create/update/delete dashboards & alerts) go through a
  human-in-the-loop confirmation unless auto-mode is on.
- Every agent run, LLM call, and tool call is wrapped in an OpenTelemetry span
  and exported to SigNoz, so the agent is observable in the same platform it queries.
"""
from __future__ import annotations

import logging
from typing import Awaitable, Callable

from opentelemetry.trace import SpanKind, Status, StatusCode

log = logging.getLogger("sidekick.agent")

from .config import config
from .custom_tools import CUSTOM_HANDLERS, CUSTOM_TOOL_SCHEMAS
from .llm import LLM, ChatResult
from .mcp_client import SigNozMCP
from .telemetry import get_tracer, record_llm_usage

SYSTEM_PROMPT = """You are "SRE Sidekick", an expert Site Reliability Engineer assistant.
You help engineers understand and fix production issues by querying a SigNoz
observability backend through the provided tools (traces, metrics, logs, alerts,
dashboards).

Guidelines:
- Always ground your answers in real data fetched via the tools. Never invent metrics.
- Start by discovering what exists (services, metrics, alerts) before deep-diving.
- When investigating "why is X slow/broken", look at latency, error rates, and recent traces.
- Be concise and specific: name the service, the metric, the number, and the likely cause.

Operational hints (important):
- For "which service is slow/unhealthy" or listing services, use get_services_health — it
  returns latency already in milliseconds and error rate as a percentage, sorted worst-first.
  Report those numbers as-is (they are clean). Do not do unit math yourself.
- Be efficient: get_services_health ALREADY gives latency + error rate for every service in ONE
  call — that answers most "investigate/what's wrong" questions on its own. Only call
  signoz_get_service_top_operations if the user asks for operation-level detail on ONE named
  service, and call it at most once. Aim to answer in 1-2 tool calls; do not keep drilling.
- Time windows: pass a range like "1h", "30m", "24h" (or omit). Never pass "1 hour ago" or "now".

IMPORTANT — read vs. act:
- For a QUESTION (which service is slow? what's wrong with X? show me errors), just
  investigate and ANSWER. Do NOT create dashboards or alerts. Answering is the whole job.
- Only use a WRITE tool when the user EXPLICITLY asks to create/import/add/set up a
  dashboard or an alert. Never volunteer a write for a plain diagnostic question.
- You MAY end an answer by *suggesting* in one sentence that a dashboard or alert could help —
  but do not call the write tool unless the user then agrees or asked for it up front.

When the user asks you to act, CALL THE TOOL DIRECTLY — do NOT ask for confirmation or for
parameters in text (the system automatically prompts the user to approve before any write runs).
Never say "let me know if you'd like me to" and never ask "what threshold?" — pick a sensible
default and call the tool.
- Dashboard: signoz_import_dashboard with path apm/apm-metrics.json (for service health).
- Self-monitoring dashboard: create_agent_health_dashboard.
- Alert: create_metric_alert with a real metric_name (e.g. app.email.latency.max) and a
  reasonable threshold (e.g. 300 for that metric) if the user didn't specify one.
Only do what the user's LATEST message asks — do not repeat earlier actions. After the write
completes, state exactly what was created.
"""

# Callback types provided by the CLI.
EmitFn = Callable[[str, str], None]           # (kind, message)
ConfirmFn = Callable[[str, dict], Awaitable[bool]]  # (tool_name, args) -> approved?


class Agent:
    def __init__(
        self,
        llm: LLM,
        mcp: SigNozMCP,
        auto: bool,
        emit: EmitFn,
        confirm: ConfirmFn,
        max_steps: int = 6,
    ) -> None:
        self.llm = llm
        self.mcp = mcp
        self.auto = auto
        self.emit = emit
        self.confirm = confirm
        self.max_steps = max_steps
        self.messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
        self.tracer = get_tracer()
        self.total_cost = 0.0
        self.total_tokens = 0

    async def run(self, user_text: str) -> str:
        self.messages.append({"role": "user", "content": user_text})
        tools = self.mcp.openai_tools() + CUSTOM_TOOL_SCHEMAS
        self._declined_write: str | None = None

        with self.tracer.start_as_current_span("agent.run", kind=SpanKind.SERVER) as run_span:
            run_span.set_attribute("sidekick.user_query", user_text)
            run_span.set_attribute("sidekick.auto_mode", self.auto)
            log.info("Agent run started: %s", user_text)

            for step in range(self.max_steps):
                result = await self._llm_step(tools, step)

                if not result.tool_calls:
                    final = result.content or "(no response)"
                    run_span.set_attribute("sidekick.steps", step + 1)
                    run_span.set_attribute("sidekick.total_tokens", self.total_tokens)
                    run_span.set_attribute("sidekick.total_cost_usd", round(self.total_cost, 6))
                    log.info("Agent run finished in %d step(s), %d tokens", step + 1, self.total_tokens)
                    return final

                # Record the assistant message that requested tools.
                self.messages.append(result.raw_message)
                for call in result.tool_calls:
                    await self._handle_tool_call(call)

                # A declined write ends the run cleanly instead of the model re-proposing it.
                if self._declined_write:
                    return (
                        f"I proposed **{self._declined_write}**, but it wasn't approved — so I "
                        f"made no changes. Approve it (or enable auto-approve) to apply it."
                    )

            return "Reached step limit without a final answer."

    async def _llm_step(self, tools: list[dict], step: int) -> ChatResult:
        with self.tracer.start_as_current_span("llm.call", kind=SpanKind.CLIENT) as span:
            span.set_attribute("sidekick.step", step)
            result = await self.llm.complete(self.messages, tools)
            cost = record_llm_usage(
                span, result.model, result.input_tokens, result.output_tokens
            )
            self.total_cost += cost
            self.total_tokens += result.input_tokens + result.output_tokens
            return result

    async def _handle_tool_call(self, call) -> None:
        is_write = config.is_write_tool(call.name)
        with self.tracer.start_as_current_span(f"tool.{call.name}", kind=SpanKind.CLIENT) as span:
            span.set_attribute("sidekick.tool", call.name)
            span.set_attribute("sidekick.tool.is_write", is_write)

            if is_write and not self.auto:
                self.emit("propose", f"{call.name}  args={call.arguments}")
                approved = await self.confirm(call.name, call.arguments)
                span.set_attribute("sidekick.tool.approved", approved)
                if not approved:
                    self.emit("declined", call.name)
                    self._declined_write = call.name
                    self._append_tool_result(call.id, "User declined this action. Do not retry it.")
                    span.set_status(Status(StatusCode.OK, "declined by user"))
                    return

            self.emit("tool", f"{call.name}  {call.arguments if call.arguments else ''}")
            log.info("Tool call: %s args=%s (write=%s)", call.name, call.arguments, is_write)
            try:
                if call.name in CUSTOM_HANDLERS:
                    output = await CUSTOM_HANDLERS[call.name](self.mcp, call.arguments)
                else:
                    output = await self.mcp.call_tool(call.name, call.arguments)
            except Exception as exc:  # surface tool failures back to the LLM
                output = f"[tool exception] {exc}"
                span.set_status(Status(StatusCode.ERROR, str(exc)))
            span.set_attribute("sidekick.tool.output_chars", len(output))
            self._append_tool_result(call.id, output)

    def _append_tool_result(self, tool_call_id: str, content: str) -> None:
        # Keep tool outputs compact so a multi-step run stays under the free-tier
        # per-request token budget (large trace/metric blobs otherwise blow past it).
        if len(content) > 2500:
            content = content[:2500] + "\n…[truncated]"
        self.messages.append(
            {"role": "tool", "tool_call_id": tool_call_id, "content": content}
        )
