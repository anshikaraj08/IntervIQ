"""Internal HTTP API of the agents service (D111-D114): only Go calls it (D112).

StartInterview and SubmitTurn stream SSE on the POST response (D111): `delta`
events with the interviewer's text, then `done` with the status and the new turns
for Go to save, or `error`. The interview id is the checkpoint thread id (D82). The
last answer ends at the closing message; evaluation and the report then run in the
background, and GetReport polls for them (D114).

Run from ai/:  uv run --env-file ../.env uvicorn agents.server:app --port 8001
"""

import asyncio
import hmac
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, StateSnapshot
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from common.asgi import RequestContextMiddleware
from common.logs import error_body, setup_logging

from .graph.ingest import PROFILE
from .graph.interview import InterviewDeps, build_interview_graph, checkpoint_serde
from .graph.state import store_for
from .ingest.profile import RepoProfile
from .interview.config import InterviewConfig, load_interview_config
from .interview.evaluator import Evaluation
from .interview.report import Report
from .platform.llm import ChatClient
from .platform.prompts import Difficulty, Prompts, Rubric, load_rubric
from .rag.config import (
    RagConfig,
    gateway_url,
    load_rag_config,
    required_env,
    vector_database_url,
)
from .rag.embedding.client import EmbedClient
from .rag.storage import db

log = logging.getLogger(__name__)

API_TOKEN_ENV = "AGENTS_API_TOKEN"  # noqa: S105 (the variable's name, not a secret)
Status = Literal["waiting", "reporting", "finished"]
# Where a run that failed part way stopped: calling again finishes it.
_START_RETRY = {("plan",), ("greet",)}
_TURN_RETRY = {("respond",), ("next_topic",), ("close",)}
_REPORTING = {("evaluate",), ("report",)}


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartInterview(_Request):
    repo_id: UUID
    commit_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    difficulty: Difficulty
    areas: list[str] = Field(min_length=1)
    max_questions: int | None = None


class SubmitTurn(_Request):
    answer: str  # at most caps.answer_chars in interview.yaml


class ReportResponse(BaseModel):
    report: Report
    evaluations: list[Evaluation]
    tokens: dict[str, int]  # Groq tokens per role for the whole interview


class Pending(BaseModel):
    status: Literal["reporting"]


@dataclass
class Service:
    """What every request needs; one per process."""

    rag: RagConfig
    config: InterviewConfig
    prompts: Prompts
    rubric: Rubric
    embedder: EmbedClient
    llm: ChatClient
    connect: Callable[[], AbstractAsyncContextManager[psycopg.AsyncConnection]]
    saver: BaseCheckpointSaver
    token: str
    busy: set[str] = field(default_factory=set)  # interviews with a run going
    reports: dict[str, asyncio.Task] = field(default_factory=dict)

    @asynccontextmanager
    async def graph(self) -> AsyncIterator[CompiledStateGraph]:
        async with self.connect() as conn:
            deps = InterviewDeps(
                self.rag,
                self.config,
                self.prompts,
                self.rubric,
                self.embedder,
                self.llm,
                conn,
            )
            yield build_interview_graph(deps, self.saver)

    async def snapshot(self, thread: str) -> StateSnapshot:
        async with self.graph() as graph:
            return await graph.aget_state(_cfg(thread))

    async def profile(self, body: StartInterview) -> RepoProfile | None:
        state = {"repo_id": str(body.repo_id), "commit_sha": body.commit_sha}
        async with self.connect() as conn:
            cached = await store_for(conn, state).get_cached(PROFILE)  # type: ignore[arg-type]
        return RepoProfile.model_validate_json(cached) if cached else None

    async def run(
        self, thread: str, choose: Callable[[StateSnapshot], Any]
    ) -> AsyncIterator[str]:
        """One step of the interview as SSE. `choose` picks the graph input from
        the current state, or raises HTTPException if the call doesn't fit it."""
        if thread in self.busy:  # no await since the check: nothing can slip in
            yield _sse("error", error_body("busy", "a turn is already running"))
            return
        self.busy.add(thread)
        try:
            async with self.graph() as graph:
                cfg = _cfg(thread)
                state = await graph.aget_state(cfg)
                inp = choose(state)  # again, now that no other run can change it
                seen = len(state.values.get("transcript", []))
                async for chunk in graph.astream(
                    inp, cfg, stream_mode="custom", interrupt_before=["evaluate"]
                ):
                    yield _sse("delta", chunk)
                state = await graph.aget_state(cfg)
        except HTTPException as e:
            yield _sse("error", error_body(_code(e.status_code), str(e.detail)))
            return
        except Exception:
            log.exception("interview run failed", extra={"interview_id": thread})
            body = error_body("run_failed", "the turn failed: send the call again")
            yield _sse("error", body)
            return
        finally:
            self.busy.discard(thread)
        status = _status(state)
        if status == "reporting":
            self.finish(thread)
        turns = state.values["transcript"][seen:]
        yield _sse("done", {"status": status, "turns": turns})

    def finish(self, thread: str) -> None:
        """Runs evaluation and the report in the background, once at a time."""
        if (task := self.reports.get(thread)) and not task.done():
            return

        async def report() -> None:
            try:
                async with self.graph() as graph:
                    await graph.ainvoke(None, _cfg(thread))
            except Exception:
                log.exception("report failed", extra={"interview_id": thread})
                raise

        self.reports[thread] = asyncio.create_task(report())

    async def aclose(self) -> None:
        for task in self.reports.values():
            task.cancel()
        await asyncio.gather(*self.reports.values(), return_exceptions=True)


def create_app(
    open_service: Callable[[], AbstractAsyncContextManager[Service]],
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with open_service() as service:
            app.state.service = service
            try:
                yield
            finally:
                await service.aclose()

    bearer = HTTPBearer(auto_error=False)

    def service(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Service:
        """The service, once the caller has shown the shared token (D112)."""
        svc: Service = request.app.state.service
        given = credentials.credentials.encode() if credentials else b""
        if not hmac.compare_digest(given, svc.token.encode()):
            raise HTTPException(401, "invalid token", {"WWW-Authenticate": "Bearer"})
        return svc

    Authorized = Annotated[Service, Depends(service)]

    app = FastAPI(title="IntervIQ agents API", lifespan=lifespan)
    app.add_middleware(RequestContextMiddleware)
    _add_error_handlers(app)
    sse = {
        "response_class": StreamingResponse,
        "responses": {200: {"content": {"text/event-stream": {}}}},
    }

    @app.post("/interviews/{interview_id}", **sse)
    async def start_interview(
        interview_id: UUID, body: StartInterview, svc: Authorized
    ):
        """StartInterview (SSE): plans the interview and asks the first question.

        409 if the commit isn't ingested (D113) or the interview already started.
        Calling again after a failed start finishes it.
        """
        try:
            areas = svc.config.check_areas(body.areas)
            svc.config.topic_count(body.max_questions)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        thread = str(interview_id)

        def choose(state: StateSnapshot) -> Any:
            if not state.values:
                return start
            if state.next in _START_RETRY:
                return None
            raise HTTPException(409, "the interview has already started")

        if (profile := await svc.profile(body)) is None:
            raise HTTPException(409, "this repo commit hasn't been ingested")
        start = body.model_dump(mode="json") | {"areas": areas, "profile": profile}
        choose(await svc.snapshot(thread))  # the usual errors as plain JSON
        return StreamingResponse(
            svc.run(thread, choose), media_type="text/event-stream"
        )

    @app.post("/interviews/{interview_id}/turns", **sse)
    async def submit_turn(interview_id: UUID, body: SubmitTurn, svc: Authorized):
        """SubmitTurn (SSE): records the answer and says what comes next.

        `done` has status `waiting` (another answer is due) or `reporting` (the
        interview is over: poll GetReport). 409 unless an answer is due. Calling
        again after a failed turn finishes it; its answer is already recorded.
        """
        if len(body.answer) > svc.config.caps.answer_chars:
            raise HTTPException(
                422, f"answers are limited to {svc.config.caps.answer_chars} characters"
            )
        thread = str(interview_id)

        def choose(state: StateSnapshot) -> Any:
            if not state.values:
                raise HTTPException(404, "no such interview")
            if state.next == ("wait",):
                return Command(resume=body.answer)
            if state.next in _TURN_RETRY:
                return None
            raise HTTPException(409, "the interview isn't waiting for an answer")

        choose(await svc.snapshot(thread))
        return StreamingResponse(
            svc.run(thread, choose), media_type="text/event-stream"
        )

    @app.get(
        "/interviews/{interview_id}/report",
        responses={202: {"model": Pending}},
    )
    async def get_report(interview_id: UUID, svc: Authorized) -> ReportResponse:
        """GetReport: 200 with the report, or 202 while it's being written (D114).

        409 while the interview is still going. A report that failed is started
        again by the next call, from its checkpoint.
        """
        thread = str(interview_id)
        state = await svc.snapshot(thread)
        if not state.values:
            raise HTTPException(404, "no such interview")
        if "report" in state.values:
            svc.reports.pop(thread, None)
            v = state.values
            return ReportResponse(
                report=v["report"], evaluations=v["evaluations"], tokens=v["tokens"]
            )
        if state.next not in _REPORTING:
            raise HTTPException(409, "the interview is still going")
        task = svc.reports.get(thread)
        if task and task.done() and task.exception():
            del svc.reports[thread]  # the next call starts it again
            raise HTTPException(503, "the report failed: try again")
        svc.finish(thread)
        return JSONResponse({"status": "reporting"}, 202)  # type: ignore[return-value]

    return app


def _cfg(thread: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": thread}}


def _status(state: StateSnapshot) -> Status:
    if state.next == ("wait",):
        return "waiting"
    return "finished" if "report" in state.values else "reporting"


def _sse(event: str, data: dict[str, Any]) -> str:
    # JSON keeps newlines in the text from breaking the event.
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


def _code(status: int) -> str:
    return HTTPStatus(status).phrase.lower().replace(" ", "_")


def _add_error_handlers(app: FastAPI) -> None:
    """Every error leaves the service in one JSON shape (D61)."""

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, e: StarletteHTTPException) -> JSONResponse:
        body = error_body(_code(e.status_code), str(e.detail))
        return JSONResponse(body, e.status_code, headers=e.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(
        request: Request, e: RequestValidationError
    ) -> JSONResponse:
        # loc and msg only: the input itself may be an answer or repo code.
        errors = [{"loc": err["loc"], "msg": err["msg"]} for err in e.errors()]
        body = error_body("invalid_request", "request is invalid", errors=errors)
        return JSONResponse(body, 422)


@asynccontextmanager
async def _open_service() -> AsyncIterator[Service]:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg_pool import AsyncConnectionPool

    setup_logging("agents")  # at startup, not on import
    token = required_env(API_TOKEN_ENV)
    rag, config = load_rag_config(), load_interview_config()
    url = vector_database_url()
    async with AsyncExitStack() as stack:
        pool = await stack.enter_async_context(
            AsyncConnectionPool(url, kwargs={"autocommit": True}, open=False)
        )
        embedder = EmbedClient(gateway_url(), rag.embed.timeout_s)
        stack.push_async_callback(embedder.aclose)
        llm = ChatClient(gateway_url(), config.planner.chat_timeout_s)
        stack.push_async_callback(llm.aclose)
        async with pool.connection() as conn:
            await db.migrate(conn)
        saver = AsyncPostgresSaver(pool, serde=checkpoint_serde())
        await saver.setup()  # D99
        yield Service(
            rag,
            config,
            Prompts(),
            load_rubric(),
            embedder,
            llm,
            pool.connection,
            saver,
            token,
        )


app = create_app(_open_service)
