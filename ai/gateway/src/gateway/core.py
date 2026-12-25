"""The Model Gateway's single interface. Callers name a role, never a model."""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import numpy as np
from pydantic import BaseModel, ValidationError

from .adapters.embed import Embedder
from .adapters.llm import Completion, GroqAdapter, Message, TextStream
from .adapters.stt import Transcriber, Transcript
from .adapters.tts import Speaker
from .errors import GatewayError
from .registry import Registry
from .tracing import Span, fail, llm_usage, start, traced


class Gateway:
    def __init__(
        self,
        registry: Registry,
        llm: GroqAdapter | None = None,
        embedder: Embedder | None = None,
        transcriber: Transcriber | None = None,
        speaker: Speaker | None = None,
    ) -> None:
        self.registry = registry
        self._llm = llm or GroqAdapter(registry.groq)
        self._embedder = embedder or Embedder(registry.embedder)
        self._transcriber = transcriber or Transcriber(registry.stt)
        self._speaker = speaker or Speaker(registry.tts)

    async def start(self) -> None:
        await asyncio.gather(
            self._embedder.load(), self._transcriber.load(), self._speaker.load()
        )

    async def aclose(self) -> None:
        await self._llm.aclose()

    async def chat(
        self,
        role: str,
        messages: list[Message],
        json_schema: dict[str, Any] | None = None,
    ) -> Completion:
        """`json_schema` ({"name", "schema"}) asks for JSON of that shape."""
        llm_role = self.registry.role(role)
        params = {}
        if json_schema is not None:
            params["response_format"] = {
                "type": "json_schema",
                "json_schema": json_schema,
            }
        with traced("chat", "LLM", **{"gateway.role": role}) as span:
            c = await self._llm.chat(role, llm_role, messages, **params)
            llm_usage(span, c.model, c.fallback, c.prompt_tokens, c.completion_tokens)
            return c

    async def stream(self, role: str, messages: list[Message]) -> TextStream:
        span = start("stream", "LLM", **{"gateway.role": role})
        try:
            s = await self._llm.stream(role, self.registry.role(role), messages)
        except BaseException as e:
            fail(span, e)
            span.end()
            raise
        return TextStream(s.model, s.fallback, _traced_chunks(span, s), s.usage)

    async def chat_json[T: BaseModel](
        self, role: str, messages: list[Message], schema: type[T]
    ) -> tuple[T, Completion]:
        """Ask for JSON matching `schema`. If the reply doesn't match, ask once more."""
        json_schema = {"name": schema.__name__, "schema": schema.model_json_schema()}
        for attempt in range(2):
            completion = await self.chat(role, messages, json_schema)
            try:
                return schema.model_validate_json(completion.text), completion
            except ValidationError as e:
                if attempt:
                    raise GatewayError(
                        f"{role}: reply did not match {schema.__name__}"
                    ) from e
                errors = e.errors(include_url=False, include_input=False)
                fix = (
                    f"That JSON did not match the schema: {errors}. "
                    "Reply with only the corrected JSON."
                )
                messages = [
                    *messages,
                    {"role": "assistant", "content": completion.text},
                    {"role": "user", "content": fix},
                ]
        raise AssertionError("unreachable")

    async def embed(self, texts: list[str]) -> np.ndarray:
        model = self.registry.embedder.model
        attrs = {"embedding.model_name": model, "gateway.texts": len(texts)}
        with traced("embed", "EMBEDDING", **attrs):
            return await self._embedder.embed(texts)

    async def transcribe(self, audio: bytes) -> Transcript:
        attrs = {"gateway.model": self.registry.stt.model, "gateway.bytes": len(audio)}
        with traced("transcribe", "CHAIN", **attrs) as span:
            t = await self._transcriber.transcribe(audio)
            span.set_attribute("gateway.audio_s", t.duration_s)
            return t

    async def speak(self, text: str) -> bytes:
        attrs = {"gateway.model": self.registry.tts.voice, "gateway.chars": len(text)}
        with traced("speak", "CHAIN", **attrs) as span:
            audio = await self._speaker.speak(text)
            span.set_attribute("gateway.bytes", len(audio))
            return audio

    def health(self) -> dict[str, Any]:
        roles = {}
        for name, role in self.registry.llm.items():
            model, fallback = self._llm.active_model(role)
            roles[name] = {"model": model, "fallback": fallback}
        loaded = {
            "embedder_loaded": self._embedder.loaded,
            "stt_loaded": self._transcriber.loaded,
            "tts_loaded": self._speaker.loaded,
        }
        ready = all(loaded.values()) and all(r["model"] for r in roles.values())
        return {
            "status": "ok" if ready else "degraded",
            **loaded,
            "roles": roles,
        }


async def _traced_chunks(span: Span, stream: TextStream) -> AsyncIterator[str]:
    """The stream's chunks; its span ends with the stream, holding the final usage."""
    try:
        async for text in stream.chunks:
            yield text
        usage = stream.usage
        llm_usage(
            span,
            stream.model,
            stream.fallback,
            usage.prompt_tokens,
            usage.completion_tokens,
        )
    except BaseException as e:
        fail(span, e)
        raise
    finally:
        span.end()
