import json
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from interview_fakes import CONFIG, START, FakeLLM, make_deps
from langgraph.checkpoint.memory import InMemorySaver

from agents.graph.interview import build_interview_graph
from agents.ingest.profile import RepoProfile
from agents.server import Interviews, create_app

PROFILE = RepoProfile(
    summary="A web app.",
    languages={"python": 2},
    architecture={"style": "layered", "components": [], "data_flow": "x"},
    modules=[],
    patterns=[],
    risks=[],
    key_files=[],
    file_count=2,
    chunk_count=4,
)


def start_body(interview_id, **overrides):
    return {
        "interview_id": str(interview_id),
        "repo_id": START["repo_id"],
        "commit_sha": START["commit_sha"],
        "difficulty": "mid",
        "areas": ["security"],
        "max_questions": 2,
    } | overrides


def sse(response):
    """[(event, data)] from an SSE body."""
    out = []
    for block in response.text.strip().split("\n\n"):
        event, data = block.split("\n")
        out.append((event.removeprefix("event: "), json.loads(data[6:])))
    return out


@pytest.fixture
def service(monkeypatch):
    llm = FakeLLM()
    finished = []
    profiles = {(START["repo_id"], START["commit_sha"]): PROFILE}

    async def profile_of(repo_id, commit_sha):
        return profiles.get((str(repo_id), commit_sha))

    async def finish(interview_id):
        finished.append(interview_id)

    graph = build_interview_graph(make_deps(monkeypatch, llm), InMemorySaver())
    interviews = Interviews(graph, CONFIG, profile_of, finish)

    @asynccontextmanager
    async def open_interviews():
        yield interviews

    with TestClient(create_app(open_interviews)) as client:
        yield client, llm, interviews, finished


def test_interview_runs_over_http_and_hands_off_the_report(service):
    client, llm, interviews, finished = service
    llm.streams += [["ACTION: follow_up\n", "Why?"], ["ACTION: next_topic"]]
    llm.streams += [["ACTION: end"]]
    interview_id = uuid4()

    events = sse(client.post("/interviews", json=start_body(interview_id)))
    assert events[-1] == ("done", {"ended": False})
    assert "Question 0?" in "".join(d["text"] for e, d in events if e == "delta")

    turn = f"/interviews/{interview_id}/turns"
    events = sse(client.post(turn, json={"answer": "It checks paths."}))
    assert events == [("delta", {"text": "Why?"}), ("done", {"ended": False})]
    assert sse(client.post(turn, json={"answer": "Symlinks."}))[-1][1] == {
        "ended": False
    }
    events = sse(client.post(turn, json={"answer": "Done."}))
    assert events[0][1]["text"] in CONFIG.messages.closing
    assert events[-1] == ("done", {"ended": True})
    assert finished == [interview_id]

    report = client.get(f"/interviews/{interview_id}/report")
    assert report.status_code == 409  # the finisher hasn't run
    assert client.post(turn, json={"answer": "More."}).status_code == 409

    # What the finisher does: resume from the checkpoint.
    client.portal.call(
        interviews.graph.ainvoke,
        None,
        {"configurable": {"thread_id": str(interview_id)}},
    )
    report = client.get(f"/interviews/{interview_id}/report")
    assert report.status_code == 200
    assert report.json()["overall_score"] == 60


@pytest.mark.parametrize(
    ("overrides", "status"),
    [
        ({"areas": ["nope"]}, 422),
        ({"max_questions": 99}, 422),
        ({"commit_sha": "main"}, 422),
        ({"commit_sha": "b" * 40}, 409),  # not ingested
    ],
)
def test_bad_start_is_refused(service, overrides, status):
    client, *_ = service
    response = client.post("/interviews", json=start_body(uuid4(), **overrides))
    assert response.status_code == status
    assert response.json()["error"]["request_id"]


def test_an_interview_starts_once(service):
    client, llm, *_ = service
    interview_id = uuid4()
    client.post("/interviews", json=start_body(interview_id))
    assert client.post("/interviews", json=start_body(interview_id)).status_code == 409


def test_bad_turns_are_refused(service):
    client, *_ = service
    turn = f"/interviews/{uuid4()}/turns"
    assert client.post(turn, json={"answer": "x"}).status_code == 404
    long = "x" * (CONFIG.max_answer_chars + 1)
    assert client.post(turn, json={"answer": long}).status_code == 413
    assert client.get(f"/interviews/{uuid4()}/report").status_code == 404


def test_a_failed_run_can_be_retried(service):
    client, llm, *_ = service
    interview_id = uuid4()
    client.post("/interviews", json=start_body(interview_id))
    turn = f"/interviews/{interview_id}/turns"

    events = sse(client.post(turn, json={"answer": "An answer."}))  # no stream left
    assert events == [("error", events[0][1])]
    assert events[0][1]["error"]["code"] == "internal"
    assert client.post(turn, json={"answer": "Again."}).status_code == 409

    llm.streams.append(["ACTION: follow_up\n", "Why?"])
    events = sse(client.post(f"/interviews/{interview_id}/retry"))
    assert events == [("delta", {"text": "Why?"}), ("done", {"ended": False})]


def test_retry_after_the_end_queues_the_report(service):
    client, llm, _, finished = service
    llm.streams += [["ACTION: end"]]
    interview_id = uuid4()
    client.post("/interviews", json=start_body(interview_id))
    client.post(f"/interviews/{interview_id}/turns", json={"answer": "Done."})

    response = client.post(f"/interviews/{interview_id}/retry")
    assert response.status_code == 202
    assert finished == [interview_id, interview_id]
