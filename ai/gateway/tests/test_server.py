from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import numpy as np
from fastapi.testclient import TestClient

from gateway.adapters.llm import Completion, TextStream, Usage
from gateway.adapters.stt import Transcript
from gateway.errors import (
    DailyLimitError,
    GatewayError,
    InvalidAudioError,
    RequestTooLargeError,
)
from gateway.server import create_app


class FakeGateway:
    def __init__(self, status="ok", fail=None, chat_error=None, stream_error=None):
        self.status = status
        self.fail = fail
        self.chat_error = chat_error
        self.stream_error = stream_error
        self.chats = []
        self.closed = False
        limits = SimpleNamespace(max_texts=2, max_text_chars=10)
        self.registry = SimpleNamespace(
            embedder=limits,
            llm={"planner": None},
            stt=SimpleNamespace(max_audio_bytes=8),
            tts=SimpleNamespace(max_chars=5),
        )

    async def chat(self, role, messages, json_schema=None):
        self.chats.append((role, messages, json_schema))
        if self.chat_error:
            raise self.chat_error
        return Completion("{}", "big", True, 7, 2)

    async def stream(self, role, messages):
        self.chats.append((role, messages, None))
        if self.chat_error:
            raise self.chat_error
        usage = Usage()

        async def chunks():
            yield "Hel"
            yield "lo\nthere"
            if self.stream_error:
                raise self.stream_error
            usage.prompt_tokens, usage.completion_tokens = 7, 2

        return TextStream("big", False, chunks(), usage)

    async def start(self):
        pass

    async def aclose(self):
        self.closed = True

    def health(self):
        return {"status": self.status}

    async def embed(self, texts):
        if self.fail:
            raise self.fail
        return np.array([[len(t), 1.0] for t in texts], dtype=np.float32)

    async def transcribe(self, audio):
        if self.fail:
            raise self.fail
        return Transcript(f"{len(audio)} bytes", 1.5)

    async def speak(self, text):
        return b"RIFF" + text.encode()


def test_health_ok():
    gateway = FakeGateway("ok")
    with TestClient(create_app(lambda: gateway)) as client:
        assert client.get("/health").status_code == 200
    assert gateway.closed


def test_health_degraded_is_503():
    with TestClient(create_app(lambda: FakeGateway("degraded"))) as client:
        assert client.get("/health").status_code == 503


def _post_embed(json, gateway=None, headers=None):
    with TestClient(create_app(lambda: gateway or FakeGateway())) as client:
        return client.post("/embed", json=json, headers=headers)


def _error(response):
    error = response.json()["error"]
    assert error["request_id"] == response.headers["X-Request-ID"]
    return response.status_code, error["code"]


def test_embed_returns_one_vector_per_text():
    response = _post_embed({"texts": ["ab", "abc"]})
    assert response.status_code == 200
    assert response.json() == {"vectors": [[2.0, 1.0], [3.0, 1.0]]}


def test_embed_rejects_bad_requests_in_one_error_shape():
    assert _error(_post_embed({"texts": []})) == (422, "invalid_request")
    assert _error(_post_embed({"texts": ["a"], "extra": 1})) == (422, "invalid_request")
    too_many = _post_embed({"texts": ["a", "b", "c"]})
    assert _error(too_many)[0] == 413
    assert _error(_post_embed({"texts": ["x" * 11]}))[0] == 413


def test_validation_error_does_not_echo_input():
    response = _post_embed({"texts": "secret repo code"})
    assert "secret repo code" not in response.text


def test_gateway_errors_map_to_their_status():
    down = FakeGateway(fail=GatewayError("embedder is not loaded"))
    assert _error(_post_embed({"texts": ["a"]}, down)) == (503, "model_unavailable")
    limit = FakeGateway(fail=DailyLimitError("planner", datetime.now(UTC)))
    assert _error(_post_embed({"texts": ["a"]}, limit)) == (429, "daily_limit")


def test_unhandled_error_is_500_without_details():
    gateway = FakeGateway(fail=RuntimeError("gsk_secret leaked"))
    response = _post_embed({"texts": ["a"]}, gateway)
    assert _error(response) == (500, "internal")
    assert "gsk_secret" not in response.text


def test_request_id_is_kept_when_safe_and_replaced_when_not():
    ok = _post_embed({"texts": ["a"]}, headers={"X-Request-ID": "turn-42"})
    assert ok.headers["X-Request-ID"] == "turn-42"
    bad = _post_embed({"texts": ["a"]}, headers={"X-Request-ID": "x" * 100})
    assert bad.headers["X-Request-ID"] != "x" * 100


def _post_chat(json, gateway):
    with TestClient(create_app(lambda: gateway)) as client:
        return client.post("/chat", json=json)


CHAT = {
    "role": "planner",
    "messages": [{"role": "user", "content": "q"}],
    "json_schema": {"name": "Plan", "schema": {"type": "object"}},
}


def test_chat_passes_role_messages_and_schema():
    gateway = FakeGateway()
    response = _post_chat(CHAT, gateway)
    assert response.status_code == 200
    assert response.json() == {
        "text": "{}",
        "model": "big",
        "fallback": True,
        "prompt_tokens": 7,
        "completion_tokens": 2,
    }
    assert gateway.chats == [
        ("planner", CHAT["messages"], {"name": "Plan", "schema": {"type": "object"}})
    ]


def test_chat_rejects_bad_requests():
    gateway = FakeGateway()
    assert _post_chat({**CHAT, "role": "nope"}, gateway).status_code == 404
    assert _post_chat({**CHAT, "messages": []}, gateway).status_code == 422
    bad_role = {**CHAT, "messages": [{"role": "tool", "content": "x"}]}
    assert _post_chat(bad_role, gateway).status_code == 422
    bad_name = {**CHAT, "json_schema": {"name": "a b", "schema": {}}}
    assert _post_chat(bad_name, gateway).status_code == 422
    assert gateway.chats == []


def test_chat_maps_gateway_errors():
    retry_at = datetime.now(UTC) + timedelta(seconds=90)
    daily = _post_chat(CHAT, FakeGateway(chat_error=DailyLimitError("p", retry_at)))
    assert _error(daily) == (429, "daily_limit")
    assert 85 <= int(daily.headers["retry-after"]) <= 90
    too_large = FakeGateway(chat_error=RequestTooLargeError("big"))
    assert _error(_post_chat(CHAT, too_large)) == (413, "request_too_large")
    down = FakeGateway(chat_error=GatewayError())
    assert _error(_post_chat(CHAT, down)) == (503, "model_unavailable")


STREAM = {"role": "planner", "messages": [{"role": "user", "content": "q"}]}


def _post_stream(json, gateway):
    with TestClient(create_app(lambda: gateway)) as client:
        return client.post("/chat/stream", json=json)


def _events(response):
    """(event, data) pairs from an SSE body."""
    out = []
    for block in response.text.split("\n\n"):
        if block:
            event, data = block.split("\n")
            out.append((event.removeprefix("event: "), data.removeprefix("data: ")))
    return out


def test_chat_stream_sends_deltas_then_usage():
    gateway = FakeGateway()
    response = _post_stream(STREAM, gateway)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert _events(response) == [
        ("delta", '{"text":"Hel"}'),
        ("delta", '{"text":"lo\\nthere"}'),  # the newline stays inside the JSON
        (
            "done",
            '{"model":"big","fallback":false,"prompt_tokens":7,"completion_tokens":2}',
        ),
    ]
    assert gateway.chats == [("planner", STREAM["messages"], None)]


def test_chat_stream_errors_before_and_during_the_stream():
    assert _post_stream({**STREAM, "role": "nope"}, FakeGateway()).status_code == 404
    assert _post_stream({**STREAM, "json_schema": {}}, FakeGateway()).status_code == 422
    retry_at = datetime.now(UTC) + timedelta(seconds=90)
    limited = FakeGateway(chat_error=DailyLimitError("p", retry_at))
    assert _error(_post_stream(STREAM, limited)) == (429, "daily_limit")
    broken = _post_stream(STREAM, FakeGateway(stream_error=GatewayError("cut")))
    events = _events(broken)
    assert [e for e, _ in events] == ["delta", "delta", "error"]
    assert '"code":"model_unavailable"' in events[-1][1]


def _post_audio(content, content_type="audio/webm", gateway=None):
    with TestClient(create_app(lambda: gateway or FakeGateway())) as client:
        return client.post(
            "/transcribe", content=content, headers={"Content-Type": content_type}
        )


def test_transcribe_takes_the_raw_audio_body():
    response = _post_audio(b"abcd")
    assert response.status_code == 200
    assert response.json() == {"text": "4 bytes", "duration_s": 1.5}


def test_transcribe_rejects_bad_audio_requests():
    assert _error(_post_audio(b"abcd", "application/json")) == (
        415,
        "unsupported_media_type",
    )
    assert _error(_post_audio(b"x" * 9))[0] == 413
    assert _error(_post_audio(b""))[0] == 422
    broken = FakeGateway(fail=InvalidAudioError("audio could not be decoded"))
    assert _error(_post_audio(b"abcd", gateway=broken)) == (422, "invalid_audio")


def test_speak_returns_wav():
    with TestClient(create_app(FakeGateway)) as client:
        ok = client.post("/speak", json={"text": "Hi"})
        assert ok.headers["content-type"] == "audio/wav"
        assert ok.content == b"RIFFHi"
        assert _error(client.post("/speak", json={"text": "toolong"}))[0] == 413
        assert _error(client.post("/speak", json={"text": ""}))[0] == 422
