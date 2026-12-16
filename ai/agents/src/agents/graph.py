"""Agent graphs. Part 1: ingest (Ingest → Analyzer). Part 2: the interview.

A repo commit's chunks live in the vector database, scoped by (repo_id, commit_sha)
(D58, D71). The ingest marker, the profile and plans are cached next to them (D56,
D69), so running a graph again on the same commit pays for nothing twice.

The interview pauses at `wait` for each answer (D98) and is resumed with
`Command(resume=answer)`; checkpoints make that survive a restart (D82). A node runs
again from the top when resumed, so only `wait` calls `interrupt()` and the nodes
that say something never pause. Text for the candidate goes out on the custom stream
as `{"text": ...}` pieces.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import UUID

import psycopg
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from .ingest.analyzer import analyze_repo
from .ingest.profile import RepoProfile
from .interview import evaluator, history, interviewer, report
from .interview.config import InterviewConfig
from .interview.plan import Plan, Topic
from .interview.planner import plan_cache_key, plan_interview
from .platform.llm import ChatClient, Reply
from .platform.progress import Progress, log_progress
from .platform.prompts import Prompts, Rubric
from .rag.config import RagConfig
from .rag.embedding.client import EmbedClient
from .rag.ingestion.pipeline import ingest_repo
from .rag.retrieval.retriever import Retriever
from .rag.storage.store import PgVectorStore
from .state import InterviewState, TurnKind, TurnRecord, add_tokens

INGESTED, PROFILE = "ingested", "profile"  # cache keys

# The classes the interview state checkpoints; pydantic rebuilds the models inside them.
CHECKPOINT_TYPES = (Plan, RepoProfile, evaluator.Evaluation, report.Report)


def checkpoint_serde() -> JsonPlusSerializer:
    """A checkpoint serializer that loads back only the interview's own classes."""
    return JsonPlusSerializer(allowed_msgpack_modules=CHECKPOINT_TYPES)


def _store(conn: psycopg.AsyncConnection, state: InterviewState) -> PgVectorStore:
    # UUID() rejects a repo_id that isn't one.
    return PgVectorStore(conn, UUID(state["repo_id"]), state["commit_sha"])


@dataclass
class IngestDeps:
    config: RagConfig
    embedder: EmbedClient
    llm: ChatClient
    conn: psycopg.AsyncConnection
    progress: Progress = field(default=log_progress)


def build_ingest_graph(deps: IngestDeps) -> CompiledStateGraph:
    async def ingest(state: InterviewState) -> InterviewState:
        store = _store(deps.conn, state)
        if (done := await store.get_cached(INGESTED)) is not None:
            await deps.progress("ingest_cached", {"chunks": int(done)})
            return {"chunk_count": int(done)}
        await store.clear()  # no marker: rows left by an ingest that died part way
        await deps.progress("ingest_started", {})
        count = await ingest_repo(
            Path(state["repo_path"]), deps.config, store, deps.embedder
        )
        await store.set_cached(INGESTED, str(count))  # last, so it means "complete"
        await deps.progress("ingest_done", {"chunks": count})
        return {"chunk_count": count}

    async def analyze(state: InterviewState) -> InterviewState:
        store = _store(deps.conn, state)
        if (cached := await store.get_cached(PROFILE)) is not None:
            await deps.progress("analyze_cached", {})
            return {"profile": RepoProfile.model_validate_json(cached)}
        profile, _ = await analyze_repo(
            store, deps.llm, deps.config.analyzer, deps.progress
        )
        await store.set_cached(PROFILE, profile.model_dump_json())
        return {"profile": profile}

    graph = StateGraph(InterviewState)
    graph.add_node("ingest", ingest)
    graph.add_node("analyze", analyze)
    graph.add_edge(START, "ingest")
    graph.add_edge("ingest", "analyze")
    graph.add_edge("analyze", END)
    return graph.compile()


@dataclass
class InterviewDeps:
    rag: RagConfig
    config: InterviewConfig
    prompts: Prompts
    rubric: Rubric
    embedder: EmbedClient
    llm: ChatClient
    conn: psycopg.AsyncConnection
    progress: Progress = field(default=log_progress)


def build_interview_graph(
    deps: InterviewDeps, checkpointer: BaseCheckpointSaver
) -> CompiledStateGraph:
    """Plan → greet → (wait → respond → follow-up | next topic)* → close → evaluate
    → report.

    The caller sets repo_id, commit_sha, profile, difficulty, areas and optionally
    max_questions, and uses the interview's id as the checkpoint thread_id.
    """
    say = deps.config.messages.say

    async def plan(state: InterviewState) -> InterviewState:
        store = _store(deps.conn, state)
        areas = deps.config.check_areas(state["areas"])
        topics = deps.config.topic_count(state.get("max_questions"))
        key = plan_cache_key(state["difficulty"], areas, topics)
        used = 0
        if (cached := await store.get_cached(key)) is not None:
            await deps.progress("plan_cached", {})
            interview_plan = Plan.model_validate_json(cached)
        else:
            interview_plan, used = await plan_interview(
                retriever=Retriever(store, deps.embedder, deps.rag.retriever),
                llm=deps.llm,
                prompts=deps.prompts,
                config=deps.config,
                profile=state["profile"],
                difficulty=state["difficulty"],
                areas=areas,
                topics=topics,
                progress=deps.progress,
            )
            if not interview_plan.topics:
                raise ValueError("the planner found no code to ask about")
            await store.set_cached(key, interview_plan.model_dump_json())
        return {
            "plan": interview_plan,
            "topic_index": 0,
            "follow_ups": 0,
            "summary": "",
            "tokens": {"planner": used},
        }

    def greet(state: InterviewState) -> InterviewState:
        topic = _topic(state)
        text = say("greeting", title=topic.title, question=topic.question)
        return {"transcript": [_said(state, topic.id, "question", text)]}

    def wait(state: InterviewState) -> InterviewState:
        # Pauses here; the value is what the candidate is answering.
        answer = str(interrupt(state["transcript"][-1]["text"])).strip()
        text = answer or "(no answer)"
        turn = _turn(state, _topic(state).id, "candidate", "answer", text)
        return {"transcript": [turn]}

    async def respond(state: InterviewState) -> InterviewState:
        topic = _topic(state)
        *before, answer = _turns_of(state, topic.id)
        turn = await interviewer.respond(
            deps.llm,
            deps.prompts,
            difficulty=state["difficulty"],
            style=deps.config.question_style[state["difficulty"]],
            topic=topic,
            summary=state["summary"],
            recent=[(t["speaker"], t["text"]) for t in before],
            follow_ups_left=deps.config.caps.follow_ups.default - state["follow_ups"],
            questions_left=len(state["plan"].topics) - state["topic_index"] - 1,
            answer=answer["text"],
        )
        write = get_stream_writer()
        parts = []
        async for piece in turn.text:
            write({"text": piece})
            parts.append(piece)
        out: InterviewState = {
            "action": turn.action,
            "tokens": {interviewer.ROLE: _tokens(turn.reply)},
        }
        if turn.action == "follow_up":
            if text := "".join(parts).strip():
                out["transcript"] = [
                    _turn(state, topic.id, "interviewer", "follow_up", text)
                ]
                out["follow_ups"] = state["follow_ups"] + 1
            else:  # a follow-up with nothing in it
                out["action"] = "next_topic"
        return out

    async def next_topic(state: InterviewState) -> InterviewState:
        done, i = _topic(state), state["topic_index"] + 1
        topic = state["plan"].topics[i]
        text = say("next_topic", title=topic.title, question=topic.question)
        said = _said(state, topic.id, "question", text)  # sent before the summary call
        summary, used = await history.fold_topic(
            deps.llm,
            deps.prompts,
            summary=state["summary"],
            topic=done,
            turns=_history(_turns_of(state, done.id)),
        )
        return {
            "transcript": [said],
            "topic_index": i,
            "follow_ups": 0,
            "summary": summary,
            "tokens": {history.ROLE: used},
        }

    def close(state: InterviewState) -> InterviewState:
        return {"transcript": [_said(state, None, "closing", say("closing"))]}

    async def evaluate(state: InterviewState) -> InterviewState:
        evaluations, used = [], 0
        for topic in state["plan"].topics:
            graded, n = await evaluator.evaluate_topic(
                deps.llm,
                deps.prompts,
                deps.rubric,
                difficulty=state["difficulty"],
                topic=topic,
                turns=_history(_turns_of(state, topic.id)),
            )
            evaluations += graded
            used += n
        return {"evaluations": evaluations, "tokens": {evaluator.ROLE: used}}

    async def write_report(state: InterviewState) -> InterviewState:
        written, used = await report.write_report(
            deps.llm,
            deps.prompts,
            deps.config.report,
            difficulty=state["difficulty"],
            plan=state["plan"],
            evaluations=state["evaluations"],
            topic_of={t["seq"]: t["topic_id"] for t in state["transcript"]},
        )
        tokens = add_tokens(state.get("tokens", {}), {report.ROLE: used})
        await deps.progress(
            "interview_done",
            {
                "answers": len(state["evaluations"]),
                "score": written.overall_score,
                "tokens": tokens,
                "total": sum(tokens.values()),
            },
        )
        return {"report": written, "tokens": {report.ROLE: used}}

    def route(state: InterviewState) -> Literal["wait", "next_topic", "close"]:
        return {"follow_up": "wait", "next_topic": "next_topic", "end": "close"}[
            state["action"]
        ]

    graph = StateGraph(InterviewState)
    for name, node in [
        ("plan", plan),
        ("greet", greet),
        ("wait", wait),
        ("respond", respond),
        ("next_topic", next_topic),
        ("close", close),
        ("evaluate", evaluate),
        ("report", write_report),
    ]:
        graph.add_node(name, node)
    graph.add_edge(START, "plan")
    graph.add_edge("plan", "greet")
    graph.add_edge("greet", "wait")
    graph.add_edge("wait", "respond")
    graph.add_conditional_edges("respond", route)
    graph.add_edge("next_topic", "wait")
    graph.add_edge("close", "evaluate")
    graph.add_edge("evaluate", "report")
    graph.add_edge("report", END)
    return graph.compile(checkpointer=checkpointer)


def _topic(state: InterviewState) -> Topic:
    return state["plan"].topics[state["topic_index"]]


def _turns_of(state: InterviewState, topic_id: int) -> list[TurnRecord]:
    return [t for t in state["transcript"] if t["topic_id"] == topic_id]


def _history(turns: list[TurnRecord]) -> history.Turns:
    return [(t["seq"], t["speaker"], t["text"]) for t in turns]


def _turn(
    state: InterviewState,
    topic_id: int | None,
    speaker: interviewer.Speaker,
    kind: TurnKind,
    text: str,
) -> TurnRecord:
    seq = len(state.get("transcript", [])) + 1
    return {
        "seq": seq,
        "topic_id": topic_id,
        "speaker": speaker,
        "kind": kind,
        "text": text,
    }


def _said(
    state: InterviewState, topic_id: int | None, kind: TurnKind, text: str
) -> TurnRecord:
    """A fixed interviewer message: streamed whole, then recorded."""
    get_stream_writer()({"text": text})
    return _turn(state, topic_id, "interviewer", kind, text)


def _tokens(reply: Reply | None) -> int:
    return reply.prompt_tokens + reply.completion_tokens if reply else 0
