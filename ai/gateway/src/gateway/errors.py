"""Errors raised by the gateway. Messages never contain API keys or prompt content.

`status` and `code` say how the HTTP error handler reports each one (D61).
"""

from datetime import datetime


class GatewayError(Exception):
    """A model call failed."""

    status = 503
    code = "model_unavailable"


class RequestTooLargeError(GatewayError):
    """The request needs more tokens than the model's per-minute limit allows."""

    status = 413
    code = "request_too_large"


class DailyLimitError(GatewayError):
    """Every model of a role hit its daily limit. Retry at `retry_at` (UTC)."""

    status = 429
    code = "daily_limit"

    def __init__(self, role: str, retry_at: datetime) -> None:
        super().__init__(
            f"daily limit reached for role {role!r}, retry after {retry_at.isoformat()}"
        )
        self.role = role
        self.retry_at = retry_at


class InvalidAudioError(GatewayError):
    """The audio could not be decoded."""

    status = 422
    code = "invalid_audio"


class AudioTooLongError(GatewayError):
    """The audio is longer than the stt role's max_audio_s."""

    status = 413
    code = "audio_too_long"
