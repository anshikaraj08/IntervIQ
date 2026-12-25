"""Dev script: run every eval in one command (D122, D124). Spends ~35k Groq tokens.

Start Postgres and the gateway first, then from ai/:
    uv run --env-file ../.env python agents/scripts/run_evals.py <repo>
Cases are in agents/evals/ and assume <repo> is IntervIQ itself (`..`).
1. Retrieval: eval_retrieval.py's cases (local embedder only).
2. Questions: the Planner plans fresh, the Interviewer answers the follow-up cases,
   and the judge scores every question 1-5.
3. Grading: the Evaluator grades each recorded answer several times; each overall
   score should land in the case's band.
--reingest forces a fresh ingest of the repo, as in eval_retrieval.py.
"""

import argparse
import asyncio
import logging
import sys
import uuid
from collections import Counter
from pathlib import Path

from eval_retrieval import main as retrieval_eval

from agents.evals import Spread, judge_question, load_cases
from agents.graph.ingest import IngestDeps, build_ingest_graph
from agents.interview.config import load_interview_config
from agents.interview.evaluator import evaluate_topic
from agents.interview.interviewer import respond
from agents.interview.planner import plan_interview
from agents.platform.llm import ChatClient, Reply
from agents.platform.progress import log_progress
from agents.platform.prompts import Prompts, load_rubric
from agents.rag.config import gateway_url, load_rag_config, vector_database_url
from agents.rag.embedding.client import EmbedClient
from agents.rag.retrieval.retriever import Retriever
from agents.rag.storage import db
from agents.rag.storage.store import PgVectorStore
from common.logs import new_request_id, request_id, setup_logging

COMMIT = "eval"  # the store eval_retrieval.py ingests into, reused here


async def main(repo: Path, reingest: bool) -> None:
    print("== Retrieval")
    await retrieval_eval(repo, weights=True, reingest=reingest)

    setup_logging("agents")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    request_id.set(new_request_id())
    cases, config, prompts = load_cases(), load_interview_config(), Prompts()
    rag = load_rag_config()
    embedder = EmbedClient(gateway_url(), rag.embed.timeout_s)
    llm = ChatClient(gateway_url(), config.planner.chat_timeout_s)
    tokens: Counter[str] = Counter()

    def count(role: str, replies: list[Reply]) -> None:
        tokens[role] += sum(r.prompt_tokens + r.completion_tokens for r in replies)

    conn = await db.connect(vector_database_url())
    try:
        repo_id = str(uuid.uuid5(uuid.NAMESPACE_URL, repo.as_uri()))
        state = await build_ingest_graph(IngestDeps(rag, embedder, llm, conn)).ainvoke(
            {
                "repo_id": repo_id,
                "repo_url": repo.as_uri(),
                "commit_sha": COMMIT,
                "repo_path": str(repo),
            }
        )
        level = cases.plan.difficulty
        style = config.question_style[level]
        plan, used = await plan_interview(
            retriever=Retriever(
                PgVectorStore(conn, uuid.UUID(repo_id), COMMIT),
                embedder,
                rag.retriever,
            ),
            llm=llm,
            prompts=prompts,
            config=config,
            profile=state["profile"],
            difficulty=level,
            areas=cases.plan.areas,
            topics=cases.plan.topics,
            progress=log_progress,
        )
        tokens["planner"] += used

        print(
            f"\n== Questions ({level}; judge scores 1-5: grounded, level, needs_repo)"
        )
        means = []
        asked = [(t, t.question, "") for t in plan.topics]
        for case in cases.follow_ups:
            topic = cases.topic(case.topic)
            turn = await respond(
                llm,
                prompts,
                difficulty=level,
                style=style,
                topic=topic,
                summary="",
                recent=[("interviewer", topic.question)],
                follow_ups_left=1,
                questions_left=2,
                answer=case.answer,
            )
            text = "".join([chunk async for chunk in turn.text]).strip()
            count("interviewer", [turn.reply] if turn.reply else [])
            if turn.action != "follow_up" or not text:
                print(f"  -    follow-up skipped: the Interviewer chose {turn.action}")
                continue
            asked.append((topic, text, case.answer))
        for topic, question, answer in asked:
            score, replies = await judge_question(
                llm,
                prompts,
                difficulty=level,
                style=style,
                topic=topic,
                question=question,
                answer=answer,
            )
            count("judge", replies)
            means.append(score.mean)
            kind = "follow-up" if answer else "opening"
            print(
                f"  {score.mean:.1f}  {score.grounded} {score.level} "
                f"{score.needs_repo}  [{kind}, {topic.area}] {question}\n"
                f"       {score.notes}"
            )
        if means:
            print(f"  mean {sum(means) / len(means):.2f} over {len(means)} questions")

        runs = cases.evaluator_runs
        print(f"\n== Grading ({runs} runs per answer)")
        rubric, spreads = load_rubric(), []
        for case in cases.grading:
            topic = cases.topic(case.topic)
            turns = [(1, "interviewer", topic.question), (2, "candidate", case.answer)]
            scores = []
            for _ in range(runs):
                grades, used = await evaluate_topic(
                    llm, prompts, rubric, difficulty=level, topic=topic, turns=turns
                )
                tokens["evaluator"] += used
                scores += [g.overall_score for g in grades]
            if not scores:
                print(f"  -    no grades for: {case.answer[:60]}")
                continue
            spread = Spread(scores, case.band)
            spreads.append(spread)
            print(
                f"  {spread.in_band}/{len(scores)} in {list(case.band)}  "
                f"scores {scores}  range {spread.range}  ({case.answer[:50]}...)"
            )
        if spreads:
            hits = sum(s.in_band for s in spreads)
            total = sum(len(s.scores) for s in spreads)
            mean_sd = sum(s.stdev for s in spreads) / len(spreads)
            print(f"  in band {hits}/{total}, mean stdev {mean_sd:.1f}")
    finally:
        await conn.close()
        await embedder.aclose()
        await llm.aclose()
    print(f"\n== Tokens {dict(tokens)} total {sum(tokens.values())}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo", type=Path)
    parser.add_argument("--reingest", action="store_true")
    args = parser.parse_args()
    # Model replies can hold any character; Windows consoles default to cp1252.
    sys.stdout.reconfigure(encoding="utf-8")
    # psycopg's async mode needs a selector loop (Windows defaults to Proactor).
    asyncio.run(
        main(args.repo.resolve(), args.reingest),
        loop_factory=asyncio.SelectorEventLoop,
    )
