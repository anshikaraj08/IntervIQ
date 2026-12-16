"""Write the job and event schemas to contracts/ as JSON Schema (D77).

Run from ai/ after changing agents/jobs/messages.py:
    uv run python agents/scripts/export_contracts.py
A test fails while the files and the models disagree.
"""

import json
from pathlib import Path

from agents.jobs.messages import IngestJob, job_event

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
NOTE = "Generated from ai/agents (agents/scripts/export_contracts.py). Don't edit."


def render() -> dict[Path, str]:
    schemas = {
        CONTRACTS / "jobs/ingest_job.json": IngestJob.model_json_schema(),
        CONTRACTS / "events/job_event.json": job_event.json_schema(
            mode="serialization"
        ),
    }
    return {
        path: json.dumps({"$comment": NOTE, **schema}, indent=2) + "\n"
        for path, schema in schemas.items()
    }


if __name__ == "__main__":
    for path, text in render().items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {path}")
