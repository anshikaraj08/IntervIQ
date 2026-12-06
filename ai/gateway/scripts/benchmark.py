"""Model benchmark (task.md, AI Phase 1).

Runs every LLM role on every candidate model in models.yaml (each role's model and
fallback) against real code from this repo, then times the embedder. Makes real Groq
calls (roughly 25k tokens of the daily limit). Run from ai/:

    uv run --env-file ../.env python gateway/scripts/benchmark.py results.json
"""

import asyncio
import json
import sys
import time
from pathlib import Path

from pydantic import BaseModel, Field

from gateway.adapters.embed import Embedder
from gateway.adapters.llm import Completion, GroqAdapter
from gateway.core import Gateway
from gateway.registry import Registry, load_registry

AI_DIR = Path(__file__).resolve().parents[2]
CODE = (AI_DIR / "gateway/src/gateway/budget.py").read_text(encoding="utf-8")
CONTEXT = f"Code from the candidate's repo (budget.py):\n```python\n{CODE}\n```"
QUESTION = (
    "Why does acquire() keep holding the lock while it sleeps, and what does that "
    "mean for the callers waiting behind it?"
)
ANSWER = (
    "Holding the lock keeps callers in order, so a big request can't be starved by "
    "small ones. The downside is that everyone behind it waits too, even small "
    "requests that would already fit."
)
# Pause between calls so the token budget's waits don't count as model latency.
PAUSE_S = 30


class Question(BaseModel):
    topic: str
    question: str


class Plan(BaseModel):
    questions: list[Question] = Field(min_length=3, max_length=5)


class Score(BaseModel):
    score: int = Field(ge=1, le=5)
    strengths: list[str]
    gaps: list[str]


def tasks(gateway: Gateway):
    """One realistic call per role: (role, coroutine returning a Completion)."""
    sample_score = '{"score": 4, "strengths": ["ordering"], "gaps": ["head-of-line"]}'

    async def planner() -> Completion:
        _, completion = await gateway.chat_json(
            "planner",
            [
                {"role": "system", "content": "You plan a technical interview."},
                {
                    "role": "user",
                    "content": f"{CONTEXT}\nPlan 4 questions that test whether the "
                    "candidate understands this code. Reply with JSON only.",
                },
            ],
            Plan,
        )
        return completion

    async def interviewer() -> Completion:
        return await gateway.chat(
            "interviewer",
            [
                {
                    "role": "system",
                    "content": "You are a technical interviewer. Ask exactly one "
                    "short follow-up question. Don't praise or give answers.\n"
                    + CONTEXT,
                },
                {"role": "assistant", "content": QUESTION},
                {"role": "user", "content": ANSWER},
            ],
        )

    async def evaluator() -> Completion:
        _, completion = await gateway.chat_json(
            "evaluator",
            [
                {"role": "system", "content": "You grade interview answers."},
                {
                    "role": "user",
                    "content": f"{CONTEXT}\nQuestion: {QUESTION}\nAnswer: {ANSWER}\n"
                    "Score it 1-5 and list strengths and gaps. Reply with JSON only.",
                },
            ],
            Score,
        )
        return completion

    async def report() -> Completion:
        return await gateway.chat(
            "report",
            [
                {
                    "role": "user",
                    "content": f"Question: {QUESTION}\nAnswer: {ANSWER}\n"
                    f"Score: {sample_score}\nWrite the candidate's interview "
                    "report in markdown, under 150 words.",
                },
            ],
        )

    return [
        ("planner", planner),
        ("interviewer", interviewer),
        ("evaluator", evaluator),
        ("report", report),
    ]


def on_model(registry: Registry, model: str) -> Registry:
    """The registry with every role on `model` and no fallback."""
    llm = {
        name: role.model_copy(update={"model": model, "fallback_model": None})
        for name, role in registry.llm.items()
    }
    return registry.model_copy(update={"llm": llm})


async def bench_llm(registry: Registry) -> list[dict]:
    candidates = dict.fromkeys(
        m for r in registry.llm.values() for m in (r.model, r.fallback_model) if m
    )
    adapter = GroqAdapter(registry.groq)
    results = []
    try:
        for model in candidates:
            gateway = Gateway(on_model(registry, model), llm=adapter)
            for role, call in tasks(gateway):
                start = time.perf_counter()
                try:
                    c = await call()
                    row = {
                        "seconds": round(time.perf_counter() - start, 2),
                        "prompt_tokens": c.prompt_tokens,
                        "completion_tokens": c.completion_tokens,
                        "text": c.text,
                    }
                except Exception as e:  # record the failure and keep going
                    row = {"error": f"{type(e).__name__}: {e}"}
                results.append({"model": model, "role": role, **row})
                print(model, role, {k: v for k, v in row.items() if k != "text"})
                await asyncio.sleep(PAUSE_S)
    finally:
        await adapter.aclose()
    return results


async def bench_embedder(registry: Registry) -> dict:
    lines = [
        line
        for path in sorted(AI_DIR.glob("*/src/**/*.py"))
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    chunks = ["\n".join(lines[i : i + 40]) for i in range(0, len(lines), 40)]
    embedder = Embedder(registry.embedder)
    start = time.perf_counter()
    await embedder.load()
    loaded = time.perf_counter()
    vectors = await embedder.embed(chunks)
    return {
        "load_seconds": round(loaded - start, 2),
        "chunks": len(chunks),
        "embed_seconds": round(time.perf_counter() - loaded, 2),
        "dimensions": vectors.shape[1],
    }


async def main(out: Path) -> None:
    registry = load_registry()
    embedder = await bench_embedder(registry)
    print("embedder", embedder)
    llm = await bench_llm(registry)
    out.write_text(json.dumps({"embedder": embedder, "llm": llm}, indent=2))


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1] if len(sys.argv) > 1 else "benchmark.json")))
