"""The Model Gateway's single interface. Callers name a role, never a model."""

from typing import Any

import numpy as np
from pydantic import BaseModel, ValidationError

from .adapters.embed import Embedder
from .adapters.llm import Completion, GroqAdapter, Message, TextStream
from .errors import GatewayError
from .registry import Registry


class Gateway:
    def __init__(
        self,
        registry: Registry,
        llm: GroqAdapter | None = None,
        embedder: Embedder | None = None,
    ) -> None:
        self.registry = registry
        self._llm = llm or GroqAdapter(registry.groq)
        self._embedder = embedder or Embedder(registry.embedder)

    async def start(self) -> None:
        await self._embedder.load()

    async def aclose(self) -> None:
        await self._llm.aclose()

    async def chat(self, role: str, messages: list[Message]) -> Completion:
        return await self._llm.chat(role, self.registry.role(role), messages)

    async def stream(self, role: str, messages: list[Message]) -> TextStream:
        return await self._llm.stream(role, self.registry.role(role), messages)

    async def chat_json[T: BaseModel](
        self, role: str, messages: list[Message], schema: type[T]
    ) -> tuple[T, Completion]:
        """Ask for JSON matching `schema`. If the reply doesn't match, ask once more."""
        llm_role = self.registry.role(role)
        response_format: dict[str, Any] = {
            "type": "json_schema",
            "json_schema": {
                "name": schema.__name__,
                "schema": schema.model_json_schema(),
            },
        }
        for attempt in range(2):
            completion = await self._llm.chat(
                role, llm_role, messages, response_format=response_format
            )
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
        return await self._embedder.embed(texts)

    def health(self) -> dict[str, Any]:
        roles = {}
        for name, role in self.registry.llm.items():
            model, fallback = self._llm.active_model(role)
            roles[name] = {"model": model, "fallback": fallback}
        ready = self._embedder.loaded and all(r["model"] for r in roles.values())
        return {
            "status": "ok" if ready else "degraded",
            "embedder_loaded": self._embedder.loaded,
            "roles": roles,
        }
