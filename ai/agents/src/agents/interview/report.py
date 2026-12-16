"""Report agent (AI Phase 5): scores in code, the writing by one model call.

Area and overall scores are means of the Evaluator's grades (D109), so they can't
disagree with them. The model writes the summary, strengths and suggestions. Its output
is untrusted: a suggestion names a snippet the interview showed by id, and its file and
lines are kept only if they fall inside that snippet (D110).
"""

from statistics import mean
from typing import Literal

from pydantic import BaseModel, create_model

from ..platform.llm import ChatClient, Message
from ..platform.prompts import Difficulty, Prompts
from .config import ReportSettings
from .evaluator import Evaluation
from .plan import Plan, Snippet

ROLE = "report"
Priority = Literal["high", "medium", "low"]
_RANK = {"high": 0, "medium": 1, "low": 2}


class Suggestion(BaseModel):
    """Matches the `report_suggestions` columns."""

    seq: int
    area: str
    title: str
    detail: str
    file_path: str | None
    line_start: int | None
    line_end: int | None
    priority: Priority


class Report(BaseModel):
    """Matches the `reports` columns, with its suggestions."""

    overall_score: int
    area_scores: dict[str, int]
    summary: str
    strengths: list[str]
    suggestions: list[Suggestion]
    model: str


def score(
    plan: Plan, evaluations: list[Evaluation], topic_of: dict[int, int]
) -> tuple[int, dict[str, int]]:
    """The overall score and one per area: means of the grades (D109)."""
    area_of = {t.id: t.area for t in plan.topics}
    by_area: dict[str, list[int]] = {}
    for e in evaluations:
        if (area := area_of.get(topic_of.get(e.seq, -1))) is not None:
            by_area.setdefault(area, []).append(e.overall_score)
    overall = round(mean(e.overall_score for e in evaluations)) if evaluations else 0
    return overall, {a: round(mean(s)) for a, s in by_area.items()}


async def write_report(
    llm: ChatClient,
    prompts: Prompts,
    settings: ReportSettings,
    *,
    difficulty: Difficulty,
    plan: Plan,
    evaluations: list[Evaluation],
    topic_of: dict[int, int],
) -> tuple[Report, int]:
    """The report, and the tokens it took. `topic_of` maps answer seq to topic id."""
    overall, area_scores = score(plan, evaluations, topic_of)
    snippets: dict[str, Snippet] = {}
    blocks = []
    for topic in plan.topics:
        code = []
        for s in topic.snippets:
            sid = f"S{len(snippets) + 1}"
            snippets[sid] = s
            code.append(f"[{sid}] {s.path}:{s.start_line}-{s.end_line}\n{_numbered(s)}")
        grades = [
            f"- answer {e.seq}: {e.overall_score}/100. {e.notes}"
            for e in evaluations
            if topic_of.get(e.seq) == topic.id
        ]
        blocks.append(
            f"Topic: {topic.title} ({topic.area})\nCode:\n"
            + "\n\n".join(code)
            + "\nGrades:\n"
            + ("\n".join(grades) or "- not graded")
        )
    user = prompts.render(
        "report_user",
        difficulty=difficulty,
        scores=f"overall {overall}/100; "
        + ", ".join(f"{a} {s}/100" for a, s in area_scores.items()),
        topics="\n\n".join(blocks),
        max_strengths=settings.max_strengths,
        max_suggestions=settings.max_suggestions,
    )
    messages: list[Message] = [
        {"role": "system", "content": prompts.render("report_system")},
        {"role": "user", "content": user},
    ]
    draft, replies = await llm.chat_json(ROLE, messages, _draft_schema(plan.areas))

    drafts = sorted(draft.suggestions, key=lambda s: _RANK[s.priority])  # type: ignore[attr-defined]
    suggestions = [
        Suggestion(
            seq=i,
            area=s.area,
            title=s.title.strip(),
            detail=s.detail.strip(),
            priority=s.priority,
            **_place(snippets.get((s.snippet_id or "").strip()), s),
        )
        for i, s in enumerate(drafts[: settings.max_suggestions], 1)
    ]
    report = Report(
        overall_score=overall,
        area_scores=area_scores,
        summary=draft.summary.strip(),  # type: ignore[attr-defined]
        strengths=[
            s.strip()
            for s in draft.strengths[: settings.max_strengths]  # type: ignore[attr-defined]
            if s.strip()
        ],
        suggestions=suggestions,
        model=replies[-1].model,
    )
    return report, sum(r.prompt_tokens + r.completion_tokens for r in replies)


def _numbered(s: Snippet) -> str:
    lines = s.text.splitlines()
    body = "\n".join(f"{s.start_line + i} | {line}" for i, line in enumerate(lines))
    return f"<code>\n{body}\n</code>"


def _place(snippet: Snippet | None, draft: BaseModel) -> dict[str, object]:
    """The file and lines, if inside the cited snippet (D110); else no reference."""
    none = {"file_path": None, "line_start": None, "line_end": None}
    if snippet is None:
        return none
    start, end = draft.line_start, draft.line_end  # type: ignore[attr-defined]
    if start is None and end is None:  # the whole snippet
        start, end = snippet.start_line, snippet.end_line
    elif start is None or end is None:
        start = end = start if end is None else end
    if not snippet.start_line <= start <= end <= snippet.end_line:
        return none
    return {"file_path": snippet.path, "line_start": start, "line_end": end}


def _draft_schema(areas: list[str]) -> type[BaseModel]:
    """`{summary, strengths: [str], suggestions: [{area, ..., snippet_id, lines}]}`."""
    suggestion = create_model(
        "SuggestionDraft",
        area=(Literal[tuple(areas)], ...),  # type: ignore[valid-type]
        title=(str, ...),
        detail=(str, ...),
        snippet_id=(str | None, ...),
        line_start=(int | None, ...),
        line_end=(int | None, ...),
        priority=(Priority, ...),
    )
    return create_model(  # type: ignore[call-overload]
        "ReportDraft",
        summary=(str, ...),
        strengths=(list[str], ...),
        suggestions=(list[suggestion], ...),  # type: ignore[valid-type]
    )
