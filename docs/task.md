# IntervIQ: tasks

The work is split into three areas, each in its own folder: **AI** (`ai/`), **Backend** (`backend/`) and **Frontend** (`frontend/`).
Each area is split into phases. **AI is built first.** Backend and Frontend come after, and their phases are listed so the full plan is in one place.

Project info and architecture: [project.md](project.md).

How to read this file:
- `[ ]` means to do and `[x]` means done.
- **Decide:** marks a choice for Akshat to make. Claude doesn't pick it. The options are under "Still open" in project.md, and the choices made are logged in [decision.md](decision.md) (`D<n>`).
- Each phase ends with **Done when**, the check that the phase is finished.

---

## AI (`ai/`): built first

`ai/gateway/` is the Model Gateway and `ai/agents/` is the LangGraph service.
Until the backend exists, every AI phase is run and tested through small dev scripts (CLI) on a local repo folder.

### AI Phase 0: setup and decisions ✅ (2026-12-05)
- [x] **Decide:** which machine runs the local models: `ANSHIKA` (both machines are CPU only, see project.md). Since D17 this is only the embedder
- [x] **Decide:** local LLM runtime: **none**, no local LLM. Every LLM role uses Groq (D17)
- [x] **Decide:** the Groq details: all LLM roles (D17), per role (D23), smaller Groq model on the daily limit (D20), note that code leaves the machine (D24), own Groq adapter (D32)
- [x] **Decide:** Groq LLM model: `openai/gpt-oss-120b` (D18)
- [x] **Decide:** Groq keys: one key, `GROQ_API_KEY`, for every role (D38, replaces the two keys of D19)
- [x] **Decide:** scoring: once at the end of the interview (D21)
- [x] **Decide:** local fallback LLM: dropped. A smaller Groq model is the fallback instead (D20)
- [x] **Decide:** embedding model: `bge-small-en-v1.5` (D22)
- [x] Install uv. Set up the Python uv workspace with `ai/gateway` and `ai/agents` as members. The workspace root is `ai/` (D29)
- [x] Create `.env.example` (the Groq key; later phases add their own settings) and `.gitignore` (ignores `.env`, `data/`, key and certificate files, `.venv/` and Python caches)
- [x] Add lint, format and test tooling for both Python packages: ruff and pytest, in one `dev` group with shared config at the `ai/` root (D30, D31)
- **Done when:** both packages install with uv, and an empty test suite runs.

### AI Phase 1: Model Gateway core (LLM and embeddings) ✅ (2026-12-06)
- [x] Write the unified interface: `chat()`, `stream()`, `chat_json()`, `embed()`, `health()` (`gateway/core.py`). `transcribe()` and `speak()` are added with their adapters in AI Phase 7, so there are no empty stubs now
- [x] Write the model registry, which loads `models.yaml` and maps each role (interviewer, planner, evaluator, report, embedder) to a provider, model and params (`gateway/registry.py`). STT and TTS roles come in AI Phase 7
- [x] Write the Groq adapter (chat and stream), its own adapter on the `groq` SDK (D32). Each role reads its key from the env var named in `models.yaml`
- [x] Write the embedding adapter with sentence-transformers (CPU-only PyTorch; load the model once, encode in batches, never `trust_remote_code`)
- [x] Add per-role params in `models.yaml`: `max_completion_tokens`, `reasoning_effort`, and the name of the env var holding the role's API key (never the key itself)
- [x] Add a token budget per API key and model: count tokens before sending and hold calls that would break the tokens-per-minute limit
- [x] Retry on Groq 429 using the `retry-after` header (per-minute limit), with a capped number of retries. The `groq` SDK does this itself; `max_retries` is set in `models.yaml`
- [x] **Decide:** the smaller Groq fallback model: `openai/gpt-oss-20b` (D36)
- [x] **Decide:** HTTP server: FastAPI + uvicorn (D34). Token counting: tiktoken (D35)
- [x] Add the fallback: on a daily-limit 429, switch the role to the smaller Groq fallback model, and report "fallback mode" in the response (`fallback: true`)
- Queuing evaluator calls during a daily limit moved to AI Phase 6 (D37)
- [x] Add a structured-JSON helper: request a fixed shape, validate it, and ask once more if it doesn't match
- [x] Add an HTTP server for the gateway (`server.py`) with a health endpoint
- [x] **Decide:** the model for each role: `gpt-oss-120b` for all, interviewer capped at 512 tokens, report on low reasoning (D39)
- [x] Model benchmark: test the candidate Groq models for quality and token use, and the embedder for speed on `ANSHIKA` (`gateway/scripts/benchmark.py`)
- [x] Add tests: the registry, the Groq and embedding adapters (against a stub server), the JSON retry, the token budget, the 429 retry and the fallback switch
- **Done when:** a role's model and key change by editing only `models.yaml`, with no code change, and a stubbed daily-limit 429 switches the role to the smaller Groq fallback model.

### AI Phase 2: RAG module (ingest pipeline)
- [ ] Write the file filter (respects gitignore; skips vendor folders, binaries and oversized files)
- [ ] Write the chunker (tree-sitter, symbol-level chunks with file path and line metadata)
- [ ] **Decide:** which languages are supported first
- [ ] Write the embed pipeline (sends chunks in batches to the gateway's `embed()`)
- [ ] **Decide:** vector store (pgvector or a separate store)
- [ ] Write the vector store interface and its first implementation
- [ ] Write the retriever
- [ ] **Decide:** hybrid search (vector only, or vector plus keyword)
- [ ] Add a dev script that ingests a local repo folder and runs a test query
- **Done when:** a real repo is ingested and a query returns the right code chunks with file and line numbers.

### AI Phase 3: ingest graph and Analyzer agent
- [ ] Define the shared LangGraph state (repo, profile, plan, transcript, evaluations)
- [ ] Write the Ingest agent node (wraps the RAG pipeline)
- [ ] Write the Analyzer agent: a map-reduce over modules that produces architecture, patterns, risks and key files
- [ ] Make the output match the `repo_profiles` columns (summary, languages, architecture, modules, patterns, risks, key_files)
- [ ] Write the ingest graph (`graph.py`, part 1)
- [ ] Cache the repo profile and the planner output by repo URL + commit SHA, so re-interviewing the same commit makes no Analyzer or Planner calls
- [ ] Add progress callbacks for the event publisher (only logged for now)
- **Done when:** the dev script prints a sensible repo profile for a real repo.

### AI Phase 4: interview graph (Planner, Interviewer, Evaluator)
- [ ] **Decide:** the difficulty scale
- [ ] **Decide:** who chooses "follow up, next topic or end" during the interview, now that scoring happens once at the end (D21): the Interviewer itself, or a light per-turn check
- [ ] **Decide:** where checkpoints are stored (Redis or SQL)
- [ ] Write the prompt templates (`prompts/`) and scoring rubrics (`rubrics/`). Keep system prompts short and identical every turn, so the prompt prefix can be cached
- [ ] Write the Planner agent: retrieve key code and produce topics with area, title, target_files, expected_points and the 1–2 code snippets each question needs (prepared once, reused by the Interviewer instead of retrieving every turn). Split its input into chunks that fit under the tokens-per-minute limit
- [ ] Write the Interviewer agent: ask questions, follow up and give hints, with streamed output
- [ ] Write the Evaluator agent: a per-dimension score from 0 to 100, notes, and a signal of follow_up, next_topic or end
- [ ] Summarise the history: keep the last 2 turns word for word and fold older turns into a running summary (~150 tokens)
- [ ] Use fixed templates, not the model, for the greeting, "next question" transitions and the closing message
- [ ] Write the interview graph (`graph.py`, part 2): the Interviewer loop, with the Evaluator run once at the end (D21), and checkpointing
- [ ] Log tokens used per role per interview, to check the ~30–40k target
- [ ] Add a dev script for a text interview in the terminal
- **Done when:** a full text interview about a real repo runs in the terminal, can resume from a checkpoint, and uses at most ~40k Groq tokens.

### AI Phase 5: Report agent
- [ ] Write the Report agent: overall and per-area scores, summary, strengths, and suggestions tied to file and line ranges with a priority
- [ ] Make the output match the `reports` and `report_suggestions` tables
- **Done when:** the terminal interview ends with a report like that.

### AI Phase 6: service integration (Redis and HTTP)
- [ ] Write the contracts: `contracts/openapi/agents.yaml` and `gateway.yaml`, `contracts/jobs/`, `contracts/events/`, plus the generated Python types (`packages/contracts-py`)
- [ ] Write the internal HTTP API: StartInterview, SubmitTurn and GetReport, with SSE streaming
- [ ] Write the ingest worker: Redis Streams XREADGROUP, XACK when done, retries and a dead-letter stream
- [ ] Write the event publisher: Redis pub/sub for progress, question tokens and status
- [ ] Queue evaluator calls that hit the daily limit (the gateway's "daily limit, retry after" error) on a Redis Stream, and run them once the limit resets (D37)
- [ ] Add a Redis service to `infra/compose.yaml` with AOF persistence turned on
- [ ] Add integration tests against a real Redis
- **Done when:** a job added by hand to the stream is ingested, and its events show up on pub/sub.

### AI Phase 7: voice
- [ ] **Decide:** STT engine (faster-whisper, whisper.cpp, Vosk or Groq) and TTS engine (Piper, Kokoro, XTTS or Groq)
- [ ] Write the STT adapter (`transcribe()`) and the TTS adapter (`speak()`)
- **Done when:** an audio file is transcribed and a question is spoken, both through the gateway.

### AI Phase 8: scheduling, quality and observability
- [ ] Add the hardware profile (detects GPU and VRAM) and presets in `hardware-profiles/`. With no local LLM (D17) this may not be needed: check with Akshat before Phase 8
- [ ] Add the GPU scheduler (priority queue where a live interview turn beats ingest; loads and unloads models). Same check as above (D17)
- [ ] Add evals (`evals/`) to measure question quality and grading consistency
- [ ] **Decide:** observability tools (logs, metrics, LLM traces)
- [ ] Add structured logs and LLM tracing
- **Done when:** an ingest running during an interview doesn't slow down interview turns, and the evals run in one command.

---

## Backend (`backend/`): after AI

### Backend Phase 1: setup and database
- [ ] Set up the Go module, `cmd/server/main.go`, config and logging (`internal/platform`)
- [ ] Add Postgres to `infra/compose.yaml`
- [ ] Write migrations for all 10 tables, with the keys, checks and delete rules from project.md
- **Done when:** the migrations run on a fresh database.

### Backend Phase 2: repos and ingest jobs
- [ ] Write `contracts/openapi/public.yaml` (repos, jobs, interviews, reports)
- [ ] Write the repo fetcher: validate the URL, enforce size limits, clone into `data/workspace`
- [ ] **Decide:** size limits and private-repo support
- [ ] Write the job producer: create a job row in Postgres and XADD it to the Redis Stream
- [ ] Add REST handlers for `/api/repos` and `/api/jobs`
- [ ] Update job status and the repo profile from the AI events
- **Done when:** POSTing a URL ends with a saved repo profile and a job marked `succeeded`.

### Backend Phase 3: live updates
- [ ] Write the WebSocket hub (one socket per session) and a Redis pub/sub subscriber
- **Done when:** a WebSocket client sees ingest progress live.

### Backend Phase 4: interviews
- [ ] Write the session manager (interview state machine, turn lock in Redis, session cache)
- [ ] Write the HTTP and SSE client for the AI service (`internal/clients`)
- [ ] Add REST handlers for `/api/interviews`: create, submit an answer, end
- [ ] Save turns, evaluations and topics
- **Done when:** a whole interview can be run with curl and a WebSocket client.

### Backend Phase 5: voice relay, reports and history
- [ ] Write the voice relay (calls the gateway's `transcribe()` and `speak()`)
- [ ] Write the report and history service, and `/api/reports`
- [ ] Add "delete with history"
- **Done when:** the report and past sessions can be fetched through the API.

---

## Frontend (`frontend/`): after Backend

### Frontend Phase 1: setup
- [ ] Set up Next.js (App Router, TypeScript), shared UI components (`components/ui`), the API client generated from contracts, and `ws.ts`
- **Done when:** the app builds and calls the backend health endpoint.

### Frontend Phase 2: submit and ingest
- [ ] Add the Submit page (GitHub URL), with a visible note that repo code is sent to Groq (D24), and the Progress page (live over WebSocket)
- [ ] Add the repo summary
- **Done when:** the whole ingest can be watched in the browser.

### Frontend Phase 3: configure and interview
- [ ] Add the Configure page (difficulty, areas, voice on or off)
- [ ] Add the interview screen: chat with streamed questions, transcript, code viewer, and a "fallback mode, answers may be weaker" notice when the smaller Groq model is active (D20)
- **Done when:** a text interview can be done in the browser.

### Frontend Phase 4: voice
- [ ] Add mic capture and an audio player (`features/voice`)
- **Done when:** a voice interview works end to end.

### Frontend Phase 5: report and history
- [ ] Add the report page (score, per-area breakdown, suggestions linked to code) and the history page
- **Done when:** a past interview's report can be opened from history.
