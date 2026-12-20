import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from agents.jobs import streams
from agents.jobs.finisher import FinishEntry, Finisher, daily_limit_retry_at
from agents.jobs.messages import (
    ReportDelayed,
    ReportFailed,
    ReportReady,
    interview_event,
)

pytestmark = pytest.mark.anyio


def limit_error(headers):
    request = httpx.Request("POST", "http://gateway/chat")
    response = httpx.Response(429, headers=headers, request=request)
    return httpx.HTTPStatusError("429", request=request, response=response)


class FakeGraph:
    """Paused before evaluate; each ainvoke takes the next outcome (None: success)."""

    def __init__(self, *outcomes, at=("evaluate",)):
        self.outcomes = list(outcomes)
        self.at = at
        self.runs = 0

    async def aget_state(self, cfg):
        return SimpleNamespace(values={"plan": "p"}, next=self.at)

    async def ainvoke(self, inp, cfg):
        assert inp is None  # always resumed from the checkpoint
        self.runs += 1
        if error := self.outcomes.pop(0):
            raise error
        self.at = ()


async def events(redis, config):
    return [
        interview_event.validate_json(f["data"])
        for _, f in await redis.xrange(config.interview_results_stream)
    ]


async def pending(redis, config):
    return (await redis.xpending(config.finish_stream, config.group))["pending"]


async def next_entry(finisher):
    config = finisher.config
    return await streams.next_message(
        finisher.redis, config, config.finish_stream, finisher.consumer
    )


@pytest.fixture
async def make_finisher(redis, jobs_config):
    async def make(graph, config=jobs_config):
        await streams.ensure_group(redis, config.finish_stream, config.group)
        return Finisher(redis, config, graph, "f1")

    return make


def test_daily_limit_is_read_from_the_429():
    before = datetime.now(UTC)
    retry_at = daily_limit_retry_at(limit_error({"Retry-After": "120"}))
    assert 119 <= (retry_at - before).total_seconds() <= 121
    assert daily_limit_retry_at(limit_error({})) is None
    assert daily_limit_retry_at(ValueError("x")) is None


async def test_report_is_written_then_announced(redis, jobs_config, make_finisher):
    graph = FakeGraph(None)
    finisher = await make_finisher(graph)
    interview_id = uuid4()
    await finisher.enqueue(interview_id)

    await finisher.handle(*await next_entry(finisher))

    assert graph.runs == 1
    [event] = await events(redis, jobs_config)
    assert isinstance(event, ReportReady) and event.interview_id == interview_id
    assert await pending(redis, jobs_config) == 0


async def test_daily_limit_queues_the_interview_again(
    redis, jobs_config, make_finisher
):
    graph = FakeGraph(limit_error({"Retry-After": "3600"}))
    finisher = await make_finisher(graph)
    interview_id = uuid4()
    await finisher.enqueue(interview_id)

    await finisher.handle(*await next_entry(finisher))

    [event] = await events(redis, jobs_config)
    assert isinstance(event, ReportDelayed)
    entries = await redis.xrange(jobs_config.finish_stream)
    retry = FinishEntry.model_validate_json(entries[-1][1]["data"])
    assert (retry.interview_id, retry.retry_at) == (interview_id, event.retry_at)
    assert await pending(redis, jobs_config) == 0  # the old entry is done with


async def test_a_queued_retry_waits_for_its_time(redis, jobs_config, make_finisher):
    graph = FakeGraph(None)
    finisher = await make_finisher(graph)
    await finisher.enqueue(uuid4(), datetime.now(UTC) + timedelta(hours=1))

    task = asyncio.create_task(finisher.handle(*await next_entry(finisher)))
    await asyncio.sleep(0.05)
    assert graph.runs == 0 and not task.done()
    task.cancel()


async def test_failing_report_is_retried_then_dead(redis, jobs_config, make_finisher):
    config = jobs_config.model_copy(update={"reclaim_idle_ms": 1})
    graph = FakeGraph(*[RuntimeError("boom")] * config.max_deliveries)
    finisher = await make_finisher(graph, config)
    await finisher.enqueue(uuid4())

    for _ in range(config.max_deliveries):
        await asyncio.sleep(0.01)  # longer than reclaim_idle_ms
        await finisher.handle(*await next_entry(finisher))

    found = await events(redis, config)
    assert all(isinstance(e, ReportFailed) for e in found)
    assert [(e.attempt, e.dead, e.error) for e in found] == [
        (1, False, "RuntimeError"),
        (2, False, "RuntimeError"),
        (3, True, "RuntimeError"),
    ]
    assert await pending(redis, config) == 0


async def test_an_interview_still_in_progress_is_skipped(
    redis, jobs_config, make_finisher
):
    graph = FakeGraph(at=("wait",))
    finisher = await make_finisher(graph)
    await finisher.enqueue(uuid4())

    await finisher.handle(*await next_entry(finisher))

    assert graph.runs == 0 and await events(redis, jobs_config) == []
    assert await pending(redis, jobs_config) == 0
