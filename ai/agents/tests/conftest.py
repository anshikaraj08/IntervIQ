import asyncio
import os
import re
import uuid
import zlib

import pytest
from redis.asyncio import Redis

from agents.ingest.profile import ModuleNotes, ProfileDraft
from agents.jobs.config import REDIS_URL_ENV, load_jobs_config
from agents.platform.llm import Reply
from agents.rag.config import VECTOR_DB_URL_ENV
from agents.rag.storage import db
from agents.rag.storage.store import PgVectorStore


@pytest.fixture
def anyio_backend():
    # psycopg's async mode needs a selector loop (Windows defaults to Proactor).
    return "asyncio", {"loop_factory": asyncio.SelectorEventLoop}


class FakeEmbedder:
    """Bag of words hashed into 64 dims: texts that share words get close vectors."""

    def __init__(self):
        self.calls: list[list[str]] = []

    async def embed(self, texts):
        self.calls.append(texts)
        return [_vector(t) for t in texts]


def _vector(text):
    vec = [0.0] * 64
    vec[0] = 0.01  # never all zeros, which has no cosine distance
    for word in re.findall(r"\w+", text.lower()):
        vec[zlib.crc32(word.encode()) % 64] += 1
    return vec


@pytest.fixture
def embedder():
    return FakeEmbedder()


@pytest.fixture
def database_url():
    url = os.environ.get(VECTOR_DB_URL_ENV)
    if not url:
        pytest.skip(f"{VECTOR_DB_URL_ENV} not set: start infra/compose.yaml")
    return url


@pytest.fixture
async def conn(database_url):
    conn = await db.connect(database_url)
    await db.migrate(conn)
    yield conn
    await conn.close()


@pytest.fixture
async def repo_id(conn):
    """A fresh repo id, whose chunks and cache rows are deleted after the test."""
    repo_id = uuid.uuid4()
    yield repo_id
    await conn.execute("DELETE FROM chunks WHERE repo_id = %s", (repo_id,))
    await conn.execute("DELETE FROM cache WHERE repo_id = %s", (repo_id,))


@pytest.fixture
def store(conn, repo_id):
    return PgVectorStore(conn, repo_id, "test-commit")


class FakeLLM:
    """Answers each schema with a fixed object and counts 100 tokens per call."""

    def __init__(self):
        self.calls = []

    async def chat_json(self, role, messages, schema):
        self.calls.append((role, messages, schema))
        if schema is ModuleNotes:
            obj = ModuleNotes(
                purpose=f"purpose {len(self.calls)}",
                patterns=["repository"],
                risks=["no tests"],
                key_files=[{"path": "app/auth/login.py", "why": "auth"}],
            )
        else:
            obj = ProfileDraft(
                summary="A web app.",
                architecture={"style": "layered", "components": [], "data_flow": "x"},
                patterns=["repository"],
                risks=[{"title": "t", "detail": "d", "files": ["./app/db.py", "x.py"]}],
                key_files=[
                    {"path": "app/auth/login.py", "why": "auth"},
                    {"path": "invented.py", "why": "not real"},
                ],
            )
        return obj, [Reply("{}", "big", False, 80, 20)]


@pytest.fixture
def llm():
    return FakeLLM()


@pytest.fixture
async def redis():
    url = os.environ.get(REDIS_URL_ENV)
    if not url:
        pytest.skip(f"{REDIS_URL_ENV} not set: start infra/compose.yaml")
    client = Redis.from_url(url, decode_responses=True, socket_timeout=5)
    yield client
    await client.aclose()


@pytest.fixture
async def jobs_config(redis):
    """The shipped config with unique names, whose keys are deleted after the test."""
    tag = uuid.uuid4().hex[:8]
    base = load_jobs_config()
    config = base.model_copy(
        update={
            "stream": f"test:{tag}:{base.stream}",
            "results_stream": f"test:{tag}:{base.results_stream}",
            "dead_letter_stream": f"test:{tag}:{base.dead_letter_stream}",
            "finish_stream": f"test:{tag}:{base.finish_stream}",
            "interview_results_stream": f"test:{tag}:{base.interview_results_stream}",
        }
    )
    yield config
    await redis.delete(
        config.stream,
        config.results_stream,
        config.dead_letter_stream,
        config.finish_stream,
        config.interview_results_stream,
    )
