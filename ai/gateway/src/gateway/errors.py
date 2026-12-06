"""Errors raised by the gateway. Messages never contain API keys or prompt content."""

from datetime import datetime


class GatewayError(Exception):
    """A model call failed."""


class RequestTooLargeError(GatewayError):
    """The request needs more tokens than the model's per-minute limit allows."""


class DailyLimitError(GatewayError):
    """Every model of a role hit its daily limit. Retry at `retry_at` (UTC)."""

    def __init__(self, role: str, retry_at: datetime) -> None:
        super().__init__(
            f"daily limit reached for role {role!r}, retry after {retry_at.isoformat()}"
        )
        self.role = role
        self.retry_at = retry_at
