"""Write the agents contracts: job and event JSON Schemas (D77) and the OpenAPI spec.

Run from ai/ after changing agents/jobs/messages.py or an endpoint in agents/server.py:
    uv run python agents/scripts/export_contracts.py
A test fails while the files and the code disagree.
"""

import json
from pathlib import Path

import yaml

from agents.jobs.messages import IngestJob, interview_event, job_event
from agents.server import app

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
NOTE = "Generated from ai/agents (agents/scripts/export_contracts.py). Don't edit."


def render() -> dict[Path, str]:
    schemas = {
        CONTRACTS / "jobs/ingest_job.json": IngestJob.model_json_schema(),
        CONTRACTS / "events/job_event.json": job_event.json_schema(
            mode="serialization"
        ),
        CONTRACTS / "events/interview_event.json": interview_event.json_schema(
            mode="serialization"
        ),
    }
    files = {
        path: json.dumps({"$comment": NOTE, **schema}, indent=2) + "\n"
        for path, schema in schemas.items()
    }
    spec = yaml.safe_dump(app.openapi(), sort_keys=False, allow_unicode=True)
    files[CONTRACTS / "openapi/agents.yaml"] = f"# {NOTE}\n{spec}"
    return files


if __name__ == "__main__":
    for path, text in render().items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {path}")
