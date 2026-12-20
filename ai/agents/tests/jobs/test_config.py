from uuid import UUID

import pytest
from pydantic import ValidationError

from agents.jobs.config import JobsConfig, load_jobs_config


def test_shipped_file_loads():
    config = load_jobs_config()
    job_id = UUID(int=1)
    assert config.channel(job_id) == f"events:job:{job_id}"
    assert config.interview_channel(job_id) == f"events:interview:{job_id}"


@pytest.mark.parametrize(
    "overrides",
    [
        {"events_channel": "events"},
        {"interview_events_channel": "events:interview"},
        {"block_ms": 10_000, "redis_timeout_s": 10},
        {"max_deliveries": 0},
        {"unknown": 1},
    ],
)
def test_bad_config_is_rejected(overrides):
    fields = load_jobs_config().model_dump() | overrides
    with pytest.raises(ValidationError):
        JobsConfig.model_validate(fields)
