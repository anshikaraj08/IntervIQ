"""Internal HTTP API for the Go backend (D9, D112-D115).

StartInterview, SubmitTurn and Retry stream what the interviewer says over SSE:
`delta` events with text, then one `done` event (`ended` is true after the closing
message), or an `error` event in D61's shape if the run fails part way. Problems found
before the run starts are normal JSON responses. A run carries on if the caller
disconnects; its turns are in the checkpoint. After the closing message the report is
written in the background (D112) and announced with report_ready; GetReport returns it.

No auth (D115): bind it to localhost or the internal network only.
Run from ai/:  uv run --env-file ../.env python -m agents.server [--host H] [--port P]
"""

import argparse
import asyncio
import json
import logging
import os
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any
from uuid import UUID

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from starlette.exceptions import HTTPException as StarletteHTTPException

from common.asgi import RequestContextMiddleware
from common.logs import error_body, setup_logging

from .graph.ingest import PROFILE
from .graph.interview import InterviewDeps, build_interview_graph, checkpoint_serde
from .ingest.profile import RepoProfile
from .interview.config import InterviewConfig, load_interview_config
from .interview.report import Report
from .jobs.config import load_jobs_config, redis_url
from .jobs.finisher import FINISHING, Finisher, daily_limit_retry_at, thread
from .platform.llm import ChatClient
from .platform.prompts import Difficulty, Prompts, load_rubric
from .rag.config import gateway_url, load_rag_config, vector_database_url
from .rag.embedding.client import EmbedClient
from .rag.storage import db
from .rag.storage.store import PgVectorStore

log = logging.getLogger(__name__)

SSE = {200: {"content": {"text/event-stream": {}}}}
WAITING = ("wait",)  # the graph is paused for an answer
ENDED = ("evaluate",)  # the closing message is said; the finisher takes over


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartInterview(_Request):
    interview_id: UUID  # interviews.id; also the checkpoint thread
    repo_id: UUID
    commit_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    difficulty: Difficulty
    areas: list[str] = Field(min_length=1)
    max_questions: int | None = None


class SubmitTurn(_Request):
    answer: str


@dataclass
class Interviews:
    graph: CompiledStateGraph
    config: InterviewConfig
    profile_of: Callable[[UUID, str], Awaitable[RepoProfile | None]]
    finish: Callable[[UUID], Awaitable[None]]  # queues the report (D112)
    _running: set[UUID] = field(default_factory=set)
    _tasks: set[asyncio.Task] = field(default_factory=set)

    def claim(self, interview_id: UUID) -> None:
        """One run per interview at a time; released when its run ends."""
        if interview_id in self._running:
            raise HTTPException(409, "the interview is busy")
        self._running.add(interview_id)

    def release(self, interview_id: UUID) -> None:
        self._running.discard(interview_id)

    async def paused_at(self, interview_id: UUID) -> tuple[str, ...]:
        snapshot = await self.graph.aget_state(thread(interview_id))
        if not snapshot.values:
            raise HTTPException(404, "no such interview")
        return snapshot.next

    def stream(self, interview_id: UUID, inp: Any) -> StreamingResponse:
        """Runs the graph in a task, so it finishes even if the caller goes away."""
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        task = asyncio.create_task(self._drive(interview_id, inp, queue))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

        async def events() -> AsyncIterator[str]:
            while (event := await queue.get()) is not None:
                yield event

        return StreamingResponse(events(), media_type="text/event-stream")

    async def _drive(
        self, interview_id: UUID, inp: Any, queue: asyncio.Queue[str | None]
    ) -> None:
        cfg = thread(interview_id)
        try:
            async for chunk in self.graph.astream(
                inp, cfg, stream_mode="custom", interrupt_before=["evaluate"]
            ):
                queue.put_nowait(_sse("delta", {"text": chunk["text"]}))
            ended = (await self.graph.aget_state(cfg)).next == ENDED
            if ended:
                await self.finish(interview_id)
            queue.put_nowait(_sse("done", {"ended": ended}))
        except Exception as e:
            if daily_limit_retry_at(e):
                body = error_body("daily_limit", "the model's daily limit is reached")
            else:
                log.exception("interview run failed")
                body = error_body("internal", "internal error")
            queue.put_nowait(_sse("error", body))
        finally:
            self.release(interview_id)
            queue.put_nowait(None)

    async def aclose(self) -> None:
        for task in self._tasks:
            task.cancel()


def create_app(
    open_interviews: Callable[[], AbstractAsyncContextManager[Interviews]],
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with open_interviews() as interviews:
            app.state.interviews = interviews
            try:
                yield
            finally:
                await interviews.aclose()

    app = FastAPI(title="IntervIQ agents", lifespan=lifespan)
    app.add_middleware(RequestContextMiddleware)
    _add_error_handlers(app)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/interviews", response_class=StreamingResponse, responses=SSE)
    async def start_interview(body: StartInterview, request: Request):
        """StartInterview: plans the interview, then streams the first question."""
        interviews: Interviews = request.app.state.interviews
        try:
            areas = interviews.config.check_areas(body.areas)
            interviews.config.topic_count(body.max_questions)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        interviews.claim(body.interview_id)
        try:
            snapshot = await interviews.graph.aget_state(thread(body.interview_id))
            if snapshot.values:
                raise HTTPException(409, "the interview has already started")
            profile = await interviews.profile_of(body.repo_id, body.commit_sha)
            if profile is None:
                raise HTTPException(409, "the repo is not ingested at this commit")
        except BaseException:
            interviews.release(body.interview_id)
            raise
        state = {
            "repo_id": str(body.repo_id),
            "commit_sha": body.commit_sha,
            "profile": profile,
            "difficulty": body.difficulty,
            "areas": areas,
            "max_questions": body.max_questions,
        }
        return interviews.stream(body.interview_id, state)

    @app.post(
        "/interviews/{interview_id}/turns",
        response_class=StreamingResponse,
        responses=SSE,
    )
    async def submit_turn(interview_id: UUID, body: SubmitTurn, request: Request):
        """SubmitTurn: the candidate's answer in, the interviewer's reply out."""
        interviews: Interviews = request.app.state.interviews
        if len(body.answer) > interviews.config.max_answer_chars:
            limit = interviews.config.max_answer_chars
            raise HTTPException(413, f"answers are limited to {limit} chars")
        interviews.claim(interview_id)
        try:
            if await interviews.paused_at(interview_id) != WAITING:
                raise HTTPException(409, "the interview is not waiting for an answer")
        except BaseException:
            interviews.release(interview_id)
            raise
        return interviews.stream(interview_id, Command(resume=body.answer))

    @app.post(
        "/interviews/{interview_id}/retry",
        response_class=StreamingResponse,
        responses=SSE,
    )
    async def retry(interview_id: UUID, request: Request):
        """Runs again the step of a run that failed, or queues the report again."""
        interviews: Interviews = request.app.state.interviews
        interviews.claim(interview_id)
        try:
            at = await interviews.paused_at(interview_id)
            if at == WAITING:
                raise HTTPException(409, "the interview is waiting for an answer")
            if at in FINISHING:  # the finisher skips one already done or running
                await interviews.finish(interview_id)
        except BaseException:
            interviews.release(interview_id)
            raise
        if at in FINISHING:
            interviews.release(interview_id)
            return JSONResponse({"status": "report_queued"}, 202)
        return interviews.stream(interview_id, None)

    @app.get("/interviews/{interview_id}/report")
    async def get_report(interview_id: UUID, request: Request) -> Report:
        """GetReport: the report, once report_ready has been sent."""
        interviews: Interviews = request.app.state.interviews
        snapshot = await interviews.graph.aget_state(thread(interview_id))
        if not snapshot.values:
            raise HTTPException(404, "no such interview")
        if (report := snapshot.values.get("report")) is None:
            raise HTTPException(409, "the report is not ready")
        return report

    return app


def _sse(event: str, data: dict[str, Any]) -> str:
    # JSON keeps newlines in the text from breaking the event.
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def _add_error_handlers(app: FastAPI) -> None:
    """Every error leaves the service in one JSON shape (D61)."""

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, e: StarletteHTTPException) -> JSONResponse:
        code = HTTPStatus(e.status_code).phrase.lower().replace(" ", "_")
        body = error_body(code, str(e.detail))
        return JSONResponse(body, e.status_code, headers=e.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(
        request: Request, e: RequestValidationError
    ) -> JSONResponse:
        # loc and msg only: the input itself may be the candidate's answer.
        errors = [{"loc": err["loc"], "msg": err["msg"]} for err in e.errors()]
        body = error_body("invalid_request", "request is invalid", errors=errors)
        return JSONResponse(body, 422)


@asynccontextmanager
async def _open_interviews() -> AsyncIterator[Interviews]:
    setup_logging("agents")  # at startup, not on import
    logging.getLogger("httpx").setLevel(logging.WARNING)
    rag, config, jobs = load_rag_config(), load_interview_config(), load_jobs_config()
    redis = Redis.from_url(
        redis_url(), decode_responses=True, socket_timeout=jobs.redis_timeout_s
    )
    embedder = EmbedClient(gateway_url(), rag.embed.timeout_s)
    llm = ChatClient(gateway_url(), config.planner.chat_timeout_s)
    conn = await db.connect(vector_database_url())
    saver_conn = await db.connect(vector_database_url())
    consumer = None
    try:
        await db.migrate(conn)
        saver = AsyncPostgresSaver(saver_conn, serde=checkpoint_serde())
        await saver.setup()  # D99
        deps = InterviewDeps(rag, config, Prompts(), load_rubric(), embedder, llm, conn)
        graph = build_interview_graph(deps, saver)
        finisher = Finisher(redis, jobs, graph, f"{socket.gethostname()}-{os.getpid()}")

        async def profile_of(repo_id: UUID, commit_sha: str) -> RepoProfile | None:
            cached = await PgVectorStore(conn, repo_id, commit_sha).get_cached(PROFILE)
            return RepoProfile.model_validate_json(cached) if cached else None

        consumer = asyncio.create_task(finisher.run())
        yield Interviews(graph, config, profile_of, finisher.enqueue)
    finally:
        if consumer:
            consumer.cancel()
            with suppress(asyncio.CancelledError):
                await consumer
        await saver_conn.close()
        await conn.close()
        await embedder.aclose()
        await llm.aclose()
        await redis.aclose()


app = create_app(_open_interviews)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()
    server = uvicorn.Server(
        uvicorn.Config(app, host=args.host, port=args.port, log_config=None)
    )
    # psycopg's async mode needs a selector loop (Windows defaults to Proactor).
    asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)
