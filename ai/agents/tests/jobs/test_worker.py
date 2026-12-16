import asyncio
import json
from uuid import uuid4

import pytest

from agents.jobs.messages import JobFailed, JobSucceeded, job_event
from agents.jobs.worker import Worker
from agents.rag.config import load_rag_config
from agents.rag.storage import db

pytestmark = pytest.mark.anyio

SHA = "b" * 40


@pytest.fixture
def workspace(tmp_path):
    return tmp_path.resolve()


@pytest.fixture
def make_worker(redis, jobs_config, conn, embedder, llm, workspace):
    def make(config=jobs_config, connection=conn, consumer="w1"):
        return Worker(
            redis,
            config,
            load_rag_config(),
            embedder,
            llm,
            connection,
            workspace,
            consumer,
        )

    return make


def clone(workspace, repo_id):
    repo = workspace / str(repo_id) / SHA
    repo.mkdir(parents=True)
    (repo / "main.py").write_text("def main():\n    return 1\n")


async def send(redis, config, repo_id, data=None):
    job = {
        "job_id": str(uuid4()),
        "repo_id": str(repo_id),
        "repo_url": "https://github.com/x/y",
        "commit_sha": SHA,
    }
    await redis.xadd(config.stream, {"data": data or json.dumps(job)})


async def results(redis, config):
    return [
        job_event.validate_json(f["data"])
        for _, f in await redis.xrange(config.results_stream)
    ]


async def pending(redis, config):
    return (await redis.xpending(config.stream, config.group))["pending"]


async def test_job_is_ingested_then_acknowledged(
    redis, jobs_config, make_worker, workspace, repo_id
):
    clone(workspace, repo_id)
    worker = make_worker()
    await worker.ensure_group()
    await worker.ensure_group()  # an existing group is fine
    await send(redis, jobs_config, repo_id)

    await worker.handle(*await worker.next_message())

    [event] = await results(redis, jobs_config)
    assert isinstance(event, JobSucceeded)
    assert event.chunk_count == 1 and event.profile.summary == "A web app."
    assert await pending(redis, jobs_config) == 0


async def test_invalid_job_goes_straight_to_dead_letter(
    redis, jobs_config, make_worker, repo_id
):
    worker = make_worker()
    await worker.ensure_group()
    await send(redis, jobs_config, repo_id, data='{"job_id": "not a uuid"}')

    await worker.handle(*await worker.next_message())

    [(_, dead)] = await redis.xrange(jobs_config.dead_letter_stream)
    assert dead["error"] == "invalid job"
    assert await results(redis, jobs_config) == []
    assert await pending(redis, jobs_config) == 0


async def test_failing_job_is_retried_then_dead(
    redis, jobs_config, make_worker, repo_id
):
    config = jobs_config.model_copy(update={"reclaim_idle_ms": 1})
    worker = make_worker(config)
    await worker.ensure_group()
    await send(redis, config, repo_id)  # no clone in the workspace

    for _ in range(config.max_deliveries):
        await asyncio.sleep(0.01)  # longer than reclaim_idle_ms
        await worker.handle(*await worker.next_message())

    events = await results(redis, config)
    assert all(isinstance(e, JobFailed) for e in events)
    assert [(e.attempt, e.dead) for e in events] == [(1, False), (2, False), (3, True)]
    assert "no clone" in events[0].error
    assert await redis.xlen(config.dead_letter_stream) == 1
    assert await pending(redis, config) == 0


async def test_same_commit_is_ingested_once_at_a_time(
    redis, jobs_config, make_worker, workspace, repo_id, database_url, embedder, llm
):
    clone(workspace, repo_id)
    other = await db.connect(database_url)
    try:
        first, second = make_worker(), make_worker(connection=other, consumer="w2")
        await first.ensure_group()
        await send(redis, jobs_config, repo_id)
        await send(redis, jobs_config, repo_id)
        a, b = await first.next_message(), await second.next_message()

        await asyncio.gather(first.handle(*a), second.handle(*b))
    finally:
        await other.close()

    events = await results(redis, jobs_config)
    assert [type(e) for e in events] == [JobSucceeded, JobSucceeded]
    assert len(embedder.calls) == 1  # the second waited, then found the cache
    assert len(llm.calls) == 2  # one module and the reduce, once
