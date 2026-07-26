"""OpenTelemetry self-instrumentation for the SRE Sidekick.

The agent observes itself: every agent run, LLM call, and tool call becomes a span,
and token usage / estimated cost become metrics. All of it is exported to the local
SigNoz instance so the agent shows up as a first-class service in SigNoz — the
"the agent that reads observability is itself observable" loop.

Token/cost attributes follow the OpenTelemetry GenAI semantic conventions.
"""
from __future__ import annotations

import logging

from opentelemetry import metrics, trace
from opentelemetry._logs import set_logger_provider
from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from .config import config

# Approx. published Groq pricing (USD per token) for llama-3.3-70b-versatile.
# Used only to render an *estimated* cost so the token-cost story is visible in SigNoz.
_PRICE_PER_INPUT_TOKEN = 0.59 / 1_000_000
_PRICE_PER_OUTPUT_TOKEN = 0.79 / 1_000_000

_tracer: trace.Tracer | None = None
_token_counter = None
_cost_counter = None


def _endpoint() -> str:
    # OTLP gRPC exporter wants host:port without the scheme.
    return config.otlp_endpoint.replace("http://", "").replace("https://", "")


def setup_telemetry() -> trace.Tracer:
    """Initialise tracing + metrics exporting to SigNoz. Idempotent."""
    global _tracer, _token_counter, _cost_counter
    if _tracer is not None:
        return _tracer

    resource = Resource.create(
        {
            "service.name": config.otel_service_name,
            "service.version": "0.1.0",
        }
    )

    # --- Traces ---
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=_endpoint(), insecure=True))
    )
    trace.set_tracer_provider(provider)

    # --- Metrics ---
    reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(endpoint=_endpoint(), insecure=True),
        export_interval_millis=5000,
    )
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[reader]))
    meter = metrics.get_meter("sidekick")

    # --- Logs (correlated with traces via trace_id/span_id) ---
    log_provider = LoggerProvider(resource=resource)
    log_provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter(endpoint=_endpoint(), insecure=True))
    )
    set_logger_provider(log_provider)
    handler = LoggingHandler(level=logging.INFO, logger_provider=log_provider)
    agent_logger = logging.getLogger("sidekick.agent")
    agent_logger.setLevel(logging.INFO)
    agent_logger.addHandler(handler)
    agent_logger.propagate = False
    _token_counter = meter.create_counter(
        "gen_ai.client.token.usage", unit="token", description="LLM tokens used by the agent"
    )
    _cost_counter = meter.create_counter(
        "gen_ai.client.cost.usd", unit="usd", description="Estimated LLM cost in USD"
    )

    _tracer = trace.get_tracer("sidekick")
    return _tracer


def get_tracer() -> trace.Tracer:
    return setup_telemetry()


def estimate_cost(input_tokens: int, output_tokens: int) -> float:
    return input_tokens * _PRICE_PER_INPUT_TOKEN + output_tokens * _PRICE_PER_OUTPUT_TOKEN


def record_llm_usage(span: trace.Span, model: str, input_tokens: int, output_tokens: int) -> float:
    """Attach GenAI-semconv token attributes to a span and emit metrics. Returns est. cost."""
    cost = estimate_cost(input_tokens, output_tokens)
    span.set_attribute("gen_ai.system", config.llm_provider)
    span.set_attribute("gen_ai.request.model", model)
    span.set_attribute("gen_ai.usage.input_tokens", input_tokens)
    span.set_attribute("gen_ai.usage.output_tokens", output_tokens)
    span.set_attribute("gen_ai.usage.total_tokens", input_tokens + output_tokens)
    span.set_attribute("gen_ai.usage.cost_usd", round(cost, 6))

    attrs = {"gen_ai.request.model": model, "gen_ai.system": config.llm_provider}
    if _token_counter:
        _token_counter.add(input_tokens, {**attrs, "gen_ai.token.type": "input"})
        _token_counter.add(output_tokens, {**attrs, "gen_ai.token.type": "output"})
    if _cost_counter:
        _cost_counter.add(cost, attrs)
    return cost


def shutdown() -> None:
    """Flush pending spans/metrics before exit."""
    provider = trace.get_tracer_provider()
    if hasattr(provider, "shutdown"):
        provider.shutdown()
    mp = metrics.get_meter_provider()
    if hasattr(mp, "shutdown"):
        mp.shutdown()
