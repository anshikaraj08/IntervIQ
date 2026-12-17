"""The state all agent graphs share: ingest fills the repo part, interviews the rest."""

import operator
from typing import Annotated, Literal, TypedDict
from uuid import UUID

import psycopg

from ..ingest.profile import RepoProfile
from ..interview.evaluator import Evaluation
from ..interview.interviewer import Action, Speaker
from ..interview.plan import Plan
from ..interview.report import Report
from ..platform.prompts import Difficulty
from ..rag.storage.store import PgVectorStore

TurnKind = Literal["question", "follow_up", "answer", "closing"]


class TurnRecord(TypedDict):
    """One turn, shaped like the `turns` table."""

    seq: int
    topic_id: int | None  # None for the closing message
    speaker: Speaker
    kind: TurnKind
    text: str


def add_tokens(a: dict[str, int], b: dict[str, int]) -> dict[str, int]:
    """Groq tokens per role, summed across nodes."""
    return {role: a.get(role, 0) + b.get(role, 0) for role in a.keys() | b.keys()}


class InterviewState(TypedDict, total=False):
    # Repo: set by the caller; the Go backend has already cloned it (D8).
    repo_id: str  # repos.id, a UUID owned by the backend (D71)
    repo_url: str
    commit_sha: str
    repo_path: str
    # Ingest graph (AI Phase 3).
    chunk_count: int
    profile: RepoProfile
    # Interview graph (AI Phase 4). The caller sets the interview's choices.
    difficulty: Difficulty  # D80
    areas: list[str]  # D89
    max_questions: int  # D91: optional, within interview.yaml's max
    plan: Plan
    topic_index: int  # the topic being asked about
    follow_ups: int  # follow-ups asked on it so far
    action: Action  # the Interviewer's last choice (D81)
    summary: str  # earlier topics (D95)
    report: Report  # AI Phase 5
    # Appended to by each node, so a node returns only what is new.
    transcript: Annotated[list[TurnRecord], operator.add]
    evaluations: Annotated[list[Evaluation], operator.add]
    tokens: Annotated[dict[str, int], add_tokens]


def store_for(conn: psycopg.AsyncConnection, state: InterviewState) -> PgVectorStore:
    """The vector store of the state's repo commit (D58, D71)."""
    # UUID() rejects a repo_id that isn't one.
    return PgVectorStore(conn, UUID(state["repo_id"]), state["commit_sha"])
