"""Client-side tokens-per-minute budget for one API key and model (D35)."""

import asyncio
from asyncio import sleep
from collections.abc import Mapping
from time import monotonic

from .errors import RequestTooLargeError


class TokenBudget:
    """A token bucket that refills at limit/60 tokens per second.

    Groq's x-ratelimit headers reset it after every call, so the local estimate
    never drifts far. Until the first response the limit is unknown, and calls
    pass straight through.
    """

    def __init__(self) -> None:
        self._limit: int | None = None
        self._tokens = 0.0
        self._updated = monotonic()
        # Waiting callers queue on the lock, so they are served in order.
        self._lock = asyncio.Lock()

    async def acquire(self, tokens: int) -> None:
        async with self._lock:
            if self._limit is None:
                return
            if tokens > self._limit:
                raise RequestTooLargeError(
                    f"request needs {tokens} tokens, limit is {self._limit}/min"
                )
            while (missing := tokens - self._refill()) > 0:
                await sleep(missing * 60 / self._limit)
            self._tokens -= tokens

    def update(self, headers: Mapping[str, str]) -> None:
        limit = headers.get("x-ratelimit-limit-tokens")
        remaining = headers.get("x-ratelimit-remaining-tokens")
        if limit is None or remaining is None:
            return
        self._limit = int(limit)
        self._tokens = float(remaining)
        self._updated = monotonic()

    def _refill(self) -> float:
        now = monotonic()
        self._tokens = min(
            self._limit, self._tokens + (now - self._updated) * self._limit / 60
        )
        self._updated = now
        return self._tokens
