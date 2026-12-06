# IntervIQ (AI Interview App)

This file describes the project: what it is, its architecture, data model, folder layout and decisions. The work plan is in [task.md](task.md).
It was collected on 1 Dec 2026 from the earlier "project helper" chat and its HLD diagrams (v2, decisions of 1 Dec 2026).
The original v1 diagrams are in `C:\Users\anshi\Downloads\ai-interview-app-hld.drawio` (pages "1. Workflow", "2. Components").

## What it is

A local-first app: the user pastes a GitHub repo URL, the system ingests and analyses the code, then runs a
mock technical interview **about that repo** (text or voice), grades each answer and produces a report with
per-area scores and suggestions tied to files and lines.

Inspiration: [AienTech/dossier](https://github.com/AienTech/dossier) (AGPL, so borrow ideas, not code). The ideas taken from it:
- One shared model interface for every provider, so models can be swapped through config.
- Ask the model for JSON in a fixed shape, and ask again if the answer doesn't match.
- Run models locally through Ollama, llama.cpp or LM Studio. Suggested starting models are `qwen2.5:7b` and `llama3.1:8b`.

## Layers (components HLD v2)

| # | Layer | Responsibilities |
|---|-------|------------------|
| 1 | **Browser** (Next.js, App Router, TypeScript) | Pages to submit a repo, watch progress and configure an interview; the interview screen (chat, transcript, code viewer); mic and speaker; WebSocket client; report and history |
| 2 | **Go backend** | REST API (`/api/repos`, `/api/interviews`, `/api/reports`); session manager (state machine, one turn at a time); WebSocket hub (one socket per session); history and report service; repo fetcher (validates the URL, enforces size limits, clones into `data/workspace`); job producer (XADD to a Redis Stream, job status kept in Postgres); voice relay (calls the gateway's `transcribe()` and `speak()`) |
| 3 | **Redis** | Job queue on Redis Streams (consumer group, retries, dead-letter stream); event bus over pub/sub (progress, question tokens, status); session cache and turn lock; LangGraph checkpoints in Redis or SQL (*open*) |
| 4 | **Python AI service** (LangGraph) | Ingest worker (XREADGROUP, XACK when done); internal HTTP API (StartInterview, SubmitTurn, GetReport, streaming over SSE); event publisher. Agents: Ingest → Analyzer → Planner → Interviewer ⇄ Evaluator (loop) → Report, all sharing one state (repo, profile, plan, transcript, evaluations). RAG module: file filter, tree-sitter chunker, embed pipeline, retriever (hybrid search *open*) |
| 5 | **Model Gateway** (Python) | One interface: `chat()`, `stream()`, `embed()`, `transcribe()`, `speak()`, `health()`. A model registry (`models.yaml`) maps each role (interviewer, evaluator, planner, embedder, stt, tts) to a provider, model and params. A GPU scheduler and hardware profile detect GPU and VRAM, pick model sizes, load and unload models, and give a live interview turn priority over ingest. Adapters for LLM, embedding, STT, TTS and remote (optional) |
| 6 | **Model runtimes** (*all open*) | LLM: Ollama, llama.cpp or vLLM. Embedding model: code-aware or general. STT: faster-whisper, whisper.cpp or Vosk. TTS: Piper, Kokoro or XTTS. Remote endpoint: optional, supplied by the user |

Storage (local disk): **Postgres** (only Go writes to it), the **repo workspace** (cloned repos), and a **vector store** (pgvector in Postgres or a separate store: *open*).
Observability for every service (structured logs, metrics, LLM traces): tools *open*.

### What changed from v1 to v2
- Browser: **Next.js** (v1 was "Next.js or React, open").
- Relational DB: **Postgres** (v1 was "SQLite or Postgres").
- Job queue: **Redis Streams** (v1 left the library open). Job status lives in Postgres; Redis only moves the work.
- Repo cloning: **Go** clones into `data/workspace`, and Python only reads it (v1 had the ingest worker cloning).
- Go ↔ Python: **HTTP, with SSE for streaming**, specified in `contracts/openapi` (v1 was "HTTP or gRPC, open").
- Voice relay placement: **in Go**.
- Hardware profile: moved from Go into the **Model Gateway**.

## End-to-end workflow (36 steps)

1. **Submit and ingest.** The user pastes a URL. Go validates it, clones the repo and creates a job (Postgres, `queued`), then XADDs it to the stream. The browser opens a WebSocket. The Python worker takes the job, filters and chunks the code with tree-sitter, gets embeddings in batches from the gateway and stores the vectors. The analyzer runs a map-reduce over modules, calling `chat()` once per module. Progress and done events go over pub/sub. Go saves the repo profile, marks the job done and pushes "ready", and the browser shows the repo summary.
2. **Configure and plan.** The user picks difficulty, areas and whether voice is on. Go creates the interview and POSTs StartInterview to Python. The Planner agent retrieves key code and plans the questions. The plan and a checkpoint are saved.
3. **Interview loop.** The Interviewer agent picks a topic, retrieves its code and streams a question (`stream()`). Go relays the tokens over SSE and, if voice is on, calls `speak()`. The user answers by voice or text; spoken answers go through `transcribe()`. Go saves the turn and calls SubmitTurn. The Evaluator grades the answer against the rubric, expected points and code, then decides: follow up, next topic or end.
4. **Report.** The Report agent aggregates scores and writes suggestions tied to files. Go saves the report and sends "finished", and the browser shows the score, the per-area breakdown and the suggestions.

## Database (Postgres, 10 tables, all ids uuid, all times timestamptz)

- `users`: id, display_name, email (UQ), created_at. A single local user in v1.
- `repos`: user_id (RESTRICT), github_url (normalized), owner, name, default_branch, last_submitted_at. UQ (user_id, github_url).
- `jobs`: repo_id (CASCADE), interview_id (null; report jobs only), type ∈ {ingest, analyze, report}, status ∈ {queued, running, succeeded, failed, cancelled, dead}, stage, progress_pct, attempts, max_attempts=3, commit_sha, stream_message_id, error, started_at, finished_at. Only one active ingest per repo (partial UQ).
- `repo_profiles`: repo_id (CASCADE), job_id (UQ, SET NULL), commit_sha, summary, plus jsonb columns languages, architecture, modules, patterns, risks and key_files; file_count, chunk_count, vector_collection. UQ (repo_id, commit_sha).
- `interviews`: repo_profile_id (RESTRICT), difficulty (scale *open*), areas jsonb, voice_enabled, max_questions, status ∈ {created, planning, in_progress, reporting, completed, abandoned, failed}, checkpoint_thread_id (UQ), started_at, ended_at.
- `interview_topics`: interview_id (CASCADE), seq, area ∈ {system_design, design_patterns, code_specific}, title, target_files jsonb, expected_points jsonb, status ∈ {pending, asked, done, skipped}.
- `turns`: interview_id (CASCADE), topic_id (SET NULL), reply_to_turn_id (SET NULL), seq, role ∈ {interviewer, candidate}, kind ∈ {question, follow_up, hint, answer, closing}, content, source ∈ {text, voice}, audio_path. UQ (interview_id, seq).
- `evaluations`: turn_id (UQ, CASCADE), overall_score 0–100, scores jsonb (one per rubric dimension), signal ∈ {follow_up, next_topic, end}, notes, rubric_version, model.
- `reports`: interview_id (UQ, CASCADE), overall_score, area_scores jsonb, summary, strengths jsonb, model.
- `report_suggestions`: report_id (CASCADE), seq, area, title, detail, file_path, line_start, line_end, priority ∈ {high, medium, low}.

Delete rule: deleting a repo removes its jobs and profiles, but is blocked while interviews exist. "Delete with history" removes the interviews first, in the same transaction.

## Folder structure

On 1 Dec 2026, the code was split into three top-level folders: **frontend**, **backend** and **ai**. They replace `apps/` from the v2 diagram. What's inside each folder is unchanged.

```
IntervIQ/
  frontend/       Next.js (was apps/web): src/app (pages), src/features (interview, voice, report), src/components/ui, src/lib (api client generated from contracts, ws.ts)
  backend/        Go (was apps/api): cmd/server/main.go; internal/{repo, interview, report, voice, ws, clients, platform}; migrations/; gen/
  ai/             uv workspace root (D29): pyproject.toml (also holds the shared dev group, ruff and pytest config: D30, D31), uv.lock, .python-version (3.12), .venv (gitignored)
    agents/       Python LangGraph service (was apps/agents): src/agents/{ingest, interview, rag, platform}; tests/; evals/
    gateway/      Python Model Gateway (was apps/gateway): src/gateway/{server.py, registry, scheduler, hardware, adapters/{llm,embed,stt,tts,remote}}; models.yaml; hardware-profiles/
  contracts/      openapi/ (public.yaml, agents.yaml, gateway.yaml), jobs/ (Redis Streams schemas), events/ (pub/sub schemas)
  packages/contracts-py/   generated Python types (uv workspace member). It must move under ai/ (D29); where exactly is still open
  infra/          compose.yaml, compose.gpu.yaml, runtimes/
  docs/           hld/, adr/
  data/           gitignored: workspace/, vectors/, db/
  scripts/
  Makefile, .env.example, .gitignore, .editorconfig
```

Rules:
1. Organize by feature, not by layer.
2. Import model SDKs only in `ai/gateway`.
3. Go clones into `data/workspace`; Python only reads from it.
4. LangGraph owns the interview logic; Go owns the turn lock, status and transcript.
5. Use Redis Streams for the job queue and Redis pub/sub for live events, with their schemas in `contracts/`.
6. Job status lives in Postgres; Redis only moves the work.
7. Go and Python talk over HTTP (SSE for streaming), specified in `contracts/openapi`.
8. Put every swappable choice behind one interface file.
9. Each app owns its own config.

## Decision history (from the "project helper" chat)
- **Working rule:** Claude does not make design decisions. Every unmade choice is listed as an open decision, with options and tradeoffs, for Akshat to pick.
- A full design doc was written in the claude.ai chat. It lists **22 open decisions**, and the HLD work added 5 more. That doc lives on claude.ai and is not in this folder.
- **Redis** is kept for live events (pub/sub), and **Redis Streams** is the job queue. Reason: since Redis is kept, all messaging stays in one place with lower latency, at the cost of about 30 lines of retry code. **Turn on AOF persistence**, since the jobs live in memory. Postgres as the queue would only win if Redis were dropped.
- `.proto` and gRPC clients were replaced by OpenAPI specs, because Go and Python talk over HTTP (v2 folder diagram).
- The data model grew from 9 proposed tables to 10, with `users` added. Its delete rule: a repo with interviews can't be deleted, and a separate "delete with history" action removes everything. That default can still be changed.
- **Diagram style Akshat likes:** dark fills with white text; components dark blue, gateway dark purple, Redis dark red, storage dark green, open decisions dark amber with dashed borders. Arrows connect entities directly, with no long horizontal lines. Layers are clean bands with numbered steps that read top to bottom.
- **Groq API as a provider option (decided 1 Dec 2026).** Users can choose Groq instead of a local model. Like every other provider, it sits behind the Model Gateway, so the SDK is only imported in `ai/gateway`, and a role is switched to Groq by editing `models.yaml`. The API key goes in `.env`. Groq serves LLM chat and streaming, and also speech-to-text (Whisper) and text-to-speech. It has no embeddings endpoint, so embeddings stay local or use another provider.
- **Embedder: local sentence-transformers in `ai/gateway` (decided 1 Dec 2026, Akshat's choice).** Runs in-process on CPU, no server needed. Install the CPU-only PyTorch build to keep it small. Load the model once and reuse it; encode in batches. Never enable `trust_remote_code`. Which model is still open. Considered: Ollama `nomic-embed-text` (no new dependency) and fastembed (ONNX, no PyTorch).
- **Next planned step:** the model benchmark, which needs the GPU and VRAM of the machine that will run the models.

## Hardware (this machine, checked 1 Dec 2026)
- `ANSHIKA`: Intel Core i5-12500H, **16 GB RAM**, **Intel Iris Xe integrated graphics only, no NVIDIA GPU** (`nvidia-smi` is missing).
- Installed: ollama, docker, go, python 3.12, node 26. Not installed: uv, draw.io desktop (`winget install -e --id JGraph.Draw`).
- `LAPTOP-EJSGB7MR`: integrated GPU only (8 GB shared memory, no NVIDIA GPU), so it is also effectively CPU-only for LLM runtimes.
- **Models run on `ANSHIKA` (decided 1 Dec 2026).** Neither machine has a usable GPU, and `ANSHIKA` already has the toolchain. Expect CPU speeds: a 7–8B model generates ~4–8 tokens/s and needs ~40–100 s to read a 2k-token prompt, too slow for live turns. Embeddings, STT and TTS are fine on CPU. Which roles move to Groq is still part of the Groq details below.

## Decisions of 4 Dec 2026
The full log is in [decision.md](decision.md). In short: **no local LLM**, so every LLM role uses Groq `openai/gpt-oss-120b` (D17, D18). All roles share one Groq key, `GROQ_API_KEY` (D38, replacing the two keys of D19). On a daily-limit 429 a role falls back to a smaller Groq model (D20). Answers are scored once at the end (D21). The embedder is `bge-small-en-v1.5` (D22). Provider, model, params and key are set per role in `models.yaml` (D23). The Submit page shows a note that code is sent to Groq (D24).
On 5 Dec 2026: Groq gets its own adapter on the official `groq` SDK (D32), and the Python dev tools are ruff and pytest, shared at the `ai/` root (D30, D31).
On 6 Dec 2026: the gateway's HTTP server is FastAPI + uvicorn (D34). The token budget counts tokens with tiktoken and corrects itself from Groq's rate-limit headers (D35). The daily-limit fallback model is `openai/gpt-oss-20b` (D36). Queuing evaluator calls during a daily limit moves to AI Phase 6 (D37). Every role uses `gpt-oss-120b`. After the benchmark, the interviewer is capped at 512 completion tokens and the report uses low reasoning (D39).
The LLM part of the model-runtimes layer above is no longer used. The GPU scheduler and the hardware profile may not be needed: check before AI Phase 8.

## Still open
- Where `contracts-py` goes inside the `ai/` workspace (D29), for example `ai/contracts-py`. Needed by AI Phase 6
- Who chooses "follow up, next topic or end" during the interview, now that scoring happens at the end (D21): the Interviewer itself, or a light per-turn check
- LangGraph checkpoint store (Redis or SQL)
- Vector store (pgvector or a separate store)
- Hybrid search in the retriever
- Difficulty scale
- STT and TTS engines (local or Groq)
- Observability tooling
- The other open decisions from the claude.ai design doc (22 + 5 in total). Copy that list here to track them.
