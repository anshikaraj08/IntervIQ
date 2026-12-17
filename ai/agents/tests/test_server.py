import asyncio
import json
import re
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agents.graph import state as graph_state
from agents.graph.ingest import PROFILE
from agents.graph.interview import checkpoint_serde
from agents.ingest.profile import RepoProfile
from agents.interview.config import load_interview_config
from agents.interview.plan import Plan, Snippet, Topic
from agents.interview.planner import plan_cache_key
from agents.jobs.config import load_jobs_config
from agents.platform.llm import ChatClient, Reply
from agents.platform.prompts import Prompts, load_rubric
from agents.rag.config import load_rag_config
from agents.server import Service, create_app

pytestmark = pytest.mark.anyio

TOKEN = "test-token"  # noqa: S105 (a test value)
AUTH = {"Authorization": f"Bearer {TOKEN}"}
CONFIG = load_interview_config()
RUBRIC = load_rubric()
REPO, SHA = uuid.uuid4(), "b" * 40
BODY = {
    "repo_id": str(REPO),
    "commit_sha": SHA,
    "difficulty": "mid",
    "areas": ["security"],
    "max_questions": 1,
}
TOPIC = Topic(
    id=0,
    area="security",
    title="Paths",
    target_files=["app/f.py"],
    expected_points=["a point"],
    question="Question 0?",
    snippets=[Snippet(path="app/f.py", start_line=1, end_line=2, text="x")],
)
PROFILE_JSON = RepoProfile(
    summary="An app.",
    languages={"python": 1},
    architecture={"style": "layered", "components": [], "data_flow": "x"},
    modules=[],
    patterns=[],
    risks=[],
    key_files=[],
    file_count=1,
    chunk_count=1,
).model_dump_json()


class FakeStore:
    """Only REPO is ingested; its profile and plan are cached."""

    def __init__(self, conn, repo_id, commit_sha):
        self.cache = {}
        if repo_id == REPO:
            plan = Plan(difficulty="mid", areas=["security"], topics=[TOPIC])
            self.cache = {
                PROFILE: PROFILE_JSON,
                plan_cache_key("mid", ["security"], 1): plan.model_dump_json(),
            }

    async def get_cached(self, key):
        return self.cache.get(key)


class FakeRedis:
    """The stream commands the deferred reports use, on one stream."""

    def __init__(self):
        self.entries, self.added = {}, 0

    async def xadd(self, stream, fields, **_):
        self.added += 1
        self.entries[f"{self.added}-0"] = dict(fields)
        return f"{self.added}-0"

    async def xdel(self, stream, *ids):
        for entry in ids:
            self.entries.pop(entry, None)

    async def xrange(self, stream):
        return list(self.entries.items())


def daily_limit():
    request = httpx.Request("POST", "http://gateway/chat")
    response = httpx.Response(429, headers={"Retry-After": "3600"}, request=request)
    return httpx.HTTPStatusError("429", request=request, response=response)


class FakeLLM(ChatClient):
    """Interviewer streams from a script (an Exception entry fails that turn);
    the evaluator grades every answer 70 and the report says "Good."."""

    def __init__(self, *streams):
        self.streams = list(streams)
        self.fail_report = False
        self.limited = False  # the evaluator hits the daily limit

    async def stream(self, role, messages):
        pieces = self.streams.pop(0)
        if isinstance(pieces, Exception):
            raise pieces
        for piece in pieces:
            yield piece
        yield Reply("".join(pieces), "big", False, 50, 10)

    async def chat(self, role, messages, json_schema=None):
        if self.limited:
            raise daily_limit()
        if role == "report":
            if self.fail_report:
                raise httpx.ConnectError("gateway down")
            body = {"summary": "Good.", "strengths": ["clear"], "suggestions": []}
            return Reply(json.dumps(body), "big", False, 200, 40)
        grades = [
            {
                "answer_id": i,
                "scores": {d: 70 for d in RUBRIC.dimensions},
                "notes": "ok",
                "signal": "next_topic",
            }
            for i in re.findall(r"\[(A\d+)\]", messages[-1]["content"])
        ]
        return Reply(json.dumps({"answers": grades}), "big", False, 100, 20)


@pytest.fixture
async def api(monkeypatch):
    """(client, llm, service): an app on fakes and an in-memory checkpointer."""
    monkeypatch.setattr(graph_state, "PgVectorStore", FakeStore)
    llm = FakeLLM()

    @asynccontextmanager
    async def connect():
        yield None

    @asynccontextmanager
    async def open_service():
        yield Service(
            load_rag_config(),
            CONFIG,
            Prompts(),
            RUBRIC,
            None,
            llm,
            connect,
            InMemorySaver(serde=checkpoint_serde()),
            TOKEN,
            FakeRedis(),
            load_jobs_config(),
        )

    app = create_app(open_service)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            yield c, llm, app.state.service


def events(response):
    """The SSE body as [(event, data)]."""
    assert response.headers["content-type"].startswith("text/event-stream")
    out = []
    for block in response.text.strip().split("\n\n"):
        event, data = block.split("\n")
        out.append((event.removeprefix("event: "), json.loads(data[6:])))
    return out


def said(evts):
    return "".join(d["text"] for e, d in evts if e == "delta")


async def start(client, interview, body=BODY):
    return await client.post(f"/interviews/{interview}", json=body, headers=AUTH)


async def answer(client, interview, text):
    url = f"/interviews/{interview}/turns"
    return await client.post(url, json={"answer": text}, headers=AUTH)


async def report_when_done(client, interview, service):
    """GetReport once the background report has finished or failed."""
    await asyncio.gather(*service.reports.values(), return_exceptions=True)
    return await client.get(f"/interviews/{interview}/report", headers=AUTH)


async def test_a_whole_interview_over_http(api):
    client, llm, service = api
    llm.streams = [["ACTION: follow_up\n", "Why ", "that?"], ["ACTION: end"]]
    interview = uuid.uuid4()

    first = events(await start(client, interview))
    assert said(first).endswith("Question 0?")
    assert first[-1] == (
        "done",
        {
            "status": "waiting",
            "turns": [
                {
                    "seq": 1,
                    "topic_id": 0,
                    "speaker": "interviewer",
                    "kind": "question",
                    "text": said(first),
                }
            ],
        },
    )

    second = events(await answer(client, interview, "It checks paths."))
    assert said(second) == "Why that?"
    done = second[-1][1]
    assert done["status"] == "waiting"
    assert [(t["seq"], t["kind"]) for t in done["turns"]] == [
        (2, "answer"),
        (3, "follow_up"),
    ]

    url = f"/interviews/{interview}/report"
    assert (await client.get(url, headers=AUTH)).status_code == 409  # still going

    last = events(await answer(client, interview, "Because."))
    assert last[-1][1]["status"] == "reporting"
    assert [t["kind"] for t in last[-1][1]["turns"]] == ["answer", "closing"]
    assert said(last) in CONFIG.messages.closing

    got = await report_when_done(client, interview, service)
    assert got.status_code == 200
    body = got.json()
    assert (body["report"]["overall_score"], body["report"]["summary"]) == (70, "Good.")
    assert [e["seq"] for e in body["evaluations"]] == [2, 4]
    assert body["tokens"]["report"] == 240
    assert service.reports == {}  # forgotten once the report is served

    again = await answer(client, interview, "More?")
    assert again.status_code == 409


async def test_the_shared_token_is_required(api):
    client, _, _ = api
    for headers in ({}, {"Authorization": "Bearer wrong"}):
        r = await client.post(f"/interviews/{uuid.uuid4()}", json=BODY, headers=headers)
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "unauthorized"


async def test_start_refuses_bad_or_repeated_calls(api):
    client, llm, _ = api
    interview = uuid.uuid4()
    not_ingested = BODY | {"repo_id": str(uuid.uuid4())}
    assert (await start(client, interview, not_ingested)).status_code == 409
    assert (
        await start(client, interview, BODY | {"areas": ["vibes"]})
    ).status_code == 422
    too_many = BODY | {"max_questions": CONFIG.caps.topics.max + 1}
    assert (await start(client, interview, too_many)).status_code == 422
    bad_sha = BODY | {"commit_sha": "../../etc"}
    assert (await start(client, interview, bad_sha)).status_code == 422

    assert events(await start(client, interview))[-1][1]["status"] == "waiting"
    again = await start(client, interview)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "conflict")


async def test_submit_checks_the_interview_and_the_answer(api):
    client, _, _ = api
    assert (await answer(client, uuid.uuid4(), "hi")).status_code == 404
    long = "x" * (CONFIG.caps.answer_chars + 1)
    r = await answer(client, uuid.uuid4(), long)
    assert r.status_code == 422
    assert "x" * 50 not in r.text  # the answer isn't echoed back


async def test_a_failed_turn_is_finished_by_calling_again(api):
    client, llm, _ = api
    llm.streams = [httpx.ConnectError("gateway down"), ["ACTION: follow_up\n", "Why?"]]
    interview = uuid.uuid4()
    events(await start(client, interview))

    failed = events(await answer(client, interview, "It checks paths."))
    assert failed == [
        ("error", {"error": failed[0][1]["error"]}),
    ]
    assert failed[0][1]["error"]["code"] == "run_failed"
    assert "gateway" not in json.dumps(failed)  # no internal details

    retried = events(await answer(client, interview, "ignored: already recorded"))
    assert said(retried) == "Why?"
    turns = retried[-1][1]["turns"]
    assert [(t["seq"], t["kind"]) for t in turns] == [(3, "follow_up")]


async def test_a_turn_already_running_is_refused(api):
    client, _, service = api
    interview = uuid.uuid4()
    events(await start(client, interview))
    service.busy.add(str(interview))
    busy = events(await answer(client, interview, "Hi."))
    assert busy[0][1]["error"]["code"] == "busy"


async def test_a_failed_report_is_retried(api):
    client, llm, service = api
    llm.streams = [["ACTION: end"]]
    llm.fail_report = True
    interview = uuid.uuid4()
    events(await start(client, interview))
    events(await answer(client, interview, "Done."))

    failed = await report_when_done(client, interview, service)
    assert (failed.status_code, failed.json()["error"]["code"]) == (
        503,
        "service_unavailable",
    )
    assert service.redis.entries == {}  # only the daily limit is queued
    llm.fail_report = False
    url = f"/interviews/{interview}/report"
    assert (await client.get(url, headers=AUTH)).status_code == 202  # started again
    assert (await report_when_done(client, interview, service)).status_code == 200


async def test_a_report_at_the_daily_limit_waits_and_survives_a_restart(api):
    client, llm, service = api
    llm.streams = [["ACTION: end"]]
    llm.limited = True
    interview = uuid.uuid4()
    events(await start(client, interview))
    events(await answer(client, interview, "Done."))
    for _ in range(10):  # let the background run hit the limit
        if service.queued:
            break
        await asyncio.sleep(0.01)

    url = f"/interviews/{interview}/report"
    queued = await client.get(url, headers=AUTH)
    assert queued.status_code == 202
    assert queued.json()["status"] == "queued"
    retry_at = datetime.fromisoformat(queued.json()["retry_at"])
    assert 3590 < int(queued.headers["Retry-After"]) <= 3600
    [entry] = service.redis.entries.values()
    assert entry == {"interview_id": str(interview), "retry_at": retry_at.isoformat()}

    await service.aclose()  # a restart keeps the entry
    assert service.queued == {} and len(service.redis.entries) == 1
    entry["retry_at"] = datetime.now(UTC).isoformat()  # the limit has reset
    llm.limited = False
    await service.restore()
    got = await report_when_done(client, interview, service)
    assert got.status_code == 200
    assert service.redis.entries == {}
