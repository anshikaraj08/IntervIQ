"""Messages between Go and the agents service, exported to contracts/ (D77).

A stream entry carries one field, `data`, holding the JSON of one of these models.
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from ..ingest.profile import RepoProfile


class _Message(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class IngestJob(_Message):
    """Go → agents, on the ingest stream. The repo is already cloned (D8)."""

    job_id: UUID
    repo_id: UUID
    repo_url: str = Field(
        max_length=200,
        pattern=r"^https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9._-]+$",
    )
    commit_sha: str = Field(pattern=r"^[0-9a-f]{40}$")


class _Event(_Message):
    # Defaults are always present when sent, so the schema Go reads marks them required.
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    job_id: UUID
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class JobProgress(_Event):
    """Pub/sub only: lost if no one listens, which is fine for progress."""

    type: Literal["progress"] = "progress"
    stage: str
    detail: dict[str, Any] = {}


class JobSucceeded(_Event):
    type: Literal["succeeded"] = "succeeded"
    chunk_count: int
    profile: RepoProfile


class JobFailed(_Event):
    type: Literal["failed"] = "failed"
    error: str
    attempt: int
    dead: bool  # True once the job has moved to the dead-letter stream (D79)


JobEvent = Annotated[
    JobProgress | JobSucceeded | JobFailed, Field(discriminator="type")
]
job_event = TypeAdapter(JobEvent)
