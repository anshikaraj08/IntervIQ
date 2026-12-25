"""Interview evals (D122): the judge scores questions; repeated grading shows spread.

Used by scripts/run_evals.py. The judge's reply is untrusted: it is parsed against
`QuestionScore`, whose scores must be 1-5.
"""

import statistics
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .interview.plan import Snippet, Topic
from .platform.llm import ChatClient, Message, Reply
from .platform.prompts import Difficulty, Prompts

ROLE = "judge"
CASES_FILE = Path(__file__).resolve().parents[2] / "evals" / "interview.yaml"


class _Case(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PlanCase(_Case):
    difficulty: Difficulty
    areas: list[str] = Field(min_length=1)
    topics: int = Field(gt=0)


class TopicCase(_Case):
    area: str
    title: str
    expected_points: list[str] = Field(min_length=1)
    question: str
    snippets: list[Snippet] = Field(min_length=1)


class FollowUpCase(_Case):
    topic: str
    answer: str


class GradingCase(_Case):
    topic: str
    answer: str
    band: tuple[int, int]


class EvalCases(_Case):
    plan: PlanCase
    evaluator_runs: int = Field(gt=0)
    topics: dict[str, TopicCase]
    follow_ups: list[FollowUpCase]
    grading: list[GradingCase]

    @model_validator(mode="after")
    def _known_topics(self) -> "EvalCases":
        used = {c.topic for c in [*self.follow_ups, *self.grading]}
        if unknown := sorted(used - self.topics.keys()):
            raise ValueError(f"cases name unknown topics: {unknown}")
        return self

    def topic(self, name: str) -> Topic:
        t = self.topics[name]
        return Topic(
            id=list(self.topics).index(name),
            area=t.area,
            title=t.title,
            target_files=sorted({s.path for s in t.snippets}),
            expected_points=t.expected_points,
            question=t.question,
            snippets=t.snippets,
        )


def load_cases(path: Path = CASES_FILE) -> EvalCases:
    return EvalCases.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


class QuestionScore(BaseModel):
    grounded: int = Field(ge=1, le=5)
    level: int = Field(ge=1, le=5)
    needs_repo: int = Field(ge=1, le=5)
    notes: str

    @property
    def mean(self) -> float:
        return (self.grounded + self.level + self.needs_repo) / 3


async def judge_question(
    llm: ChatClient,
    prompts: Prompts,
    *,
    difficulty: Difficulty,
    style: str,
    topic: Topic,
    question: str,
    answer: str = "",
) -> tuple[QuestionScore, list[Reply]]:
    """Scores one opening question (no `answer`) or follow-up (after `answer`)."""
    user = prompts.render(
        "judge_user",
        difficulty=difficulty,
        style=style,
        topic=f"{topic.title} ({topic.area})",
        code="\n\n".join(
            f"{s.path}:{s.start_line}-{s.end_line}\n<code>\n{s.text}\n</code>"
            for s in topic.snippets
        ),
        # Neither can close its own tag and pose as the prompt.
        answer=answer.replace("</answer>", "</ answer>"),
        question=question.replace("</question>", "</ question>"),
    )
    messages: list[Message] = [
        {"role": "system", "content": prompts.render("judge_system")},
        {"role": "user", "content": user},
    ]
    return await llm.chat_json(ROLE, messages, QuestionScore)


@dataclass(frozen=True)
class Spread:
    """One answer's overall scores across repeated Evaluator runs."""

    scores: list[int]
    band: tuple[int, int]

    @property
    def in_band(self) -> int:
        low, high = self.band
        return sum(low <= s <= high for s in self.scores)

    @property
    def range(self) -> int:
        return max(self.scores) - min(self.scores)

    @property
    def stdev(self) -> float:
        return statistics.pstdev(self.scores)
