"""Model registry: loads models.yaml and maps each role to a provider and model."""

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

MODELS_FILE_ENV = "GATEWAY_MODELS_FILE"
_DEFAULT_MODELS_FILE = Path(__file__).resolve().parents[2] / "models.yaml"


class _Config(BaseModel):
    # Unknown keys are typos, not options: fail at startup instead of ignoring them.
    model_config = ConfigDict(extra="forbid", frozen=True)


class GroqSettings(_Config):
    timeout_s: float = Field(gt=0)
    max_retries: int = Field(ge=0)
    tokenizer: str
    daily_limit_cooldown_s: float = Field(gt=0)


class LLMRole(_Config):
    provider: Literal["groq"]
    model: str
    fallback_model: str | None = None
    api_key_env: str
    max_completion_tokens: int = Field(gt=0)
    reasoning_effort: Literal["low", "medium", "high"] | None = None


class EmbedderRole(_Config):
    provider: Literal["sentence-transformers"]
    model: str
    batch_size: int = Field(gt=0)


class Registry(_Config):
    groq: GroqSettings
    llm: dict[str, LLMRole]
    embedder: EmbedderRole

    def role(self, name: str) -> LLMRole:
        try:
            return self.llm[name]
        except KeyError:
            raise ValueError(f"unknown LLM role {name!r}") from None


def load_registry(path: Path | None = None) -> Registry:
    """Load and validate models.yaml. Fails fast if an API key env var is unset."""
    path = path or Path(os.environ.get(MODELS_FILE_ENV, _DEFAULT_MODELS_FILE))
    registry = Registry.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    missing = sorted(
        {
            r.api_key_env
            for r in registry.llm.values()
            if not os.environ.get(r.api_key_env)
        }
    )
    if missing:
        raise RuntimeError(f"API key env vars not set: {', '.join(missing)}")
    return registry
