"""Dev script: a text interview in the terminal about a local repo folder.

Start Postgres and the gateway first (from the repo root, then from ai/):
    docker compose -f infra/compose.yaml --env-file .env up -d
    uv run --env-file ../.env uvicorn gateway.server:app
Then, from ai/:
    uv run --env-file ../.env python agents/scripts/interview_local.py <repo folder>

Runs the ingest graph first (cached per commit), then the interview. Each answer is
one line; an empty line counts as "no answer". Stop with Ctrl+C at any time and run
again with the printed --thread to carry on from the last checkpoint (D82, D98).
"""

import argparse
import asyncio
import json
import logging
import uuid
from pathlib import Path

from analyze_local import head_sha
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command

from agents.graph.ingest import IngestDeps, build_ingest_graph
from agents.graph.interview import (
    InterviewDeps,
    build_interview_graph,
    checkpoint_serde,
)
from agents.interview.config import load_interview_config
from agents.platform.llm import ChatClient
from agents.platform.prompts import LEVELS, Prompts, load_rubric
from agents.rag.config import gateway_url, load_rag_config, vector_database_url
from agents.rag.embedding.client import EmbedClient
from agents.rag.storage import db
from common.logs import new_request_id, request_id, setup_logging


async def main(args: argparse.Namespace, repo: Path, thread: str) -> None:
    setup_logging("agents")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    request_id.set(new_request_id())
    rag, config = load_rag_config(), load_interview_config()
    embedder = EmbedClient(gateway_url(), rag.embed.timeout_s)
    llm = ChatClient(gateway_url(), config.planner.chat_timeout_s)
    conn = await db.connect(vector_database_url())
    saver_conn = await db.connect(vector_database_url())
    try:
        await db.migrate(conn)
        saver = AsyncPostgresSaver(saver_conn, serde=checkpoint_serde())
        await saver.setup()  # D99
        url = args.url or repo.as_uri()
        repo_state = await build_ingest_graph(
            IngestDeps(rag, embedder, llm, conn)
        ).ainvoke(
            {
                # Stands in for the repos.id the backend will send (D71).
                "repo_id": str(uuid.uuid5(uuid.NAMESPACE_URL, url)),
                "repo_url": url,
                "commit_sha": args.sha or head_sha(repo),
                "repo_path": str(repo),
            }
        )
        deps = InterviewDeps(rag, config, Prompts(), load_rubric(), embedder, llm, conn)
        graph = build_interview_graph(deps, saver)
        cfg = {"configurable": {"thread_id": thread}}
        print(f"Interview {thread} (pass --thread {thread} to resume)\n")

        paused = await graph.aget_state(cfg)
        if not paused.values:  # a new interview
            inp: object = repo_state | {
                "difficulty": args.difficulty,
                "areas": args.areas,
                "max_questions": args.max_questions,
            }
        elif paused.next == ("wait",):  # waiting for an answer
            print(f"Interviewer: {paused.values['transcript'][-1]['text']}\n")
            inp = Command(resume=await asyncio.to_thread(input, "You: "))
        else:  # stopped inside a node: run it again; done: nothing to run
            inp = None

        while True:
            print("Interviewer: ", end="", flush=True)
            async for chunk in graph.astream(inp, cfg, stream_mode="custom"):
                print(chunk["text"], end="", flush=True)
            print("\n")
            if not (await graph.aget_state(cfg)).next:
                break
            inp = Command(resume=await asyncio.to_thread(input, "You: "))
            print()

        state = (await graph.aget_state(cfg)).values
    finally:
        await saver_conn.close()
        await conn.close()
        await embedder.aclose()
        await llm.aclose()

    for e in state["evaluations"]:
        print(f"Answer {e.seq}: {e.overall_score} {e.scores} ({e.signal})\n  {e.notes}")
    if report := state.get("report"):  # absent for interviews finished before it
        print(f"\nReport: {report.overall_score}/100 {report.area_scores}\n")
        print(report.summary, "\n\nStrengths:")
        for s in report.strengths:
            print(f"  - {s}")
        print("\nSuggestions:")
        for s in report.suggestions:
            at = f" ({s.file_path}:{s.line_start}-{s.line_end})" if s.file_path else ""
            print(f"  {s.seq}. [{s.priority}] {s.area}: {s.title}{at}\n     {s.detail}")
    tokens = state["tokens"]
    print(json.dumps({"tokens": tokens, "total": sum(tokens.values())}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo", type=Path)
    parser.add_argument("--url", help="repo URL (default: the folder's file:// URI)")
    parser.add_argument("--sha", help="commit SHA (default: the folder's git HEAD)")
    parser.add_argument("--difficulty", choices=LEVELS, default="mid")
    parser.add_argument(
        "--areas", nargs="+", default=["architecture", "security"], metavar="AREA"
    )
    parser.add_argument("--max-questions", type=int, help="topics, within the cap")
    parser.add_argument("--thread", help="interview id to resume (default: new)")
    args = parser.parse_args()
    # psycopg's async mode needs a selector loop (Windows defaults to Proactor).
    asyncio.run(
        main(args, args.repo.resolve(), args.thread or str(uuid.uuid4())),
        loop_factory=asyncio.SelectorEventLoop,
    )
