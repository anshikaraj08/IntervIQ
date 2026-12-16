"""Planner agent (D88, D90): plans the interview's topics, one call per chosen area.

Each area's queries (D89) retrieve its code; the call gets the repo profile and those
excerpts and returns that area's share of the topics, each with its opening question.
The model's output is untrusted: only excerpts it was given and their paths are kept.
"""

import json
import logging
from itertools import chain, zip_longest

from ..ingest.profile import RepoProfile
from ..platform.llm import ChatClient, Message, Reply
from ..platform.progress import Progress
from ..platform.prompts import Difficulty, Prompts
from ..rag.retrieval.retriever import Retriever
from .config import InterviewConfig, PlannerSettings
from .plan import Plan, PlanDraft, Snippet, Topic, TopicDraft

log = logging.getLogger(__name__)

ROLE = "planner"
MAX_SNIPPETS_PER_TOPIC = 2


def plan_cache_key(difficulty: Difficulty, areas: list[str], topics: int) -> str:
    """The cache key for a plan of this repo commit (D56, D69)."""
    return f"plan:{difficulty}:{'+'.join(areas)}:{topics}"


async def plan_interview(
    *,
    retriever: Retriever,
    llm: ChatClient,
    prompts: Prompts,
    config: InterviewConfig,
    profile: RepoProfile,
    difficulty: Difficulty,
    areas: list[str],
    topics: int,
    progress: Progress,
) -> tuple[Plan, int]:
    """The plan, and the Groq tokens it took."""
    areas = config.check_areas(areas)
    profile_text = _profile_text(profile)
    replies: list[Reply] = []
    kept: list[Topic] = []
    seen: set[frozenset[str]] = set()
    shares = split_topics(topics, len(areas))
    for i, (area, share) in enumerate(zip(areas, shares, strict=True)):
        if not share:
            continue
        await progress("plan_area", {"area": area, "n": i + 1, "of": len(areas)})
        snippets = await area_snippets(
            retriever, config.areas[area].queries, config.planner
        )
        if not snippets:
            log.warning("planner: no code found for area %s", area)
            continue
        user = prompts.render(
            "planner_user",
            difficulty=difficulty,
            style=config.question_style[difficulty],
            areas=f"{area}: {config.areas[area].description}",
            max_topics=share,
            profile=profile_text,
            code=_code_text(snippets),
        )
        messages: list[Message] = [
            {"role": "system", "content": prompts.render("planner_system")},
            {"role": "user", "content": user},
        ]
        draft, used = await llm.chat_json(ROLE, messages, PlanDraft)
        replies += used
        target = len(kept) + share
        for t in draft.topics:
            topic = _topic(t, area, snippets, len(kept))
            if topic and (files := frozenset(topic.target_files)) not in seen:
                seen.add(files)
                kept.append(topic)
                if len(kept) == target:
                    break

    tokens = sum(r.prompt_tokens + r.completion_tokens for r in replies)
    await progress("plan_done", {"topics": len(kept), "tokens": tokens})
    return Plan(difficulty=difficulty, areas=areas, topics=kept), tokens


def split_topics(total: int, parts: int) -> list[int]:
    """`total` topics shared across `parts` areas as evenly as possible."""
    base, extra = divmod(total, parts)
    return [base + (i < extra) for i in range(parts)]


async def area_snippets(
    retriever: Retriever, queries: tuple[str, ...], settings: PlannerSettings
) -> dict[str, Snippet]:
    """An area's excerpts by id (S1, S2, ...): each query's best hits, taken in turn."""
    results = [
        await retriever.search(q, top_k=settings.hits_per_query) for q in queries
    ]
    out: dict[str, Snippet] = {}
    seen: set[tuple[str, int]] = set()
    for hit in chain.from_iterable(zip_longest(*results)):
        if hit is None or (key := (hit.chunk.path, hit.chunk.start_line)) in seen:
            continue
        seen.add(key)
        c = hit.chunk
        out[f"S{len(out) + 1}"] = Snippet(
            path=c.path,
            start_line=c.start_line,
            end_line=c.end_line,
            text=c.text[: settings.max_snippet_chars],
        )
        if len(out) == settings.snippets_per_area:
            break
    return out


def _topic(
    t: TopicDraft, area: str, snippets: dict[str, Snippet], topic_id: int
) -> Topic | None:
    """The draft as a Topic, or None if it names no excerpt it was given."""
    ids = list(dict.fromkeys(i.strip() for i in t.snippet_ids if i.strip() in snippets))
    chosen = [snippets[i] for i in ids[:MAX_SNIPPETS_PER_TOPIC]]
    points = [p for p in t.expected_points if p.strip()]
    if not chosen or not points or not t.question.strip():
        log.warning("planner: dropped topic %r: no valid excerpts or question", t.title)
        return None
    given = {s.path for s in snippets.values()}
    files = [p for f in t.target_files if (p := _clean(f)) in given]
    return Topic(
        id=topic_id,
        area=area,  # the call was for this area, whatever the model wrote
        title=t.title.strip(),
        target_files=list(dict.fromkeys(files)) or [s.path for s in chosen],
        expected_points=points,
        question=t.question.strip(),
        snippets=chosen,
    )


def _clean(path: str) -> str:
    return path.strip().removeprefix("./").lstrip("/")


def _profile_text(profile: RepoProfile) -> str:
    """The parts of the profile a planner needs, as compact JSON."""
    return json.dumps(
        {
            "summary": profile.summary,
            "architecture": profile.architecture.model_dump(),
            "risks": [{"title": r.title, "files": r.files} for r in profile.risks],
            "key_files": [f.model_dump() for f in profile.key_files],
        },
        separators=(",", ":"),
    )


def _code_text(snippets: dict[str, Snippet]) -> str:
    return "\n\n".join(
        f"[{i}] {s.path}:{s.start_line}-{s.end_line}\n<code>\n{s.text}\n</code>"
        for i, s in snippets.items()
    )
