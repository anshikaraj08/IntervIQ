"""The interview graph's fakes, shared by its tests and the server's."""

import json
import re
import uuid

from agents.graph import ingest as ingest_graph
from agents.graph.interview import InterviewDeps
from agents.interview.config import load_interview_config
from agents.interview.plan import Plan, Snippet, Topic
from agents.interview.planner import plan_cache_key
from agents.platform.llm import ChatClient, Reply
from agents.platform.prompts import Prompts, load_rubric
from agents.rag.config import load_rag_config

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


def make_deps(monkeypatch, llm):
    """Interview deps on the fakes: the plan comes from FakeStore's cache."""
    monkeypatch.setattr(ingest_graph, "PgVectorStore", FakeStore)
    return InterviewDeps(load_rag_config(), CONFIG, Prompts(), RUBRIC, None, llm, None)
