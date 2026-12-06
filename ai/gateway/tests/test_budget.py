import pytest

from gateway import budget as budget_module
from gateway.budget import TokenBudget
from gateway.errors import RequestTooLargeError

pytestmark = pytest.mark.anyio

HEADERS = {"x-ratelimit-limit-tokens": "600", "x-ratelimit-remaining-tokens": "100"}


@pytest.fixture
def clock(monkeypatch):
    """A fake clock: sleeping advances it instead of waiting."""
    now = [0.0]
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(budget_module, "monotonic", lambda: now[0])
    monkeypatch.setattr(budget_module, "sleep", fake_sleep)
    return sleeps


async def test_unknown_limit_passes_through(clock):
    await TokenBudget().acquire(10_000)
    assert clock == []


async def test_waits_for_refill(clock):
    budget = TokenBudget()
    budget.update(HEADERS)  # 600/min refills 10 tokens per second
    await budget.acquire(100)
    assert clock == []
    await budget.acquire(50)
    assert clock == [pytest.approx(5)]


async def test_request_over_limit_fails(clock):
    budget = TokenBudget()
    budget.update(HEADERS)
    with pytest.raises(RequestTooLargeError):
        await budget.acquire(601)


def test_update_ignores_missing_headers():
    budget = TokenBudget()
    budget.update({})
    assert budget._limit is None
