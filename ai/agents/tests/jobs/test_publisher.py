from uuid import uuid4

import pytest

from agents.jobs.messages import JobFailed, job_event
from agents.jobs.publisher import Publisher

pytestmark = pytest.mark.anyio


async def subscribe(redis, channel):
    pubsub = redis.pubsub()
    await pubsub.subscribe(channel)
    await pubsub.get_message(timeout=1)  # the "subscribed" confirmation
    return pubsub


async def next_event(pubsub):
    message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=2)
    return job_event.validate_json(message["data"])


async def test_progress_goes_to_the_job_channel_only(redis, jobs_config):
    job_id = uuid4()
    pubsub = await subscribe(redis, jobs_config.channel(job_id))
    progress = Publisher(redis, jobs_config).progress_for(job_id)

    await progress("ingest_started", {"files": 3})

    event = await next_event(pubsub)
    assert (event.job_id, event.stage, event.detail) == (
        job_id,
        "ingest_started",
        {"files": 3},
    )
    assert await redis.xlen(jobs_config.results_stream) == 0
    await pubsub.aclose()


async def test_result_goes_to_the_stream_and_the_channel(redis, jobs_config):
    event = JobFailed(job_id=uuid4(), error="boom", attempt=1, dead=False)
    pubsub = await subscribe(redis, jobs_config.channel(event.job_id))

    await Publisher(redis, jobs_config).publish(event)

    entries = await redis.xrange(jobs_config.results_stream)
    assert [job_event.validate_json(f["data"]) for _, f in entries] == [event]
    assert await next_event(pubsub) == event
    await pubsub.aclose()
