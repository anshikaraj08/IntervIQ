"""Dev script: measure retrieval ranking on the cases in agents/evals/retrieval.yaml.

Start Postgres and the gateway first, then from ai/:
    uv run --env-file ../.env python agents/scripts/eval_retrieval.py <repo>
The repo is ingested (as commit "eval") unless a complete ingest is already there;
--reingest forces a fresh one. Uses only the local embedder, no Groq tokens.
--no-weights turns off the path weights (D57).
"""

import argparse
import asyncio
import uuid
from pathlib import Path

import yaml

from agents.graph.ingest import INGESTED
from agents.rag.config import gateway_url, load_rag_config, vector_database_url
from agents.rag.embedding.client import EmbedClient
from agents.rag.ingestion.pipeline import ingest_repo
from agents.rag.retrieval.retriever import Retriever
from agents.rag.storage import db
from agents.rag.storage.store import PgVectorStore

CASES = Path(__file__).resolve().parents[1] / "evals" / "retrieval.yaml"


async def main(repo: Path, weights: bool, reingest: bool) -> None:
    config = load_rag_config()
    settings = config.retriever
    if not weights:
        settings = settings.model_copy(update={"path_weights": ()})
    cases = yaml.safe_load(CASES.read_text(encoding="utf-8"))["cases"]
    embedder = EmbedClient(gateway_url(), config.embed.timeout_s)
    conn = await db.connect(vector_database_url())
    try:
        await db.migrate(conn)
        repo_id = uuid.uuid5(uuid.NAMESPACE_URL, repo.resolve().as_uri())
        store = PgVectorStore(conn, repo_id, "eval")
        if reingest or await store.get_cached(INGESTED) is None:
            await store.clear()
            count = await ingest_repo(repo, config, store, embedder)
            await store.set_cached(INGESTED, str(count))
            print(f"ingested {count} chunks")
        retriever = Retriever(store, embedder, settings)
        ranks = []
        for case in cases:
            hits = await retriever.search(case["query"])
            rank = next(
                (
                    i
                    for i, h in enumerate(hits, start=1)
                    for e in case["expect"]
                    if h.chunk.path == e["path"] and e["contains"] in h.chunk.text
                ),
                None,
            )
            ranks.append(rank)
            top = hits[0].chunk
            print(
                f"{rank or '-':>2}  {case['query']}  (top: {top.path}:{top.start_line})"
            )
    finally:
        await conn.close()
        await embedder.aclose()
    n = len(ranks)
    found = [r for r in ranks if r]
    print(
        f"\nhit@1 {sum(r == 1 for r in found)}/{n}  "
        f"hit@{settings.top_k} {len(found)}/{n}  "
        f"MRR {sum(1 / r for r in found) / n:.2f}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo", type=Path)
    parser.add_argument("--no-weights", action="store_true")
    parser.add_argument("--reingest", action="store_true")
    args = parser.parse_args()
    # psycopg's async mode needs a selector loop (Windows defaults to Proactor).
    asyncio.run(
        main(args.repo, not args.no_weights, args.reingest),
        loop_factory=asyncio.SelectorEventLoop,
    )
