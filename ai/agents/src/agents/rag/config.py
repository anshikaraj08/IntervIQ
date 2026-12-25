import os
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

RAG_FILE_ENV = "AGENTS_RAG_FILE"
GATEWAY_URL_ENV = "GATEWAY_URL"
VECTOR_DB_URL_ENV = "VECTOR_DATABASE_URL"
_DEFAULT_RAG_FILE = Path(__file__).resolve().parents[3] / "rag.yaml"


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FileLimits(_Config):
    max_file_bytes: int = Field(gt=0)
    max_files: int = Field(gt=0)
    skip_dirs: frozenset[str]


class ChunkerLimits(_Config):
    max_lines: int = Field(gt=0)
    overlap_lines: int = Field(ge=0)
    max_chars: int = Field(gt=0)  # D129: stays under the gateway's embed limit

    @model_validator(mode="after")
    def _overlap_below_max(self) -> "ChunkerLimits":
        if self.overlap_lines >= self.max_lines:
            raise ValueError("overlap_lines must be less than max_lines")
        return self


class EmbedSettings(_Config):
    batch_size: int = Field(gt=0)
    timeout_s: float = Field(gt=0)


class PathWeight(_Config):
    pattern: str  # gitignore syntax
    weight: float = Field(gt=0)


class RetrieverSettings(_Config):
    top_k: int = Field(gt=0)
    candidates: int = Field(gt=0)  # results taken from each search before merging
    rrf_k: int = Field(gt=0)  # reciprocal rank fusion constant
    path_weights: tuple[PathWeight, ...] = ()  # D57: first matching pattern wins


class AnalyzerSettings(_Config):
    max_modules: int = Field(gt=0)
    max_digest_chars: int = Field(gt=0)  # per module, sent in each map call
    readme_chars: int = Field(ge=0)  # README text given to the reduce call
    chat_timeout_s: float = Field(gt=0)  # includes waiting on the gateway's budget


class RagConfig(_Config):
    files: FileLimits
    chunker: ChunkerLimits
    embed: EmbedSettings
    retriever: RetrieverSettings
    analyzer: AnalyzerSettings


def load_rag_config(path: Path | None = None) -> RagConfig:
    path = path or Path(os.environ.get(RAG_FILE_ENV, _DEFAULT_RAG_FILE))
    return RagConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def gateway_url() -> str:
    """The Model Gateway's base URL, from $GATEWAY_URL."""
    return required_env(GATEWAY_URL_ENV)


def vector_database_url() -> str:
    """The vector database's URL (D58). It holds a password: never log it."""
    return required_env(VECTOR_DB_URL_ENV)


def required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not set (see .env.example)")
    return value
