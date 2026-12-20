"""Event publisher (D78, D112): progress on a channel; results also on a stream.

A result is added to the result stream before it is published, so if the process
dies in between, Go still reads it from the stream.
"""

from typing import Any
from uuid import UUID

from redis.asyncio import Redis

from ..platform.progress import Progress
from .config import JobsConfig
from .messages import (
    InterviewEvent,
    JobFailed,
    JobProgress,
    JobSucceeded,
    ReportDelayed,
    ReportFailed,
    ReportReady,
)


class Publisher:
    def __init__(self, redis: Redis, config: JobsConfig) -> None:
        self._redis = redis
        self._config = config

    async def publish(
        self, event: JobProgress | JobSucceeded | JobFailed | InterviewEvent
    ) -> None:
        if isinstance(event, ReportReady | ReportDelayed | ReportFailed):
            stream = self._config.interview_results_stream
            channel = self._config.interview_channel(event.interview_id)
        else:
            stream = self._config.results_stream
            channel = self._config.channel(event.job_id)
        data = event.model_dump_json()
        if not isinstance(event, JobProgress):
            await self._redis.xadd(
                stream,
                {"data": data},
                maxlen=self._config.stream_maxlen,
                approximate=True,
            )
        await self._redis.publish(channel, data)

    def progress_for(self, job_id: UUID) -> Progress:
        """A Progress callback for the graph that publishes this job's events."""

        async def progress(stage: str, detail: dict[str, Any]) -> None:
            await self.publish(JobProgress(job_id=job_id, stage=stage, detail=detail))

        return progress
