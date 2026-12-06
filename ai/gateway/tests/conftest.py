import pytest

from gateway.registry import GroqSettings, LLMRole


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def settings():
    return GroqSettings(
        timeout_s=5, max_retries=0, tokenizer="unused", daily_limit_cooldown_s=600
    )


@pytest.fixture
def role(monkeypatch):
    monkeypatch.setenv("TEST_GROQ_KEY", "gsk_test")
    return LLMRole(
        provider="groq",
        model="big",
        fallback_model="small",
        api_key_env="TEST_GROQ_KEY",
        max_completion_tokens=100,
        reasoning_effort="low",
    )
