"""Interview finisher (D112, D113): writes the report of each finished interview.

SubmitTurn adds an interview to the finish stream once its closing message is said.
This consumer resumes the interview graph from its checkpoint, which runs the
Evaluator and the Report agent, then publishes report_ready. On the gateway's daily
limit (429, D37) the interview is added again with retry_at, and is resumed then:
only the failed node runs again. While an entry waits or runs it is re-claimed every
half reclaim_idle_ms, so no other consumer takes it over; an entry left by a dead
process is reclaimed (D79). Other failures are retried up to max_deliveries.

Runs inside the agents server (D114).
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel, ConfigDict, ValidationError
from redis.asyncio import Redis

from common.logs import request_id

from . import streams
from .config import JobsConfig
from .messages import ReportDelayed, ReportFailed, ReportReady
from .publisher import Publisher

log = logging.getLogger(__name__)

# Where a finished interview's graph can stand: before evaluate (SubmitTurn stops
# there), at a node that failed, or done (a repeat: report_ready is sent again).
FINISHING = {("evaluate",), ("report",), ()}


class FinishEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    interview_id: UUID
    retry_at: datetime


def thread(interview_id: UUID) -> dict[str, Any]:
    """The graph config of an interview: its id is the checkpoint thread."""
    return {"configurable": {"thread_id": str(interview_id)}}


def daily_limit_retry_at(e: BaseException) -> datetime | None:
    """When to try again, if `e` is the gateway's daily limit (429 + Retry-After)."""
    if not isinstance(e, httpx.HTTPStatusError) or e.response.status_code != 429:
        return None
    try:
        wait = int(e.response.headers["Retry-After"])
    except (KeyError, ValueError):
        return None
    return datetime.now(UTC) + timedelta(seconds=max(wait, 0))


@dataclass
class Finisher:
    redis: Redis
    config: JobsConfig
    graph: CompiledStateGraph
    consumer: str
    publisher: Publisher = field(init=False)
    _active: set[UUID] = field(init=False, default_factory=set)
    _tasks: set[asyncio.Task] = field(init=False, default_factory=set)

    def __post_init__(self) -> None:
        self.publisher = Publisher(self.redis, self.config)

    async def enqueue(
        self, interview_id: UUID, retry_at: datetime | None = None
    ) -> None:
        entry = FinishEntry(
            interview_id=interview_id, retry_at=retry_at or datetime.now(UTC)
        )
        await self.redis.xadd(
            self.config.finish_stream,
            {"data": entry.model_dump_json()},
            maxlen=self.config.stream_maxlen,
            approximate=True,
        )

    async def run(self) -> None:
        stream = self.config.finish_stream
        await streams.ensure_group(self.redis, stream, self.config.group)
        log.info("interview finisher started", extra={"consumer": self.consumer})
        try:
            while True:
                message = await streams.next_message(
                    self.redis, self.config, stream, self.consumer
                )
                if message:  # each runs on its own, so a waiting one blocks no other
                    task = asyncio.create_task(self.handle(*message))
                    self._tasks.add(task)
                    task.add_done_callback(self._tasks.discard)
        finally:
            for task in self._tasks:
                task.cancel()

    async def handle(self, message_id: str, fields: dict[str, str] | None) -> None:
        beat = asyncio.create_task(self._keep_claimed(message_id))
        try:
            await self._finish(message_id, (fields or {}).get("data", ""))
        finally:
            beat.cancel()

    async def _finish(self, message_id: str, data: str) -> None:
        try:
            entry = FinishEntry.model_validate_json(data)
        except ValidationError:
            log.warning("finisher: invalid entry", extra={"message_id": message_id})
            await self._ack(message_id)
            return
        interview_id = entry.interview_id
        request_id.set(str(interview_id))
        if interview_id in self._active:  # a repeat of one being finished here
            await self._ack(message_id)
            return
        self._active.add(interview_id)
        try:
            await self._run(message_id, entry)
        finally:
            self._active.discard(interview_id)

    async def _run(self, message_id: str, entry: FinishEntry) -> None:
        interview_id = entry.interview_id
        if (wait := (entry.retry_at - datetime.now(UTC)).total_seconds()) > 0:
            await asyncio.sleep(wait)
        snapshot = await self.graph.aget_state(thread(interview_id))
        if not snapshot.values or snapshot.next not in FINISHING:
            log.warning("finisher: not finished", extra={"next": snapshot.next})
            await self._ack(message_id)
            return
        attempt = await streams.deliveries(
            self.redis, self.config.finish_stream, self.config.group, message_id
        )
        try:
            if attempt > self.config.max_deliveries:  # it never finished: a crash
                raise RuntimeError(f"gave up after {attempt - 1} attempts")
            await self.graph.ainvoke(None, thread(interview_id))
        except Exception as e:
            await self._failed(message_id, interview_id, attempt, e)
            return
        await self.publisher.publish(ReportReady(interview_id=interview_id))
        await self._ack(message_id)

    async def _failed(
        self, message_id: str, interview_id: UUID, attempt: int, e: Exception
    ) -> None:
        if retry_at := daily_limit_retry_at(e):
            log.info("finisher: daily limit", extra={"retry_at": retry_at.isoformat()})
            await self.enqueue(interview_id, retry_at)
            await self.publisher.publish(
                ReportDelayed(interview_id=interview_id, retry_at=retry_at)
            )
            await self._ack(message_id)
            return
        dead = attempt >= self.config.max_deliveries
        log.warning(
            "interview report failed",
            extra={"attempt": attempt, "dead": dead},
            exc_info=True,
        )
        await self.publisher.publish(
            ReportFailed(
                interview_id=interview_id,
                error=type(e).__name__,
                attempt=attempt,
                dead=dead,
            )
        )
        if dead:
            await self._ack(message_id)
        # Else not acknowledged: reclaimed after reclaim_idle_ms.

    async def _keep_claimed(self, message_id: str) -> None:
        while True:
            await asyncio.sleep(self.config.reclaim_idle_ms / 2000)
            # JUSTID resets the idle time without counting a delivery.
            await self.redis.xclaim(
                self.config.finish_stream,
                self.config.group,
                self.consumer,
                min_idle_time=0,
                message_ids=[message_id],
                justid=True,
            )

    async def _ack(self, message_id: str) -> None:
        await self.redis.xack(self.config.finish_stream, self.config.group, message_id)
