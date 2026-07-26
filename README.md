# 🧑‍🚒 SRE Sidekick — an AI agent that *reads, explains, and manages* your SigNoz observability

> Ask your telemetry questions in plain English. The agent investigates real traces,
> metrics, and logs through the **SigNoz MCP server**, tells you the root cause, and —
> with your approval — creates the dashboards and alerts to stop the problem recurring.
> And because the agent is **instrumented with OpenTelemetry**, it shows up as a
> first-class service *inside the very SigNoz it queries.*

Built for the **[Agents of SigNoz](https://www.wemakedevs.org/hackathons/signoz)** hackathon — Track 1: AI & Agent Observability.

---

## The problem

> *"AI agents chain LLM calls, invoke tools, and make decisions autonomously. When
> latency spikes or costs explode, you're flying blind. You can't debug what you can't see."*

An on-call engineer already drowns in dashboards. Bolting an AI agent on top usually makes
observability *worse* — one more opaque black box. **SRE Sidekick flips that:** the agent is
both a *consumer* of observability (it reads SigNoz to answer questions) **and** a *producer*
of it (its own reasoning, tool calls, and token cost are traced back into SigNoz).

## What it does

| Capability | How |
|---|---|
| 🔎 **Investigate** | Answers "why is checkout slow?" using real traces/metrics/logs via the SigNoz MCP server (41 tools). |
| 🩺 **Root-cause** | Correlates latency, error rate, and top operations across services and reports specifics. |
| 🛠️ **Act (with approval)** | Imports an APM dashboard and creates threshold alerts — **human-in-the-loop** confirms every write. |
| 👁️ **Observe itself** | Every agent run / LLM call / tool call is an OpenTelemetry span; token usage & estimated cost follow the [GenAI semantic conventions](https://opentelemetry.io/docs/specs/semconv/gen-ai/). |
| 🔌 **Model-agnostic** | Provider-swappable via one env var — Groq, a self-hosted model (Ollama), or any hosted LLM. No vendor lock-in. |

## Architecture

```
                    ┌─────────────────────────────────────────────┐
   "why is          │                  SRE Sidekick (this repo)    │
    payment slow?"  │   ┌──────────┐   ┌──────────┐   ┌─────────┐  │
   ───────────────► │   │   CLI    │──►│  Agent   │──►│  Groq   │  │
                    │   └──────────┘   │  loop    │◄──│  LLM    │  │
                    │                  └────┬─────┘   └─────────┘  │
                    │            reads/acts │      self-instruments│
                    └───────────────────────┼──────────────┬──────┘
                          SigNoz MCP (41 tools)      OTLP traces + metrics
                                            │              │
                    ┌───────────────────────▼──────────────▼──────┐
                    │                  SigNoz (self-hosted)        │
                    │   traces · metrics · logs · dashboards ·     │
                    │   alerts   ── installed via Foundry ──       │
                    └───────────────────────▲──────────────────────┘
                                            │ OTLP
                          opentelemetry-demo-lite (sample e-commerce app)
```

The agent talks to SigNoz **two ways at once**: it *pulls* answers through the MCP server, and
it *pushes* its own telemetry through OTLP — so it appears in `Services` next to the app it's debugging.

## Tech stack

- **SigNoz** (self-hosted) + **SigNoz MCP server** — installed reproducibly with **[Foundry](https://signoz.io/blog/introducing-signoz-foundry/)** (`casting.yaml`)
- **OpenTelemetry** Python SDK — traces + metrics, GenAI semantic conventions
- **Groq** (or Ollama / any hosted model) — provider-swappable LLM, chosen via one env var
- **Python 3.11**, `mcp`, `rich`

## Quick start (reproducible)

> Prereqs: Docker Desktop (give it ~6–8 GB RAM), Python 3.11+, a free [Groq API key](https://console.groq.com).

**1. Install SigNoz + MCP server via Foundry**
```bash
curl -fsSL https://signoz.io/foundry.sh | bash
foundryctl cast -f casting.yaml        # uses the casting.yaml in this repo
# SigNoz UI: http://localhost:8080  (create a local admin login on first visit)
# create a Service Account key: Settings → Service Accounts → sre-sidekick → Keys
```

**2. Generate sample telemetry** (a system for the agent to investigate)
```bash
git clone https://github.com/SigNoz/opentelemetry-demo-lite.git
cd opentelemetry-demo-lite
printf 'OTLP_ENDPOINT=host.docker.internal:4317\nOTLP_INSECURE=true\nRPS=5\n' > .env
docker compose up -d
cd ..
```

**3. Configure & run the agent**
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # then fill in GROQ_API_KEY and SIGNOZ_API_KEY

python -m sidekick.web    # Web UI  -> http://localhost:8600   (recommended)
# or
python -m sidekick.cli    # terminal chat
```

> Get a free `GROQ_API_KEY` at console.groq.com (no card). Create `SIGNOZ_API_KEY` in the
> SigNoz UI under Settings → Service Accounts → (create) → Keys. If your SigNoz UI runs on a
> port other than 8080, set `SIGNOZ_URL` in `.env` accordingly.

## Usage

**Web UI** (`python -m sidekick.web` → http://localhost:8600): chat on the left, a live
service-health panel on the right, a **🔔 Simulate alert** button that triggers the
alert→auto-diagnose loop, and an auto-approve toggle for writes.

**CLI:**
```bash
python -m sidekick.cli                                   # interactive
python -m sidekick.cli "Which service has the worst latency right now?"   # one-shot
python -m sidekick.cli --auto "Import an APM dashboard for payment."      # hands-free writes
```

**Things to ask it:** *"Which service is slowest?"*, *"Investigate checkout and payment"*,
*"Import an APM dashboard for payment"*, *"Create an alert if email latency spikes"*,
*"Create a dashboard to monitor yourself"*.

Example session:
```
You: Investigate the payment service health over the last 30 minutes.
  → tool: signoz_list_services
  → tool: signoz_get_service_top_operations
SRE Sidekick: payment p99 latency is ~10s and error rate 3.68% (checkout ~25s).
  ⚠ proposed write: signoz_import_dashboard {path: apm/apm-metrics.json}
  Approve write? (y/n) > y
  → tool: signoz_import_dashboard
SRE Sidekick: Imported the APM Metrics dashboard for payment.
tokens: 5984 | est. cost: $0.0036 | traces → SigNoz
```

## The human-in-the-loop design

Read tools run autonomously. **Write** tools (`import_dashboard`, `create_metric_alert`) are
gated: the agent *proposes* the change and waits for `y/n`. `--auto` opts into hands-free mode.
This models responsible agent autonomy — the agent never silently mutates your monitoring.

## Watching the agent watch itself

After a few queries, open SigNoz → **Services** and you'll see **`sre-sidekick`** listed next to
`payment`, `checkout`, etc. Open a trace to see `agent.run → llm.call → tool.signoz_*` spans, each
carrying `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, and `gen_ai.usage.cost_usd`.

## Project layout

```
sidekick/
  config.py        env config + curated tool allowlist
  telemetry.py     OpenTelemetry setup, GenAI token/cost attributes
  mcp_client.py    SigNoz MCP client (discovers + compresses tool schemas)
  llm.py           provider-agnostic LLM (Groq / Ollama) with rate-limit retry
  agent.py         the read → diagnose → act loop, human-in-the-loop writes
  custom_tools.py  simple wrappers over complex SigNoz write APIs
  cli.py           the chat interface
casting.yaml       Foundry deployment (SigNoz + MCP)
```

## AI-assistant disclosure

Per hackathon rules: this project was built with the assistance of **Claude Code (Anthropic)**
as an AI coding assistant for coding and documentation. All architecture decisions, testing,
and integration were directed and verified by the author.

## License

MIT
