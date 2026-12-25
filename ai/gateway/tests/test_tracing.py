import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from common.logs import request_id
from gateway.adapters.llm import Completion, TextStream, Usage
from gateway.core import Gateway
from gateway.errors import GatewayError
from gateway.registry import load_registry
from gateway.tracing import setup_tracing

pytestmark = pytest.mark.anyio

PROMPT = "secret repo code"
_exporter = InMemorySpanExporter()


@pytest.fixture(scope="module", autouse=True)
def provider():
    # The global provider can be set only once per process.
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(_exporter))
    trace.set_tracer_provider(tracer_provider)


@pytest.fixture
def spans():
    _exporter.clear()
    return _exporter.get_finished_spans


class FakeLLM:
    def __init__(self, error=None):
        self.error = error

    async def chat(self, name, role, messages, **params):
        if self.error:
            raise self.error
        return Completion("reply " + PROMPT, role.model, True, 11, 3)

    async def stream(self, name, role, messages):
        usage = Usage()

        async def chunks():
            yield "a"
            usage.prompt_tokens, usage.completion_tokens = 5, 2

        return TextStream(role.model, False, chunks(), usage)


def gateway(registry, llm):
    return Gateway(
        registry, llm=llm, embedder=object(), transcriber=object(), speaker=object()
    )


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    return load_registry()


def _texts(span):
    return " ".join(str(v) for v in span.attributes.values())


async def test_chat_span_has_metadata_but_no_text(registry, spans):
    token = request_id.set("turn-7")
    try:
        await gateway(registry, FakeLLM()).chat(
            "planner", [{"role": "user", "content": PROMPT}]
        )
    finally:
        request_id.reset(token)
    (span,) = spans()
    assert span.name == "chat"
    assert span.attributes["gateway.role"] == "planner"
    assert span.attributes["llm.token_count.total"] == 14
    assert span.attributes["gateway.fallback"] is True
    assert span.attributes["request.id"] == "turn-7"
    assert PROMPT not in _texts(span)


async def test_stream_span_ends_with_the_stream(registry, spans):
    stream = await gateway(registry, FakeLLM()).stream("interviewer", [])
    assert not spans()  # still open while the stream runs
    assert [c async for c in stream.chunks] == ["a"]
    (span,) = spans()
    assert span.attributes["llm.token_count.prompt"] == 5


async def test_failed_call_records_only_the_error_type(registry, spans):
    with pytest.raises(GatewayError):
        await gateway(registry, FakeLLM(GatewayError(PROMPT))).chat("planner", [])
    (span,) = spans()
    assert span.status.status_code is StatusCode.ERROR
    assert span.status.description == "GatewayError"
    assert not span.events  # no exception event, whose message could hold text
    assert PROMPT not in _texts(span)


def test_tracing_is_off_without_an_endpoint(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    assert setup_tracing("gateway") is None
