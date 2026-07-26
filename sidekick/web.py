"""Web UI for SRE Sidekick — chat + live service-health panel.

Serves a single page: ask the agent on the left, watch a live latency/error table on
the right (auto-refreshing), with links into SigNoz for the dashboards it creates.

Run:  python -m sidekick.web   ->  http://localhost:8600
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .agent import Agent
from .config import config
from .custom_tools import get_services_health
from .llm import LLM
from .mcp_client import SigNozMCP
from .telemetry import setup_telemetry, shutdown

app = FastAPI(title="SRE Sidekick")
_STATIC = Path(__file__).parent / "static"

state: dict = {"steps": [], "auto": True, "diagnoses": [], "pending": None, "decision": None}
lock = asyncio.Lock()


class ChatIn(BaseModel):
    message: str
    auto: bool = True


async def _diagnose_alert(alert_name: str) -> None:
    """Run a FRESH agent to auto-investigate a fired alert; store the finding for the UI."""
    # A fresh agent (own clean history) so the diagnosis isn't polluted by chat context.
    agent = Agent(LLM(), state["mcp"], auto=True, emit=lambda k, m: None,
                  confirm=lambda t, a: _true())
    prompt = (
        f"A SigNoz alert '{alert_name}' just fired. Use get_services_health once to check "
        f"latency and error rates, then give a concise one-paragraph root-cause hypothesis. "
        f"Do not create anything."
    )
    async with lock:
        try:
            answer = await agent.run(prompt)
        except Exception as exc:  # noqa: BLE001
            answer = _friendly_error(exc)
    state["diagnoses"].insert(0, {"alert": alert_name, "finding": answer})
    del state["diagnoses"][10:]


async def _true() -> bool:
    return True


@app.on_event("startup")
async def _startup() -> None:
    setup_telemetry()
    mcp = SigNozMCP()
    await mcp.connect()

    def emit(kind: str, message: str) -> None:
        state["steps"].append({"kind": kind, "message": message})

    state["decision_event"] = asyncio.Event()

    async def confirm(tool_name: str, args: dict) -> bool:
        # Auto-approve mode: proceed. Otherwise pause and wait for a UI Approve/Reject click.
        if state["auto"]:
            return True
        state["pending"] = {"tool": tool_name, "args": args}
        state["decision"] = None
        state["decision_event"].clear()
        try:
            await asyncio.wait_for(state["decision_event"].wait(), timeout=120)
        except asyncio.TimeoutError:
            state["pending"] = None
            return False
        state["pending"] = None
        return bool(state["decision"])

    state["mcp"] = mcp
    state["emit"] = emit
    state["confirm"] = confirm


@app.on_event("shutdown")
async def _shutdown() -> None:
    if state.get("mcp"):
        await state["mcp"].close()
    shutdown()


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(_STATIC / "index.html")


@app.get("/api/health")
async def health() -> JSONResponse:
    async with lock:
        raw = await get_services_health(state["mcp"], {"time_range": "1h"})
    return JSONResponse(json.loads(raw))


@app.post("/api/chat")
async def chat(body: ChatIn) -> JSONResponse:
    async with lock:
        state["steps"] = []
        state["auto"] = body.auto
        # Fresh agent per question: always queries SigNoz tools (no answering from stale
        # context) and avoids cross-question bleed — ideal for a clean demo.
        agent = Agent(LLM(), state["mcp"], auto=body.auto,
                      emit=state["emit"], confirm=state["confirm"])
        try:
            answer = await agent.run(body.message)
        except Exception as exc:  # never return a raw 500 to the UI
            answer = _friendly_error(exc)
        steps = list(state["steps"])
        tokens = agent.total_tokens
        cost = agent.total_cost
    return JSONResponse(
        {"answer": answer, "steps": steps, "tokens": tokens, "cost": round(cost, 6)}
    )


def _friendly_error(exc: Exception) -> str:
    msg = str(exc)
    if "per day" in msg or "TPD" in msg:
        return ("⚠️ Groq's free-tier daily token limit (100k/day) is used up. It resets in "
                "a couple of hours — or switch GROQ_MODEL in .env to another free model "
                "(e.g. llama-3.1-8b-instant) to keep going. Everything else is working.")
    if "rate_limit" in msg or "429" in msg or "413" in msg:
        return "⚠️ Hit Groq's per-minute rate limit. Wait a few seconds and try again."
    return f"⚠️ Something went wrong: {msg[:200]}"


@app.get("/api/signoz")
async def signoz_url() -> JSONResponse:
    return JSONResponse({"url": config.signoz_url})


@app.post("/webhook/alert")
async def alert_webhook(payload: dict) -> JSONResponse:
    """Receives SigNoz alert firings and triggers an autonomous agent diagnosis.

    Accepts SigNoz's alertmanager-style payload, or {"alert": "..."} from the demo button.
    """
    name = payload.get("alert")
    if not name:
        alerts = payload.get("alerts") or []
        if alerts:
            name = (alerts[0].get("labels") or {}).get("alertname", "unknown alert")
    name = name or "unknown alert"
    # run diagnosis in the background so the webhook returns fast
    asyncio.create_task(_diagnose_alert(name))
    return JSONResponse({"status": "diagnosing", "alert": name})


@app.get("/api/diagnoses")
async def diagnoses() -> JSONResponse:
    return JSONResponse({"diagnoses": state["diagnoses"]})


@app.get("/api/pending")
async def pending() -> JSONResponse:
    """The write action currently awaiting the user's approval (or null)."""
    return JSONResponse({"pending": state["pending"]})


class Decision(BaseModel):
    approved: bool


@app.post("/api/decide")
async def decide(body: Decision) -> JSONResponse:
    """User's Approve/Reject click for the pending write."""
    state["decision"] = body.approved
    ev = state.get("decision_event")
    if ev is not None:
        ev.set()
    return JSONResponse({"ok": True})


def main() -> None:
    import uvicorn

    # bind to 0.0.0.0 so the SigNoz container can reach the webhook via host.docker.internal
    uvicorn.run(app, host="0.0.0.0", port=8600, log_level="warning")


if __name__ == "__main__":
    main()
