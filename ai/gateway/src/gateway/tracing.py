"""OpenTelemetry traces of every model call, sent to Phoenix over OTLP/HTTP (D125).

Spans carry metadata only: role, model, tokens, sizes, status, request id. Never
prompt or reply text, audio or transcripts (D126). Off unless
OTEL_EXPORTER_OTLP_ENDPOINT is set; the exporter reads the standard OTEL_* env vars.
"""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span, Status, StatusCode

from common.logs import request_id

ENDPOINT_ENV = "OTEL_EXPORTER_OTLP_ENDPOINT"

_tracer = trace.get_tracer("gateway")


def setup_tracing(service: str) -> TracerProvider | None:
    """Install the exporter if an endpoint is set; None means tracing is off."""
    if not os.environ.get(ENDPOINT_ENV):
        return None
    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    # Batched in a background thread, so a slow or absent Phoenix never delays a call.
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    return provider


def start(name: str, kind: str, **attributes: Any) -> Span:
    """A span the caller ends: streams outlive the call that starts them."""
    span = _tracer.start_span(name)
    # OpenInference's span kind (LLM, EMBEDDING...) picks Phoenix's view of the span.
    span.set_attributes({"openinference.span.kind": kind, **attributes})
    if rid := request_id.get():
        span.set_attribute("request.id", rid)
    return span


def fail(span: Span, error: BaseException) -> None:
    # The type only: an exception's message or traceback could hold prompt text.
    span.set_attribute("error.type", type(error).__name__)
    span.set_status(Status(StatusCode.ERROR, type(error).__name__))


@contextmanager
def traced(name: str, kind: str, **attributes: Any) -> Iterator[Span]:
    span = start(name, kind, **attributes)
    try:
        yield span
    except BaseException as e:
        fail(span, e)
        raise
    finally:
        span.end()


def llm_usage(span: Span, model: str, fallback: bool, prompt: int, completion: int):
    span.set_attributes(
        {
            "llm.model_name": model,
            "gateway.fallback": fallback,
            "llm.token_count.prompt": prompt,
            "llm.token_count.completion": completion,
            "llm.token_count.total": prompt + completion,
        }
    )
