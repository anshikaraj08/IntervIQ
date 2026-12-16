import importlib.util
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from agents.jobs.messages import IngestJob, JobFailed, job_event

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/export_contracts.py"
SHA = "a" * 40


def job(**overrides):
    fields = {
        "job_id": str(uuid4()),
        "repo_id": str(uuid4()),
        "repo_url": "https://github.com/owner/name",
        "commit_sha": SHA,
    } | overrides
    return IngestJob.model_validate(fields)


def test_valid_job_parses():
    assert job().commit_sha == SHA


@pytest.mark.parametrize(
    "overrides",
    [
        {"repo_url": "http://github.com/owner/name"},
        {"repo_url": "https://gitlab.com/owner/name"},
        {"repo_url": "https://user:token@github.com/owner/name"},
        {"repo_url": "https://github.com/owner/name/../../x"},
        {"commit_sha": "main"},
        {"repo_id": "not-a-uuid"},
        {"extra": "field"},
    ],
)
def test_bad_job_is_rejected(overrides):
    with pytest.raises(ValidationError):
        job(**overrides)


def test_event_round_trips_by_type():
    event = JobFailed(job_id=uuid4(), error="boom", attempt=3, dead=True)
    assert job_event.validate_json(event.model_dump_json()) == event


def test_contracts_match_the_models():
    spec = importlib.util.spec_from_file_location("export_contracts", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for path, text in module.render().items():
        assert path.read_text(encoding="utf-8") == text, (
            f"{path.name} is out of date: "
            "run `uv run python agents/scripts/export_contracts.py` from ai/"
        )
