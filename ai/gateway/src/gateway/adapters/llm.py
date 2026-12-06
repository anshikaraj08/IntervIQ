"""Groq adapter (D32): chat and streaming, with a token budget and daily-limit fallback.

Per-minute 429s are retried by the SDK itself (it waits for retry-after). A daily-limit
429 blocks that key and model until the limit resets, and the role switches to its
fallback model (D20, D36).
"""

import logging
import os
import time
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import groq
import httpx
import tiktoken

from ..budget import TokenBudget
from ..errors import DailyLimitError, GatewayError
from ..registry import GroqSettings, LLMRole

log = logging.getLogger(__name__)

Message = dict[str, str]

# Role and separator tokens the chat format adds around each message.
_TOKENS_PER_MESSAGE = 4


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    model: str
    fallback: bool  # True when the role ran on its fallback model
    prompt_tokens: int = 0
    completion_tokens: int = 0  # includes gpt-oss's hidden reasoning


@dataclass(frozen=True, slots=True)
class TextStream:
    model: str
    fallback: bool
    chunks: AsyncIterator[str]


class GroqAdapter:
    def __init__(
        self,
        settings: GroqSettings,
        count_tokens: Callable[[str], int] | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._count_tokens = count_tokens or _tiktoken_counter(settings.tokenizer)
        self._http_client = http_client
        self._clients: dict[str, groq.AsyncGroq] = {}  # one pooled client per key
        self._budgets: defaultdict[tuple[str, str], TokenBudget] = defaultdict(
            TokenBudget
        )
        # (key env, model) -> epoch seconds when its daily limit resets
        self._blocked_until: dict[tuple[str, str], float] = {}

    async def chat(
        self, name: str, role: LLMRole, messages: list[Message], **params: Any
    ) -> Completion:
        raw, model, fallback = await self._create(name, role, messages, params)
        completion = await raw.parse()
        usage = completion.usage
        return Completion(
            completion.choices[0].message.content or "",
            model,
            fallback,
            usage.prompt_tokens if usage else 0,
            usage.completion_tokens if usage else 0,
        )

    async def stream(
        self, name: str, role: LLMRole, messages: list[Message]
    ) -> TextStream:
        raw, model, fallback = await self._create(
            name, role, messages, {"stream": True}
        )
        return TextStream(model, fallback, _deltas(await raw.parse()))

    def active_model(self, role: LLMRole) -> tuple[str | None, bool]:
        """The model the role would use now, and whether it is the fallback."""
        return next(self._available(role), (None, False))

    async def aclose(self) -> None:
        for client in self._clients.values():
            await client.close()

    async def _create(
        self, name: str, role: LLMRole, messages: list[Message], params: dict[str, Any]
    ) -> tuple[Any, str, bool]:
        """Call the first model of the role that isn't blocked by its daily limit."""
        tokens = self._prompt_tokens(messages) + role.max_completion_tokens
        if role.reasoning_effort:
            params["reasoning_effort"] = role.reasoning_effort
        client = self._client(role.api_key_env)
        for model, fallback in self._available(role):
            key = (role.api_key_env, model)
            budget = self._budgets[key]
            await budget.acquire(tokens)
            try:
                raw = await client.chat.completions.with_raw_response.create(
                    model=model,
                    messages=messages,
                    max_completion_tokens=role.max_completion_tokens,
                    **params,
                )
            except groq.RateLimitError as e:
                budget.update(e.response.headers)
                if "per day" not in str(e):
                    raise GatewayError(
                        f"{name}: rate limited on {model} after retries"
                    ) from e
                wait = _retry_after(e.response) or self._settings.daily_limit_cooldown_s
                self._blocked_until[key] = time.time() + wait
                log.warning(
                    "role %s: daily limit on %s, blocked for %.0fs", name, model, wait
                )
                continue
            except groq.APIError as e:
                raise GatewayError(
                    f"{name}: Groq call to {model} failed ({type(e).__name__})"
                ) from e
            budget.update(raw.headers)
            return raw, model, fallback
        retry_at = min(
            self._blocked_until[(role.api_key_env, m)] for m, _ in _models(role)
        )
        raise DailyLimitError(name, datetime.fromtimestamp(retry_at, UTC))

    def _available(self, role: LLMRole) -> Iterator[tuple[str, bool]]:
        now = time.time()
        return (
            (model, fallback)
            for model, fallback in _models(role)
            if self._blocked_until.get((role.api_key_env, model), 0) <= now
        )

    def _client(self, key_env: str) -> groq.AsyncGroq:
        if key_env not in self._clients:
            self._clients[key_env] = groq.AsyncGroq(
                api_key=os.environ[key_env],
                timeout=self._settings.timeout_s,
                max_retries=self._settings.max_retries,
                http_client=self._http_client,
            )
        return self._clients[key_env]

    def _prompt_tokens(self, messages: list[Message]) -> int:
        return sum(
            self._count_tokens(m["content"]) + _TOKENS_PER_MESSAGE for m in messages
        )


def _models(role: LLMRole) -> list[tuple[str, bool]]:
    models = [(role.model, False)]
    if role.fallback_model:
        models.append((role.fallback_model, True))
    return models


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers["retry-after"])
    except (KeyError, ValueError):
        return None


def _tiktoken_counter(encoding_name: str) -> Callable[[str], int]:
    encoding = tiktoken.get_encoding(encoding_name)
    # disallowed_special=() counts special-token text in repo code as plain text.
    return lambda text: len(encoding.encode(text, disallowed_special=()))


async def _deltas(stream: groq.AsyncStream) -> AsyncIterator[str]:
    # The context manager closes the HTTP response even if the caller stops early.
    async with stream:
        try:
            async for chunk in stream:
                if chunk.choices and (text := chunk.choices[0].delta.content):
                    yield text
        except groq.APIError as e:
            raise GatewayError(f"Groq stream failed ({type(e).__name__})") from e
