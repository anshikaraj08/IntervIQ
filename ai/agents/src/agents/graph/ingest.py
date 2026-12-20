"""The ingest graph: Ingest → Analyzer.

A repo commit's chunks live in the vector database, scoped by (repo_id, commit_sha)
(D58, D71). The ingest marker, the profile and plans are cached next to them (D56,
D69), so running a graph again on the same commit pays for nothing twice.
"""

from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from ..ingest.analyzer import analyze_repo
from ..ingest.profile import RepoProfile
from ..platform.llm import ChatClient
from ..platform.progress import Progress, log_progress
from ..rag.config import RagConfig
from ..rag.embedding.client import EmbedClient
from ..rag.ingestion.pipeline import ingest_repo
from ..rag.storage.store import PgVectorStore
from .state import InterviewState

INGESTED, PROFILE = "ingested", "profile"  # cache keys


def store_for(conn: psycopg.AsyncConnection, state: InterviewState) -> PgVectorStore:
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
        store = store_for(deps.conn, state)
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
        store = store_for(deps.conn, state)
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
