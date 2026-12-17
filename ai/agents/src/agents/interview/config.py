"""Interview settings (D91), areas (D89) and fixed texts (D96), from interview.yaml."""

import os
import random
from collections.abc import Callable, Sequence
from pathlib import Path
from string import Formatter
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..platform.prompts import LEVELS, Difficulty

INTERVIEW_FILE_ENV = "AGENTS_INTERVIEW_FILE"
_DEFAULT_FILE = Path(__file__).resolve().parents[3] / "interview.yaml"

MessageKind = Literal["greeting", "next_topic", "closing"]
# Each kind's placeholders: (required, allowed). An opener must carry its question.
_PLACEHOLDERS: dict[MessageKind, tuple[set[str], set[str]]] = {
    "greeting": ({"question"}, {"title", "question"}),
    "next_topic": ({"question"}, {"title", "question"}),
    "closing": (set(), set()),
}


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Cap(_Config):
    default: int = Field(ge=0)
    max: int = Field(ge=0)

    @model_validator(mode="after")
    def _default_within_max(self) -> "Cap":
        if self.default > self.max:
            raise ValueError("default must not exceed max")
        return self


class Caps(_Config):
    topics: Cap
    follow_ups: Cap  # per topic (D81)
    answer_chars: int = Field(gt=0)  # longest answer the API accepts


class PlannerSettings(_Config):
    snippets_per_area: int = Field(gt=0)
    hits_per_query: int = Field(gt=0)
    max_snippet_chars: int = Field(gt=0)
    chat_timeout_s: float = Field(gt=0)


class ReportSettings(_Config):
    max_strengths: int = Field(gt=0)
    max_suggestions: int = Field(gt=0)


class Area(_Config):
    description: str
    queries: tuple[str, ...] = Field(min_length=1)


class Messages(_Config):
    """Fixed texts said without a model call (D96), a few wordings each (D97)."""

    greeting: tuple[str, ...] = Field(min_length=1)
    next_topic: tuple[str, ...] = Field(min_length=1)
    closing: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_placeholders(self) -> "Messages":
        for kind, (required, allowed) in _PLACEHOLDERS.items():
            for text in getattr(self, kind):
                fields = {f for _, f, _, _ in Formatter().parse(text) if f is not None}
                if not required <= fields <= allowed:
                    raise ValueError(
                        f"messages.{kind}: {text[:40]!r}... must use {sorted(required)}"
                        f" and only {sorted(allowed)}"
                    )
        return self

    def say(
        self,
        kind: MessageKind,
        pick: Callable[[Sequence[str]], str] = random.choice,
        **values: str,
    ) -> str:
        """One wording of `kind`, filled in. Values go in as plain text (D84)."""
        return pick(getattr(self, kind)).format(**values)


class InterviewConfig(_Config):
    caps: Caps
    question_style: dict[Difficulty, str]  # D104
    planner: PlannerSettings
    report: ReportSettings
    areas: dict[str, Area] = Field(min_length=1)
    messages: Messages

    @field_validator("question_style")
    @classmethod
    def _every_level(cls, style: dict[str, str]) -> dict[str, str]:
        if missing := [lv for lv in LEVELS if not style.get(lv, "").strip()]:
            raise ValueError(f"question_style: missing levels {missing}")
        return style

    def topic_count(self, max_questions: int | None = None) -> int:
        """The caller's max_questions, or the default; within 1..max (D91)."""
        n = self.caps.topics.default if max_questions is None else max_questions
        if not 1 <= n <= self.caps.topics.max:
            raise ValueError(f"max_questions must be 1..{self.caps.topics.max}")
        return n

    def check_areas(self, areas: list[str]) -> list[str]:
        """The chosen areas in order, without repeats; unknown names are refused."""
        if unknown := sorted(set(areas) - self.areas.keys()):
            raise ValueError(f"unknown areas {unknown}")
        if not areas:
            raise ValueError("choose at least one area")
        return list(dict.fromkeys(areas))


def load_interview_config(path: Path | None = None) -> InterviewConfig:
    path = path or Path(os.environ.get(INTERVIEW_FILE_ENV, _DEFAULT_FILE))
    return InterviewConfig.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )
