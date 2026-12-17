import json
import re
import uuid

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from agents.graph import state as graph_state
from agents.graph.interview import (
    InterviewDeps,
    build_interview_graph,
    checkpoint_serde,
)
from agents.interview import evaluator, report
from agents.interview.config import load_interview_config
from agents.interview.plan import Plan, Snippet, Topic
from agents.interview.planner import plan_cache_key
from agents.platform.llm import ChatClient, Reply
from agents.platform.prompts import Prompts, load_rubric
from agents.rag.config import load_rag_config

pytestmark = pytest.mark.anyio

CONFIG = load_interview_config()
RUBRIC = load_rubric()
PLAN = Plan(
    difficulty="mid",
    areas=["security"],
    topics=[
        Topic(
            id=i,
            area="security",
            title=f"Topic {i}",
            target_files=[f"app/f{i}.py"],
            expected_points=["a point"],
            question=f"Question {i}?",
            snippets=[Snippet(path=f"app/f{i}.py", start_line=1, end_line=2, text="x")],
        )
        for i in range(2)
    ],
)
START = {
    "repo_id": str(uuid.uuid4()),
    "commit_sha": "a" * 40,
    "difficulty": "mid",
    "areas": ["security"],
    "max_questions": 2,
}


class FakeStore:
    """The plan cache only; the planner isn't run because the plan is cached."""

    cache = {plan_cache_key("mid", ["security"], 2): PLAN.model_dump_json()}

    def __init__(self, conn, repo_id, commit_sha):
        pass

    async def get_cached(self, key):
        return self.cache.get(key)


class FakeLLM(ChatClient):
    """Scripted Interviewer streams; summarizer and evaluator answer from the prompt."""

    def __init__(self, *streams):
        self.streams = list(streams)
        self.calls = []

    async def stream(self, role, messages):
        self.calls.append((role, messages))
        pieces = self.streams.pop(0)
        for piece in pieces:
            yield piece
        yield Reply("".join(pieces), "big", False, 50, 10)

    async def chat(self, role, messages, json_schema=None):
        self.calls.append((role, messages))
        if role == "summarizer":
            return Reply("Topic 0: explained it.", "small", False, 30, 5)
        if role == "report":
            body = {"summary": "Good.", "strengths": ["clear"], "suggestions": []}
            return Reply(json.dumps(body), "big", False, 200, 40)
        ids = re.findall(r"\[(A\d+)\]", messages[-1]["content"])
        grades = [
            {
                "answer_id": i,
                "scores": {d: 60 for d in RUBRIC.dimensions},
                "notes": "fine",
                "signal": "next_topic",
            }
            for i in ids
        ]
        return Reply(json.dumps({"answers": grades}), "big", False, 100, 20)


@pytest.fixture
def deps(monkeypatch):
    monkeypatch.setattr(graph_state, "PgVectorStore", FakeStore)

    def make(llm):
        return InterviewDeps(
            load_rag_config(), CONFIG, Prompts(), RUBRIC, None, llm, None
        )

    return make


async def step(graph, cfg, value):
    """Runs to the next pause or the end; returns what was said."""
    inp = START if value is None else Command(resume=value)
    return "".join(
        [c["text"] async for c in graph.astream(inp, cfg, stream_mode="custom")]
    )


async def test_full_interview_with_resume_from_a_new_graph(deps):
    llm = FakeLLM(
        ["ACTION: follow_up\n", "Why ", "symlinks?"],
        ["ACTION: next_topic"],
        ["ACTION: next_topic"],  # no questions left: the caps turn it into end
    )
    saver = InMemorySaver()
    cfg = {"configurable": {"thread_id": "interview-1"}}
    graph = build_interview_graph(deps(llm), saver)

    said = await step(graph, cfg, None)
    assert said.endswith("Question 0?") and "Topic 0" in said
    assert (await graph.aget_state(cfg)).next == ("wait",)

    assert await step(graph, cfg, "  It resolves paths.  ") == "Why symlinks?"
    assert "Question 1?" in await step(graph, cfg, "")

    # A restart: a new graph on the same checkpoints carries on where it paused.
    graph = build_interview_graph(deps(llm), saver)
    closing = await step(graph, cfg, "It caches.")
    assert closing in CONFIG.messages.closing

    state = (await graph.aget_state(cfg)).values
    assert not (await graph.aget_state(cfg)).next
    assert [
        (t["seq"], t["topic_id"], t["speaker"], t["kind"]) for t in state["transcript"]
    ] == [
        (1, 0, "interviewer", "question"),
        (2, 0, "candidate", "answer"),
        (3, 0, "interviewer", "follow_up"),
        (4, 0, "candidate", "answer"),
        (5, 1, "interviewer", "question"),
        (6, 1, "candidate", "answer"),
        (7, None, "interviewer", "closing"),
    ]
    texts = [t["text"] for t in state["transcript"]]
    assert texts[1] == "It resolves paths." and texts[3] == "(no answer)"
    assert state["summary"] == "Topic 0: explained it."
    assert [(e.seq, e.overall_score) for e in state["evaluations"]] == [
        (2, 60),
        (4, 60),
        (6, 60),
    ]
    assert state["tokens"] == {
        "planner": 0,  # cached plan
        "interviewer": 3 * 60,
        "summarizer": 35,
        "evaluator": 2 * 120,
        "report": 240,
    }
    written = state["report"]
    assert (written.overall_score, written.area_scores) == (60, {"security": 60})
    assert (written.summary, written.strengths) == ("Good.", ["clear"])

    roles = [role for role, _ in llm.calls]
    assert roles == [
        "interviewer",
        "interviewer",
        "summarizer",
        "interviewer",
        "evaluator",
        "evaluator",
        "report",
    ]
    summarizer_prompt = llm.calls[2][1][1]["content"]
    assert "Question 0?" in summarizer_prompt and "Question 1?" not in summarizer_prompt
    last_interviewer = llm.calls[3][1][1]["content"]
    assert "Topic 0: explained it." in last_interviewer  # sees the summary
    assert "Questions left in the interview: 0" in last_interviewer


async def test_an_empty_follow_up_moves_on(deps):
    llm = FakeLLM(["ACTION: follow_up\n", "  "], ["ACTION: end"])
    graph = build_interview_graph(deps(llm), InMemorySaver())
    cfg = {"configurable": {"thread_id": "interview-2"}}
    await step(graph, cfg, None)
    assert "Question 1?" in await step(graph, cfg, "An answer.")


async def test_interview_resumes_from_postgres_checkpoints(deps, database_url):
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from agents.rag.storage import db

    thread = str(uuid.uuid4())
    cfg = {"configurable": {"thread_id": thread}}
    llm = FakeLLM(["ACTION: end"])

    conn = await db.connect(database_url)
    saver = AsyncPostgresSaver(conn, serde=checkpoint_serde())
    await saver.setup()
    try:
        await step(build_interview_graph(deps(llm), saver), cfg, None)
    finally:
        await conn.close()

    conn = await db.connect(database_url)  # as after a restart
    saver = AsyncPostgresSaver(conn, serde=checkpoint_serde())
    try:
        graph = build_interview_graph(deps(llm), saver)
        assert await step(graph, cfg, "Done.") in CONFIG.messages.closing
        values = (await graph.aget_state(cfg)).values
        assert len(values["evaluations"]) == 1
        assert values["report"].overall_score == 60
    finally:
        await saver.adelete_thread(thread)
        await conn.close()


def test_checkpoint_serde_loads_the_state_classes_without_warnings(caplog):
    serde = checkpoint_serde()
    evaluation = evaluator.Evaluation(
        seq=2,
        overall_score=50,
        scores={"depth": 50},
        signal="next_topic",
        notes="n",
        rubric_version="2",
        model="big",
    )
    written = report.Report(
        overall_score=50,
        area_scores={"security": 50},
        summary="s",
        strengths=["a"],
        suggestions=[
            report.Suggestion(
                seq=1,
                area="security",
                title="t",
                detail="d",
                file_path="app/f0.py",
                line_start=1,
                line_end=2,
                priority="high",
            )
        ],
        model="big",
    )
    state = {"plan": PLAN, "evaluations": [evaluation], "report": written}
    with caplog.at_level("WARNING"):
        assert serde.loads_typed(serde.dumps_typed(state)) == state
    assert "unregistered" not in caplog.text
