"""HTTP server for the Model Gateway (D34).

Run from ai/:  uv run --env-file ../.env uvicorn gateway.server:app
"""

import json
import logging
import math
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from common.asgi import RequestContextMiddleware
from common.logs import error_body, setup_logging

from .core import Gateway
from .errors import DailyLimitError, GatewayError
from .registry import load_registry
from .tracing import setup_tracing

log = logging.getLogger(__name__)


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EmbedRequest(_Request):
    texts: list[str] = Field(min_length=1)


class EmbedResponse(BaseModel):
    vectors: list[list[float]]


class ChatMessage(_Request):
    role: Literal["system", "user", "assistant"]
    content: str


class JsonSchema(_Request):
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    schema_: dict[str, Any] = Field(alias="schema")


class ChatRequest(_Request):
    role: str
    messages: list[ChatMessage] = Field(min_length=1)
    json_schema: JsonSchema | None = None  # ask for JSON of this shape


class ChatStreamRequest(_Request):
    role: str
    messages: list[ChatMessage] = Field(min_length=1)


class ChatResponse(BaseModel):
    text: str
    model: str
    fallback: bool  # True when the role ran on its smaller fallback model (D20)
    prompt_tokens: int
    completion_tokens: int


class SpeakRequest(_Request):
    text: str = Field(min_length=1)


class TranscribeResponse(BaseModel):
    text: str
    duration_s: float


def create_app(make_gateway: Callable[[], Gateway]) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        gateway = make_gateway()
        await gateway.start()  # loads the embedder once, before serving
        app.state.gateway = gateway
        try:
            yield
        finally:
            await gateway.aclose()

    app = FastAPI(title="IntervIQ Model Gateway", lifespan=lifespan)
    app.add_middleware(RequestContextMiddleware)
    _add_error_handlers(app)

    @app.get("/health")
    async def health(request: Request) -> JSONResponse:
        report = request.app.state.gateway.health()
        return JSONResponse(
            report, status_code=200 if report["status"] == "ok" else 503
        )

    @app.post("/embed")
    async def embed(body: EmbedRequest, request: Request) -> EmbedResponse:
        gateway = request.app.state.gateway
        limits = gateway.registry.embedder
        if len(body.texts) > limits.max_texts:
            raise HTTPException(413, f"at most {limits.max_texts} texts per request")
        if any(len(t) > limits.max_text_chars for t in body.texts):
            raise HTTPException(
                413, f"texts are limited to {limits.max_text_chars} chars"
            )
        vectors = await gateway.embed(body.texts)
        return EmbedResponse(vectors=vectors.tolist())

    @app.post("/chat")
    async def chat(body: ChatRequest, request: Request) -> ChatResponse:
        gateway = request.app.state.gateway
        if body.role not in gateway.registry.llm:
            raise HTTPException(404, f"unknown LLM role {body.role!r}")
        messages = [m.model_dump() for m in body.messages]
        schema = (
            body.json_schema.model_dump(by_alias=True) if body.json_schema else None
        )
        c = await gateway.chat(body.role, messages, schema)
        return ChatResponse(
            text=c.text,
            model=c.model,
            fallback=c.fallback,
            prompt_tokens=c.prompt_tokens,
            completion_tokens=c.completion_tokens,
        )

    @app.post(
        "/chat/stream",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/event-stream": {}}}},
    )
    async def chat_stream(body: ChatStreamRequest, request: Request):
        """SSE (D92): `delta` events, then `done` with token counts, or `error`."""
        gateway = request.app.state.gateway
        if body.role not in gateway.registry.llm:
            raise HTTPException(404, f"unknown LLM role {body.role!r}")
        # Started here, so errors before the first token are normal JSON responses.
        stream = await gateway.stream(
            body.role, [m.model_dump() for m in body.messages]
        )

        async def events():
            try:
                async for text in stream.chunks:
                    yield _sse("delta", {"text": text})
            except GatewayError as e:
                log.warning(
                    "stream failed", extra={"role": body.role, "detail": str(e)}
                )
                yield _sse("error", error_body(e.code, str(e)))
                return
            yield _sse(
                "done",
                {
                    "model": stream.model,
                    "fallback": stream.fallback,
                    "prompt_tokens": stream.usage.prompt_tokens,
                    "completion_tokens": stream.usage.completion_tokens,
                },
            )

        return StreamingResponse(events(), media_type="text/event-stream")

    @app.post(
        "/transcribe",
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "audio/*": {"schema": {"type": "string", "format": "binary"}}
                },
            }
        },
    )
    async def transcribe(request: Request) -> TranscribeResponse:
        """The body is the audio itself, in any format ffmpeg reads (D120)."""
        gateway = request.app.state.gateway
        if not request.headers.get("content-type", "").startswith("audio/"):
            raise HTTPException(415, "Content-Type must be audio/*")
        audio = await _read_body(request, gateway.registry.stt.max_audio_bytes)
        if not audio:
            raise HTTPException(422, "audio is empty")
        t = await gateway.transcribe(audio)
        return TranscribeResponse(text=t.text, duration_s=t.duration_s)

    @app.post(
        "/speak",
        response_class=Response,
        responses={200: {"content": {"audio/wav": {}}}},
    )
    async def speak(body: SpeakRequest, request: Request) -> Response:
        gateway = request.app.state.gateway
        limit = gateway.registry.tts.max_chars
        if len(body.text) > limit:
            raise HTTPException(413, f"text is limited to {limit} chars")
        return Response(await gateway.speak(body.text), media_type="audio/wav")

    return app


async def _read_body(request: Request, limit: int) -> bytes:
    """Read the body, stopping with 413 once it passes `limit` bytes."""
    too_large = HTTPException(413, f"audio is limited to {limit} bytes")
    if int(request.headers.get("content-length") or 0) > limit:
        raise too_large
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise too_large
    return bytes(body)


def _sse(event: str, data: dict[str, Any]) -> str:
    # JSON keeps newlines in the text from breaking the event.
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def _add_error_handlers(app: FastAPI) -> None:
    """Every error leaves the gateway in one JSON shape (D61)."""

    @app.exception_handler(GatewayError)
    async def gateway_error(request: Request, e: GatewayError) -> JSONResponse:
        log.warning(
            "gateway error", extra={"error": type(e).__name__, "detail": str(e)}
        )
        headers = None
        if isinstance(e, DailyLimitError):
            wait = math.ceil((e.retry_at - datetime.now(UTC)).total_seconds())
            headers = {"Retry-After": str(max(wait, 0))}
        return JSONResponse(error_body(e.code, str(e)), e.status, headers=headers)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, e: StarletteHTTPException) -> JSONResponse:
        code = HTTPStatus(e.status_code).phrase.lower().replace(" ", "_")
        body = error_body(code, str(e.detail))
        return JSONResponse(body, e.status_code, headers=e.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(
        request: Request, e: RequestValidationError
    ) -> JSONResponse:
        # loc and msg only: the input itself may be repo code.
        errors = [{"loc": err["loc"], "msg": err["msg"]} for err in e.errors()]
        body = error_body("invalid_request", "request is invalid", errors=errors)
        return JSONResponse(body, 422)


def _make_gateway() -> Gateway:
    setup_logging("gateway")  # at startup, not on import
    setup_tracing("gateway")
    return Gateway(load_registry())


app = create_app(_make_gateway)
