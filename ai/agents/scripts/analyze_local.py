"""Dev script: run the ingest graph (ingest, then Analyzer) on a local repo folder.

Start Postgres and the gateway first (from the repo root, then from ai/):
    docker compose -f infra/compose.yaml --env-file .env up -d
    uv run --env-file ../.env uvicorn gateway.server:app
Then, from ai/:
    uv run --env-file ../.env python agents/scripts/analyze_local.py <repo folder>

Makes real Groq calls the first time for each commit; later runs use the cache.
"""

import argparse
import asyncio
import logging
import subprocess
import uuid
from pathlib import Path

from agents.graph.ingest import IngestDeps, build_ingest_graph
from agents.platform.llm import ChatClient
from agents.rag.config import gateway_url, load_rag_config, vector_database_url
from agents.rag.embedding.client import EmbedClient
from agents.rag.storage import db
from common.logs import new_request_id, request_id, setup_logging


def head_sha(repo: Path) -> str:
    # Reads the local dev checkout's HEAD; nothing in the repo is run.
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "rev-parse", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


async def main(repo: Path, url: str, sha: str) -> None:
    setup_logging("agents")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    request_id.set(new_request_id())
    config = load_rag_config()
    embedder = EmbedClient(gateway_url(), config.embed.timeout_s)
    llm = ChatClient(gateway_url(), config.analyzer.chat_timeout_s)
    conn = await db.connect(vector_database_url())
    try:
        await db.migrate(conn)
        graph = build_ingest_graph(IngestDeps(config, embedder, llm, conn))
        state = await graph.ainvoke(
            {
                # Stands in for the repos.id the backend will send (D71).
                "repo_id": str(uuid.uuid5(uuid.NAMESPACE_URL, url)),
                "repo_url": url,
                "commit_sha": sha,
                "repo_path": str(repo),
            }
        )
    finally:
        await conn.close()
        await embedder.aclose()
        await llm.aclose()
    print(state["profile"].model_dump_json(indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo", type=Path)
    parser.add_argument("--url", help="repo URL (default: the folder's file:// URI)")
    parser.add_argument("--sha", help="commit SHA (default: the folder's git HEAD)")
    args = parser.parse_args()
    repo = args.repo.resolve()
    # psycopg's async mode needs a selector loop (Windows defaults to Proactor).
    asyncio.run(
        main(repo, args.url or repo.as_uri(), args.sha or head_sha(repo)),
        loop_factory=asyncio.SelectorEventLoop,
    )
