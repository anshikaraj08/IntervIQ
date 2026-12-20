"""Worker settings: tuning in jobs.yaml, locations in env (D78, D79, D100, D112)."""

import os
from pathlib import Path
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..rag.config import required_env

JOBS_FILE_ENV = "AGENTS_JOBS_FILE"
REDIS_URL_ENV = "REDIS_URL"
WORKSPACE_DIR_ENV = "WORKSPACE_DIR"
_DEFAULT_JOBS_FILE = Path(__file__).resolve().parents[3] / "jobs.yaml"


class JobsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    stream: str
    group: str
    results_stream: str
    dead_letter_stream: str
    events_channel: str  # template with {job_id}
    finish_stream: str
    interview_results_stream: str
    interview_events_channel: str  # template with {interview_id}
    stream_maxlen: int = Field(gt=0)
    block_ms: int = Field(gt=0)
    reclaim_idle_ms: int = Field(gt=0)
    max_deliveries: int = Field(gt=0)
    redis_timeout_s: float = Field(gt=0)

    @field_validator("events_channel")
    @classmethod
    def _has_job_id(cls, value: str) -> str:
        if "{job_id}" not in value:
            raise ValueError("events_channel must contain {job_id}")
        return value

    @field_validator("interview_events_channel")
    @classmethod
    def _has_interview_id(cls, value: str) -> str:
        if "{interview_id}" not in value:
            raise ValueError("interview_events_channel must contain {interview_id}")
        return value

    @model_validator(mode="after")
    def _timeout_outlasts_block(self) -> "JobsConfig":
        if self.block_ms / 1000 >= self.redis_timeout_s:
            raise ValueError("redis_timeout_s must be longer than block_ms")
        return self

    def channel(self, job_id: UUID) -> str:
        return self.events_channel.format(job_id=job_id)

    def interview_channel(self, interview_id: UUID) -> str:
        return self.interview_events_channel.format(interview_id=interview_id)


def load_jobs_config(path: Path | None = None) -> JobsConfig:
    path = path or Path(os.environ.get(JOBS_FILE_ENV, _DEFAULT_JOBS_FILE))
    return JobsConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def redis_url() -> str:
    """Valkey's URL (D76). It holds a password: never log it."""
    return required_env(REDIS_URL_ENV)


def workspace_dir() -> Path:
    """Where Go clones repos (D8); a clone is <dir>/<repo_id>/<commit_sha> (D100)."""
    return Path(required_env(WORKSPACE_DIR_ENV)).resolve()
