import json

import httpx
import pytest

from gateway.adapters.llm import GroqAdapter
from gateway.errors import DailyLimitError, GatewayError

pytestmark = pytest.mark.anyio


def completion_response(model: str, content: str) -> httpx.Response:
    choice = {
        "index": 0,
        "message": {"role": "assistant", "content": content},
        "finish_reason": "stop",
    }
    body = {
        "id": "c1",
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [choice],
        "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
    }
    headers = {
        "x-ratelimit-limit-tokens": "8000",
        "x-ratelimit-remaining-tokens": "7000",
    }
    return httpx.Response(200, json=body, headers=headers)


def rate_limit_response(per: str, retry_after: str = "600") -> httpx.Response:
    message = f"Rate limit reached for model on tokens per {per}: Limit 8000"
    body = {
        "error": {"message": message, "type": "tokens", "code": "rate_limit_exceeded"}
    }
    return httpx.Response(429, json=body, headers={"retry-after": retry_after})


def stream_response(model: str, parts: list[str]) -> httpx.Response:
    chunks = (
        {
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": model,
            "choices": [{"index": 0, "delta": {"content": p}, "finish_reason": None}],
        }
        for p in parts
    )
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


def make_adapter(settings, *responses):
    """An adapter whose Groq calls are answered, in order, by `responses`."""
    queue = list(responses)
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return queue.pop(0)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GroqAdapter(settings, count_tokens=len, http_client=client), requests


async def test_chat_sends_role_params(settings, role):
    adapter, requests = make_adapter(settings, completion_response("big", "hi"))
    result = await adapter.chat("interviewer", role, [{"role": "user", "content": "q"}])
    assert (result.text, result.model, result.fallback) == ("hi", "big", False)
    assert (result.prompt_tokens, result.completion_tokens) == (12, 3)
    assert requests[0]["model"] == "big"
    assert requests[0]["max_completion_tokens"] == 100
    assert requests[0]["reasoning_effort"] == "low"


async def test_daily_limit_switches_to_fallback_and_stays(settings, role):
    adapter, requests = make_adapter(
        settings,
        rate_limit_response("day"),
        completion_response("small", "a"),
        completion_response("small", "b"),
    )
    first = await adapter.chat("interviewer", role, [{"role": "user", "content": "q"}])
    second = await adapter.chat("interviewer", role, [{"role": "user", "content": "q"}])
    assert (first.model, first.fallback) == ("small", True)
    assert second.model == "small"
    assert [r["model"] for r in requests] == ["big", "small", "small"]
    assert adapter.active_model(role) == ("small", True)


async def test_daily_limit_on_every_model_raises(settings, role):
    adapter, _ = make_adapter(
        settings, rate_limit_response("day"), rate_limit_response("day")
    )
    with pytest.raises(DailyLimitError) as error:
        await adapter.chat("interviewer", role, [{"role": "user", "content": "q"}])
    assert error.value.role == "interviewer"
    assert adapter.active_model(role) == (None, False)


async def test_minute_limit_does_not_fall_back(settings, role):
    adapter, _ = make_adapter(settings, rate_limit_response("minute", retry_after="1"))
    with pytest.raises(GatewayError):
        await adapter.chat("interviewer", role, [{"role": "user", "content": "q"}])
    assert adapter.active_model(role) == ("big", False)


async def test_minute_limit_is_retried(settings, role):
    retrying = settings.model_copy(update={"max_retries": 1})
    adapter, requests = make_adapter(
        retrying,
        rate_limit_response("minute", retry_after="0.01"),
        completion_response("big", "ok"),
    )
    result = await adapter.chat("interviewer", role, [{"role": "user", "content": "q"}])
    assert result.text == "ok"
    assert len(requests) == 2


async def test_stream_yields_text(settings, role):
    adapter, requests = make_adapter(settings, stream_response("big", ["Hel", "lo"]))
    stream = await adapter.stream(
        "interviewer", role, [{"role": "user", "content": "q"}]
    )
    assert [c async for c in stream.chunks] == ["Hel", "lo"]
    assert (stream.model, stream.fallback) == ("big", False)
    assert requests[0]["stream"] is True
