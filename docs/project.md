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
| 3 | **Redis** | Job queue on Redis Streams (consumer group, retries, dead-letter stream); event bus over pub/sub (progress, question tokens, status); session cache and turn lock; (LangGraph checkpoints live in Postgres, D82) |
| 4 | **Python AI service** (LangGraph) | Ingest worker (XREADGROUP, XACK when done); internal HTTP API (StartInterview, SubmitTurn, GetReport, streaming over SSE); event publisher. Agents: Ingest → Analyzer → Planner → Interviewer ⇄ Evaluator (loop) → Report, all sharing one state (repo, profile, plan, transcript, evaluations). RAG module: file filter, tree-sitter chunker, embed pipeline, retriever (hybrid: vector + keyword, D51) |
| 5 | **Model Gateway** (Python) | One interface: `chat()`, `stream()`, `embed()`, `transcribe()`, `speak()`, `health()`. A model registry (`models.yaml`) maps each role (interviewer, evaluator, planner, embedder, stt, tts) to a provider, model and params. Every model call is traced to Phoenix over OpenTelemetry (D125). No GPU scheduler or hardware profile (D121). Adapters for LLM (Groq), embedding, STT and TTS |
| 6 | **Model runtimes** | LLM: Groq (D17). Embedding model: local sentence-transformers (D15). STT: local faster-whisper `small.en` (D117). TTS: local Piper `en_US-lessac-medium` (D118). All run in-process in the gateway |

Storage (local disk): **Postgres** with two databases on one server: the **app database** (only Go writes to it, D6) and the **vector database** (pgvector, only the agents service writes to it, D58), plus the **repo workspace** (cloned repos).
Observability for every service: structured logs with request IDs are decided for Python (D60, D62); LLM traces and metrics go to Arize Phoenix over OpenTelemetry (D125, D126).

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
3. **Interview loop.** The Interviewer agent picks a topic, retrieves its code and streams a question (`stream()`). Go relays the tokens over SSE and, if voice is on, calls `speak()`. The user answers by voice or text; spoken answers go through `transcribe()`. Go saves the turn and calls SubmitTurn. The Interviewer decides: follow up, next topic or end (D81). It sees the current topic's turns word for word and a running summary of earlier topics, which the `summarizer` role updates when a topic ends (D94, D95). The Evaluator grades every answer once at the end, against the rubric, expected points and code (D21).
4. **Report.** The Report agent aggregates scores and writes suggestions tied to files. Go saves the report and sends "finished", and the browser shows the score, the per-area breakdown and the suggestions.

## Database (Postgres, 10 tables, all ids uuid, all times timestamptz)

- `users`: id, display_name, email (UQ), created_at. A single local user in v1.
- `repos`: user_id (RESTRICT), github_url (normalized), owner, name, default_branch, last_submitted_at. UQ (user_id, github_url).
- `jobs`: repo_id (CASCADE), interview_id (null; report jobs only), type ∈ {ingest, analyze, report}, status ∈ {queued, running, succeeded, failed, cancelled, dead}, stage, progress_pct, attempts, max_attempts=3, commit_sha, stream_message_id, error, started_at, finished_at. Only one active ingest per repo (partial UQ).
- `repo_profiles`: repo_id (CASCADE), job_id (UQ, SET NULL), commit_sha, summary, plus jsonb columns languages, architecture, modules, patterns, risks and key_files; file_count, chunk_count, vector_collection. UQ (repo_id, commit_sha).
- `interviews`: repo_profile_id (RESTRICT), difficulty ∈ {junior, mid, senior} (D80), areas jsonb, voice_enabled, max_questions, status ∈ {created, planning, in_progress, reporting, completed, abandoned, failed}, checkpoint_thread_id (UQ), started_at, ended_at.
- `interview_topics`: interview_id (CASCADE), seq, area ∈ {system_design, design_patterns, code_specific}, title, target_files jsonb, expected_points jsonb, status ∈ {pending, asked, done, skipped}.
- `turns`: interview_id (CASCADE), topic_id (SET NULL), reply_to_turn_id (SET NULL), seq, role ∈ {interviewer, candidate}, kind ∈ {question, follow_up, hint, answer, closing}, content, source ∈ {text, voice}, audio_path. UQ (interview_id, seq).
- `evaluations`: turn_id (UQ, CASCADE), overall_score 0–100 (mean of the dimension scores, D93), scores jsonb (one per rubric dimension), signal ∈ {follow_up, next_topic, end}, notes, rubric_version, model.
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
    common/       shared Python code, no dependencies (D63): src/common/{logs.py (logging, request id, error shape), asgi.py (request middleware)}
    agents/       Python LangGraph service (was apps/agents): src/agents/{ingest, interview, rag, platform} (plus `graph/` for the LangGraph graphs and state, D103: `ingest.py`, `interview.py`, `state.py`, D111), where rag/ has one folder per stage (D67): {loading, chunking, embedding, storage, ingestion, retrieval}/ plus config.py and errors.py; migrations/ (vector database, D66); tests/; evals/
    gateway/      Python Model Gateway (was apps/gateway): src/gateway/{server.py, registry, tracing, adapters/{llm,embed,stt,tts}}; models.yaml
  contracts/      openapi/ (public.yaml, agents.yaml, gateway.yaml), jobs/ (Redis Streams schemas), events/ (pub/sub schemas)
  packages/contracts-py/   generated Python types (uv workspace member). It must move under ai/ (D29); where exactly is still open
  infra/          compose.yaml (Postgres + pgvector today), postgres/init/ (creates the vectors database and role), compose.gpu.yaml, runtimes/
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

## Decisions since 4 Dec 2026
The full log is in [decision.md](decision.md). In short, by date:

- **4 Dec 2026:** **no local LLM**, so every LLM role uses Groq `openai/gpt-oss-120b` (D17, D18). All roles share one Groq key, `GROQ_API_KEY` (D38, replacing the two keys of D19). On a daily-limit 429 a role falls back to a smaller Groq model (D20). Answers are scored once at the end (D21). The embedder is `bge-small-en-v1.5` (D22). Provider, model, params and key are set per role in `models.yaml` (D23). The Submit page shows a note that code is sent to Groq (D24).
- **5 Dec 2026:** Groq gets its own adapter on the official `groq` SDK (D32), and the Python dev tools are ruff and pytest, shared at the `ai/` root (D30, D31).
- **6 Dec 2026:** the gateway's HTTP server is FastAPI + uvicorn (D34). The token budget counts tokens with tiktoken and corrects itself from Groq's rate-limit headers (D35). The daily-limit fallback model is `openai/gpt-oss-20b` (D36). Queuing evaluator calls during a daily limit moves to AI Phase 6 (D37). Every role uses `gpt-oss-120b`. After the benchmark, the interviewer is capped at 512 completion tokens and the report uses low reasoning (D39).
- **7 Dec 2026:** the RAG file filter. It reads the root `.gitignore` with pathspec (D40). Its limits live in `ai/agents/rag.yaml`, validated by pydantic (D41). It skips binaries (a zero byte in the first 8 KB), symlinks and anything outside the repo (D42), and files over 1 MB (D44). A repo with more than 5000 indexable files fails with a clear error (D43). The chunker parses Python, JS, TS, Go and Java with tree-sitter, one grammar package per language (D45, D46), and cuts every other file into overlapping line windows (D47) of at most 50 lines with 5 lines of overlap (D48). Agents reach the embedder over HTTP, `POST /embed` on the gateway (D49). Vectors go in one SQLite + sqlite-vec file per repo commit (D50), and the retriever merges vector and FTS5 keyword results (D51).
- **8 Dec 2026:** the vector store moves from SQLite + sqlite-vec (D50) to **Postgres + pgvector** in a separate vector database owned by the agents service (D58). Keyword search moves from FTS5 to Postgres full-text search; hybrid search with RRF stays (D59). The Python services get one logging setup (stdlib, JSON or text by env, D60), one JSON error shape from global handlers (D61) and request IDs carried across agents and gateway (D62), all in a new shared package `ai/common` (D63). The pgvector store uses psycopg 3, async (D64), one `chunks` table scoped by repo and commit with exact search (D65), and numbered SQL migrations in `ai/agents/migrations/` (D66). `infra/compose.yaml` runs Postgres with pgvector.
- **Also 8 Dec 2026:** the RAG limits stay as set (D52). Agents reach the LLM through the gateway's `POST /chat` (D54). The Analyzer is a map-reduce over folders that sends each a digest of file paths and symbol first lines, then merges the notes into the repo profile, under a new `analyzer` role (D55). The profile is cached per repo commit, so a commit is never analyzed twice (D56; in the vector database since D69). Ranking weights tests, evals and docs down and stems keyword search (D57; the `english` tsvector config since D70). Commits never carry AI co-author lines (D53).
- **10 Dec 2026:** the RAG code is split into one folder per pipeline stage (D67). The pgvector work is merged with upstream's Phase 3 (D68). The profile cache and the ingest-complete marker move to a `cache` table in the vector database (D69), keyword search stems with the `english` config (D70), and the ingest graph gets `repo_id` from its caller (D71). Retrieval on Postgres scores MRR 0.75 against SQLite's 0.80; the merge goes ahead and the 0.80 target moves to AI Phase 9 (D72, D73).
- **11 Dec 2026:** Phase 4 (a teammate) and Phase 5 run in parallel (D74), and the ingest half of Phase 6 is built now (D75). Redis is **Valkey**, reached with redis-py (D76). Job and event schemas are Pydantic models exported to JSON Schema in `contracts/` (D77). Progress goes over pub/sub on one channel per job, `events:job:<id>`; done and failed also go on a durable result stream that Go reads (D78). A job pending 5 minutes is reclaimed, and after 3 deliveries it moves to a dead-letter stream (D79). Go clones into `data/workspace/<repo_id>/<commit_sha>`, and the job carries no path (D100). The worker holds a Postgres advisory lock per repo commit while it ingests, so duplicate jobs never ingest twice (D107).
- **Also 11 Dec 2026, Phase 4 (teammate):** difficulty is `junior`, `mid` or `senior` (D80). The Interviewer chooses follow up, next topic or end, bounded by caps in config (D81). The Evaluator also gives that signal at the end, as a note for the report (D83). LangGraph checkpoints live in the vector database through `langgraph-checkpoint-postgres` (D82). Prompts are one `.md` template per prompt in `ai/agents/prompts/` (D84); the rubric scores `correctness`, `depth`, `code_grounding` and `communication` 0–100 per level (D85), from a versioned `ai/agents/rubrics/rubric.yaml` (D86). The Interviewer's reply starts with an `ACTION:` line so the rest can stream (D87), and the Planner writes each topic's opening question (D88). Areas are a fixed list (`architecture`, `code_quality`, `security`, `testing`, `performance`, `data`) in `ai/agents/interview.yaml` (D89); the Planner makes one call per chosen area (D90); topic and follow-up caps have defaults and maximums there, and the caller may pass `max_questions` (D91). The greeting, "next question" transitions and closing are fixed texts in its `messages:` section, not model calls (D96), with a few wordings each picked at random (D97). The interview graph pauses for each answer with LangGraph's `interrupt()` and is resumed with the answer (D98); its checkpoints live in the vector database, in tables made by `AsyncPostgresSaver.setup()` (D99). An evaluation's overall score is the mean of its dimension scores, computed in code (D93). A new `summarizer` role folds each finished topic into a running summary (D94, D95). The gateway streams over SSE at `POST /chat/stream`, ending with a `done` event that carries the token counts (D92).
- **16 Dec 2026:** ingest worker tuning lives in `ai/agents/jobs.yaml`, with `REDIS_URL` and `WORKSPACE_DIR` in env (D101). Merging upstream's Phase 4, the two local decisions made in parallel are renumbered D100 and D101 (D102). The LangGraph graphs and state move into `agents/graph/` after the merge, on their own branch (D103). Interview question style follows the difficulty level: `junior` asks about understanding, `senior` about code detail (D104). Phase 4 is done: its first live interview passed at 42.5k tokens, accepted as ~40k; the "move on when stuck" fix and a fresh run move to AI Phase 9 (D105, replaced by D106).
- **Also 16 Dec 2026, Phase 5:** the Report agent reuses Phase 4's models where they are (D108). Report scores are means computed in code; the model writes only the summary, strengths and suggestions (D109). A suggestion's file and lines must fall inside a snippet the interview showed, or its file reference is dropped (D110).
- **20 Dec 2026:** inside `agents/graph/` the code is split by graph: `ingest.py`, `interview.py` and `state.py`, with an empty `__init__.py`; importers name the module (D111). When an interview ends, SubmitTurn returns after the closing message and the report is written in the background from the `interviews:finish` stream, announced by a `report_ready` event (D112). On the gateway's daily limit the interview is queued again with `retry_at` and resumed from its checkpoint (D113). The agents service runs as two processes: the HTTP server (with the finisher) and the ingest worker (D114). The internal API has no auth and stays on the internal network (D115).
- **21 Dec 2026:** Anshika's parallel Phase 6 branches (17 Dec) are not merged; PR #10 is the version that goes in (D116).
- **25 Dec 2026, Phase 7:** voice runs locally in the gateway: STT is faster-whisper `small.en`, int8 on CPU (D117), and TTS is Piper with the `en_US-lessac-medium` voice (D118). Piper's GPL-3.0 license is accepted (D119). `POST /transcribe` takes the raw audio body (at most 10 MB and 120 s) and `POST /speak` takes `{text}` (at most 2000 chars) and returns WAV (D120).
- **Also 25 Dec 2026, Phase 8:** no hardware profile and no scheduler: with no GPU, an ingest during an interview may slow live turns, and that is accepted (D121). Evals: a `judge` role (`qwen/qwen3.8-27b`, D127) scores the Planner's and Interviewer's questions, and the Evaluator grades recorded answers 3 times to measure consistency (D122), at ~35k tokens per run (D124). LLM traces go to a self-hosted Arize Phoenix over OpenTelemetry from the gateway (D125), metadata only, never prompt text (D126). Local Phoenix has no login: its port is on 127.0.0.1 only (D128). The chunker also caps chunks at 8000 chars, splitting longer ones (D129).

The LLM part of the model-runtimes layer above is no longer used. The GPU scheduler and the hardware profile are dropped (D121).

## Still open
- Whether `contracts-py` is still needed now that schemas are Pydantic models exported to JSON Schema (D77), and if so, where it goes inside `ai/` (D29)
- The other open decisions from the claude.ai design doc (22 + 5 in total). Copy that list here to track them.
