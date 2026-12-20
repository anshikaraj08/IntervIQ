import pytest

from agents.graph.ingest import IngestDeps, build_ingest_graph
from agents.rag.chunking.chunker import Chunk
from agents.rag.config import load_rag_config
from agents.rag.storage.store import PgVectorStore

SHA = "a" * 40


def _state(repo_id, repo):
    return {
        "repo_id": str(repo_id),
        "repo_url": "https://github.com/x/y",
        "commit_sha": SHA,
        "repo_path": str(repo),
    }


@pytest.mark.anyio
async def test_second_run_on_a_commit_uses_the_cache(
    tmp_path, conn, repo_id, embedder, llm
):
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "main.py").write_text("def main():\n    return 1\n")
    events = []

    async def progress(event, data):
        events.append(event)

    deps = IngestDeps(load_rag_config(), embedder, llm, conn, progress)
    graph = build_ingest_graph(deps)

    first = await graph.ainvoke(_state(repo_id, repo))
    assert first["chunk_count"] == 1
    assert first["profile"].summary == "A web app."
    calls = (len(embedder.calls), len(llm.calls))

    second = await graph.ainvoke(_state(repo_id, repo))
    assert second["profile"] == first["profile"]
    assert (len(embedder.calls), len(llm.calls)) == calls  # nothing paid twice
    assert events[-2:] == ["ingest_cached", "analyze_cached"]


@pytest.mark.anyio
async def test_ingest_without_marker_is_redone(tmp_path, conn, repo_id, embedder, llm):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("def main():\n    return 1\n")
    store = PgVectorStore(conn, repo_id, SHA)
    # An ingest that died part way: chunks written, no marker.
    await store.add([Chunk("old.py", 1, 1, "stale", "python", None)], [[1.0, 0.0]])

    deps = IngestDeps(load_rag_config(), embedder, llm, conn)
    state = await build_ingest_graph(deps).ainvoke(_state(repo_id, repo))
    assert state["chunk_count"] == 1 and embedder.calls
    assert [r.path for r in await store.outline()] == ["main.py"]


@pytest.mark.anyio
async def test_repo_id_must_be_a_uuid(tmp_path, conn, embedder, llm):
    deps = IngestDeps(load_rag_config(), embedder, llm, conn)
    with pytest.raises(ValueError):
        await build_ingest_graph(deps).ainvoke(_state("../x", tmp_path))
