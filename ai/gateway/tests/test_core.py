from pathlib import Path

import numpy as np
import pytest
from pydantic import BaseModel, ValidationError

from gateway.adapters.embed import Embedder
from gateway.adapters.llm import Completion
from gateway.adapters.stt import Transcriber
from gateway.adapters.tts import Speaker
from gateway.core import Gateway
from gateway.errors import GatewayError
from gateway.registry import load_registry

pytestmark = pytest.mark.anyio

MODELS_FILE = Path(__file__).resolve().parents[1] / "models.yaml"


class Score(BaseModel):
    score: int


class FakeLLM:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    async def chat(self, name, role, messages, **params):
        self.calls.append((messages, params))
        return Completion(self.replies.pop(0), role.model, False)

    def active_model(self, role):
        return role.model, False


class FakeModel:
    def encode(self, texts, **kwargs):
        self.kwargs = kwargs
        return np.ones((len(texts), 3), dtype=np.float32)


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    return load_registry(MODELS_FILE)


def make_gateway(registry, llm, tmp_path):
    voice = tmp_path / f"{registry.tts.voice}.onnx"
    voice.touch()
    tts = registry.tts.model_copy(update={"voices_dir": tmp_path})
    return Gateway(
        registry,
        llm=llm,
        embedder=Embedder(registry.embedder, loader=lambda *a, **k: FakeModel()),
        transcriber=Transcriber(registry.stt, loader=lambda *a, **k: object()),
        speaker=Speaker(tts, loader=lambda path: object()),
    )


def test_registry_loads_every_role(registry):
    roles = {
        "interviewer",
        "analyzer",
        "planner",
        "evaluator",
        "summarizer",
        "report",
        "judge",
    }
    assert set(registry.llm) == roles
    assert registry.role("interviewer").api_key_env == "GROQ_API_KEY"
    with pytest.raises(ValueError, match="unknown LLM role"):
        registry.role("nope")
    assert registry.stt.model == "small.en"
    # voices_dir is relative to models.yaml: ai/gateway/../../data/models/piper
    assert registry.tts.voices_dir.resolve() == (
        MODELS_FILE.parents[2] / "data/models/piper"
    )


def test_registry_fails_without_keys(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="GROQ_API_KEY"):
        load_registry(MODELS_FILE)


def test_registry_rejects_unknown_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    bad = tmp_path / "models.yaml"
    bad.write_text(
        MODELS_FILE.read_text(encoding="utf-8") + "\nextra: 1\n", encoding="utf-8"
    )
    with pytest.raises(ValidationError):
        load_registry(bad)


async def test_chat_json_retries_once_with_the_error(registry, tmp_path):
    llm = FakeLLM("not json", '{"score": 7}')
    value, completion = await make_gateway(registry, llm, tmp_path).chat_json(
        "evaluator", [{"role": "user", "content": "q"}], Score
    )
    assert value == Score(score=7)
    retry_messages, params = llm.calls[1]
    assert retry_messages[-1]["content"].startswith("That JSON did not match")
    assert params["response_format"]["json_schema"]["name"] == "Score"


async def test_chat_json_gives_up_after_second_bad_reply(registry, tmp_path):
    llm = FakeLLM("{}", "{}")
    with pytest.raises(GatewayError):
        await make_gateway(registry, llm, tmp_path).chat_json(
            "evaluator", [{"role": "user", "content": "q"}], Score
        )


async def test_embed_and_health(registry, tmp_path):
    gateway = make_gateway(registry, FakeLLM(), tmp_path)
    health = gateway.health()
    assert health["status"] == "degraded"  # nothing loaded yet
    assert not health["stt_loaded"] and not health["tts_loaded"]
    with pytest.raises(GatewayError):
        await gateway.embed(["x"])
    await gateway.start()
    vectors = await gateway.embed(["a", "b"])
    assert vectors.shape == (2, 3)
    assert gateway._embedder._model.kwargs["batch_size"] == registry.embedder.batch_size
    assert gateway.health()["status"] == "ok"
