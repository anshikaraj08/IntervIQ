"""Ingest worker (D78, D79, D100, D107): runs ingest jobs from the Redis stream.

Each job runs the ingest graph on Go's clone at <workspace>/<repo_id>/<commit_sha>,
holding a Postgres advisory lock for that commit so duplicate jobs never ingest it
twice. The result is published before the job is acknowledged: a crash in between
runs the job again, which the ingest cache makes cheap (at-least-once). A job left
unacknowledged for reclaim_idle_ms is taken over, and after max_deliveries it moves
to the dead-letter stream.

Run from ai/:  uv run --env-file ../.env python -m agents.jobs.worker
"""

import asyncio
import logging
import os
import socket
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from common.logs import new_request_id, request_id, setup_logging

from ..graph.ingest import IngestDeps, build_ingest_graph
from ..ingest.profile import RepoProfile
from ..platform.llm import ChatClient
from ..rag.config import RagConfig, gateway_url, load_rag_config, vector_database_url
from ..rag.embedding.client import EmbedClient
from ..rag.storage import db
from .config import JobsConfig, load_jobs_config, redis_url, workspace_dir
from .messages import IngestJob, JobFailed, JobSucceeded
from .publisher import Publisher

log = logging.getLogger(__name__)

Message = tuple[str, dict[str, str] | None]  # (stream id, fields)


class JobError(Exception):
    """A failure whose message is safe to show to the user."""


@dataclass
class Worker:
    redis: Redis
    jobs: JobsConfig
    rag: RagConfig
    embedder: EmbedClient
    llm: ChatClient
    conn: psycopg.AsyncConnection  # one per worker: the lock belongs to it (D107)
    workspace: Path  # resolved
    consumer: str
    publisher: Publisher = field(init=False)

    def __post_init__(self) -> None:
        self.publisher = Publisher(self.redis, self.jobs)

    async def run(self) -> None:
        await self.ensure_group()
        log.info("ingest worker started", extra={"consumer": self.consumer})
        while True:
            if message := await self.next_message():
                await self.handle(*message)

    async def ensure_group(self) -> None:
        try:
            await self.redis.xgroup_create(
                self.jobs.stream, self.jobs.group, id="0", mkstream=True
            )
        except ResponseError as e:
            if "BUSYGROUP" not in str(e):  # the group already exists
                raise

    async def next_message(self) -> Message | None:
        """A job left pending too long by any worker, else a new one (blocks)."""
        _, claimed, *_ = await self.redis.xautoclaim(
            self.jobs.stream,
            self.jobs.group,
            self.consumer,
            min_idle_time=self.jobs.reclaim_idle_ms,
            start_id="0-0",
            count=1,
        )
        if claimed:
            return claimed[0]
        reply = await self.redis.xreadgroup(
            self.jobs.group,
            self.consumer,
            {self.jobs.stream: ">"},
            count=1,
            block=self.jobs.block_ms,
        )
        return reply[0][1][0] if reply else None

    async def handle(self, message_id: str, fields: dict[str, str] | None) -> None:
        request_id.set(new_request_id())
        data = (fields or {}).get("data", "")
        try:
            job = IngestJob.model_validate_json(data)
        except ValidationError:
            # Sending it again can't fix it: no retries, and no job_id to report to.
            log.warning("ingest worker: invalid job", extra={"message_id": message_id})
            await self._dead_letter(message_id, data, "invalid job")
            return
        request_id.set(str(job.job_id))  # one id across agents and gateway logs (D62)

        attempt = await self._deliveries(message_id)
        try:
            if attempt > self.jobs.max_deliveries:  # it never finished, e.g. a crash
                raise JobError(f"gave up after {attempt - 1} attempts")
            chunk_count, profile = await self._ingest(job)
        except Exception as e:  # every failure is reported to Go
            error = str(e) if isinstance(e, JobError) else type(e).__name__
            dead = attempt >= self.jobs.max_deliveries
            log.warning(
                "ingest job failed",
                extra={"attempt": attempt, "dead": dead, "error": error},
                exc_info=not isinstance(e, JobError),
            )
            await self.publisher.publish(
                JobFailed(job_id=job.job_id, error=error, attempt=attempt, dead=dead)
            )
            if dead:
                await self._dead_letter(message_id, data, error)
            return  # not acknowledged: reclaimed after reclaim_idle_ms
        await self.publisher.publish(
            JobSucceeded(job_id=job.job_id, chunk_count=chunk_count, profile=profile)
        )
        await self.redis.xack(self.jobs.stream, self.jobs.group, message_id)

    async def _ingest(self, job: IngestJob) -> tuple[int, RepoProfile]:
        path = (self.workspace / str(job.repo_id) / job.commit_sha).resolve()
        if not path.is_relative_to(self.workspace) or not path.is_dir():
            raise JobError(f"no clone of commit {job.commit_sha} in the workspace")
        key = f"{job.repo_id}:{job.commit_sha}"
        # A session lock: it lasts the ~80 s ingest without a long transaction, and
        # goes away with the connection if the worker dies (D107).
        await self.conn.execute(
            "SELECT pg_advisory_lock(hashtextextended(%s, 0))", (key,)
        )
        try:
            graph = build_ingest_graph(
                IngestDeps(
                    self.rag,
                    self.embedder,
                    self.llm,
                    self.conn,
                    self.publisher.progress_for(job.job_id),
                )
            )
            state = await graph.ainvoke(
                {
                    "repo_id": str(job.repo_id),
                    "repo_url": job.repo_url,
                    "commit_sha": job.commit_sha,
                    "repo_path": str(path),
                }
            )
        finally:
            await self.conn.execute(
                "SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (key,)
            )
        return state["chunk_count"], state["profile"]

    async def _deliveries(self, message_id: str) -> int:
        rows = await self.redis.xpending_range(
            self.jobs.stream, self.jobs.group, min=message_id, max=message_id, count=1
        )
        return rows[0]["times_delivered"] if rows else 1

    async def _dead_letter(self, message_id: str, data: str, error: str) -> None:
        """Copied to the dead-letter stream first, then acknowledged (never lost)."""
        await self.redis.xadd(
            self.jobs.dead_letter_stream,
            {"data": data, "error": error, "message_id": message_id},
            maxlen=self.jobs.stream_maxlen,
            approximate=True,
        )
        await self.redis.xack(self.jobs.stream, self.jobs.group, message_id)


async def main() -> None:
    setup_logging("agents")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    rag, jobs = load_rag_config(), load_jobs_config()
    redis = Redis.from_url(
        redis_url(), decode_responses=True, socket_timeout=jobs.redis_timeout_s
    )
    embedder = EmbedClient(gateway_url(), rag.embed.timeout_s)
    llm = ChatClient(gateway_url(), rag.analyzer.chat_timeout_s)
    conn = await db.connect(vector_database_url())
    try:
        await db.migrate(conn)
        consumer = f"{socket.gethostname()}-{os.getpid()}"
        worker = Worker(
            redis, jobs, rag, embedder, llm, conn, workspace_dir(), consumer
        )
        await worker.run()
    finally:
        await conn.close()
        await embedder.aclose()
        await llm.aclose()
        await redis.aclose()


if __name__ == "__main__":
    # psycopg's async mode needs a selector loop (Windows defaults to Proactor).
    asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
