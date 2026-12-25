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

### AI Phase 2: RAG module (ingest pipeline) ✅ (2026-12-07)
- [x] Write the file filter (respects gitignore; skips vendor folders, binaries and oversized files)
- [x] Write the chunker (tree-sitter, symbol-level chunks with file path and line metadata)
- [x] **Decide:** which languages are supported first: Python, JS, TS, Go, Java, one grammar package each; other files get line-window chunks (D45–D47)
- [x] Write the embed pipeline (sends chunks in batches to the gateway's `embed()`)
- [x] **Decide:** vector store: SQLite + sqlite-vec, one file per repo commit (D50, superseded by D58: pgvector); embeds go over HTTP `POST /embed` (D49)
- [x] Write the vector store interface and its first implementation
- [x] Write the retriever
- [x] **Decide:** hybrid search: vector + FTS5 keyword, merged with reciprocal rank fusion (D51; FTS5 replaced by Postgres full-text, D59)
- [x] Add a dev script that ingests a local repo folder and runs a test query (`agents/scripts/ingest_local.py`)
- **Done when:** a real repo is ingested and a query returns the right code chunks with file and line numbers.

### AI Phase 3: ingest graph and Analyzer agent ✅ (2026-12-10)
- [x] Define the shared LangGraph state (repo, profile, plan, transcript, evaluations) (`agents/state.py`)
- [x] Write the Ingest agent node (wraps the RAG pipeline)
- [x] **Decide:** how agents reach the LLM: the gateway's `POST /chat` (D54)
- [x] **Decide:** the Analyzer's modules and input: folders, digest only (D55)
- [x] Write the Analyzer agent: a map-reduce over modules that produces architecture, patterns, risks and key files (`agents/ingest/analyzer.py`)
- [x] Make the output match the `repo_profiles` columns (summary, languages, architecture, modules, patterns, risks, key_files)
- [x] Write the ingest graph (`graph.py`, part 1)
- [x] **Decide:** where the cache lives: inside the per-commit SQLite index (D56; moved to the vector database by D69)
- [x] Cache the repo profile by repo URL + commit SHA, so re-interviewing the same commit makes no ingest or Analyzer calls. The planner output uses the same cache (`plan` key) once the Planner exists in AI Phase 4
- [x] Add progress callbacks for the event publisher (only logged for now)
- [x] **Decide:** the RAG limits set in Phase 2: kept (D52)
- [x] Tune retrieval ranking: path weights plus FTS5 stemming (D57). Cases in `agents/evals/retrieval.yaml`, measured with `agents/scripts/eval_retrieval.py`: MRR 0.66 → 0.80, "how are symlinks rejected" #7 → #1
- [x] **Decide:** pgvector details (D58): psycopg 3, async (D64); one `chunks` table per repo commit with exact search (D65); SQL migrations in `ai/agents/migrations/` (D66); URL in `VECTOR_DATABASE_URL`
- [x] Add Postgres with the pgvector extension to `infra/compose.yaml`, with a separate vector database and a role that can only write there
- [x] Write `PgVectorStore` behind the existing `VectorStore` interface: vector search with pgvector cosine distance, keyword search with `tsvector` + `ts_rank` (D59); parameterized queries only
- [x] Switch `ingest_local.py` and the RAG tests to `PgVectorStore` (tests against a real Postgres), then remove `SqliteStore` and the `sqlite-vec` dependency
- [x] Port the cache and the ingest-complete marker to a `cache` table in the vector database (D69; `migrations/0002_cache_and_stemming.sql`)
- [x] Port `graph.py`, the Analyzer and both dev scripts to `PgVectorStore`, with `repo_id` from `InterviewState` (D71)
- [x] Switch the `search` tsvector to the `english` config and re-run `agents/scripts/eval_retrieval.py` (D70): MRR 0.75 (`simple`: 0.57); kept, and the 0.80 target moves to AI Phase 9 (D72, D73)
- [x] Write `contracts/openapi/gateway.yaml` (`/health`, `/embed`, `/chat`), exported from the gateway's FastAPI app (`gateway/scripts/export_openapi.py`), with a test that fails if the app and the file drift apart
- **Done when:** the dev script prints a sensible repo profile for a real repo. (On SQLite before the merge, `agents/scripts/analyze_local.py` on this repo: 6 modules, ~12-16k Groq tokens, second run fully cached. On pgvector, 10 Dec 2026: 481 chunks, profile in 78 s, second run 4 s and fully cached.)

### AI Phase 4: interview graph (Planner, Interviewer, Evaluator) ✅ (2026-12-16)
- [x] **Decide:** the difficulty scale: `junior`, `mid`, `senior` (D80)
- [x] **Decide:** who chooses "follow up, next topic or end" during the interview: the Interviewer, bounded by caps in config (D81)
- [x] **Decide:** where checkpoints are stored: Postgres, in the vector database (D82)
- [x] Write the prompt templates (`prompts/`) and scoring rubrics (`rubrics/`). Keep system prompts short and identical every turn, so the prompt prefix can be cached. One `.md` per prompt, filled with `str.format` (D84); 4-dimension rubric (D85) in `rubrics/rubric.yaml` with a `version` (D86); loaded and checked by `agents/platform/prompts.py`
- [x] Write the Planner agent: retrieve key code and produce topics with area, title, target_files, expected_points, the opening question (D88) and the 1–2 code snippets each question needs. Areas and caps in `interview.yaml` (D89, D91); one call per area (D90) in `agents/interview/planner.py`. Unit-tested; first live run comes with the terminal dev script (prepared once, reused by the Interviewer instead of retrieving every turn). Split its input into chunks that fit under the tokens-per-minute limit
- [x] Write the Interviewer agent: ask questions, follow up and give hints, with streamed output. It returns the next action (follow up, next topic or end) with each reply, within the caps in config (D81). `agents/interview/interviewer.py` reads the `ACTION:` line (D87) and streams the rest through the gateway's new SSE `POST /chat/stream` (D92; `contracts/openapi/gateway.yaml` regenerated). Checked live: a follow-up streamed word by word, 499 + 60 tokens
- [x] Write the Evaluator agent: a per-dimension score from 0 to 100, notes, and a signal of follow_up, next_topic or end, saying what should have happened, for the report (D83). `agents/interview/evaluator.py`: one call per topic, answers tagged by turn seq, score schema built from the rubric (a missing dimension or a score outside 0–100 is sent back once), grades for answers it wasn't given are dropped; `overall_score` is the mean in code (D93). Unit-tested; first live run comes with the terminal dev script
- [x] Summarise the history: keep the current topic's turns word for word and fold each finished topic into a running summary (~150 tokens) with the new `summarizer` role (D94, D95). `agents/interview/history.py` (`fold_topic`, plus `conversation`, shared with the Evaluator); prompts `summarizer_*.md`; role in `gateway/models.yaml`. A failed or empty call keeps the old summary plus the topic's title, so the interview goes on. Unit-tested; first live run comes with the terminal dev script
- [x] Use fixed templates, not the model, for the greeting, "next question" transitions and the closing message. A `messages:` section in `interview.yaml` (D96) with 3 wordings each, one picked at random (D97); placeholders checked at load (an opener must carry `{question}`); said with `InterviewConfig.messages.say(kind, ...)`
- [x] Write the interview graph (`graph.py`, part 2): the Interviewer loop, with the Evaluator run once at the end (D21), and checkpointing. Plan (cached per commit) → greet → (wait → respond → follow-up | next topic)* → close → evaluate. Waits for answers with `interrupt()` (D98); checkpoints in Postgres via `AsyncPostgresSaver`, tables made by its `setup()` (D99). Text for the candidate goes out on the custom stream. Tested end to end with fakes, including resuming from a new graph; a Postgres resume test runs when `VECTOR_DATABASE_URL` is set
- [x] Log tokens used per role per interview, to check the ~30–40k target. `tokens` in the state is summed per role across nodes; the `interview_done` progress event logs it with the total
- [x] Add a dev script for a text interview in the terminal. Written (`agents/scripts/interview_local.py`, resumable with `--thread`). First live run on this repo, 16 Dec 2026: full interview, resume from a checkpoint and the Evaluator all work, but it used **42,514 tokens** (interviewer 19,902, evaluator 11,690, planner 7,480, summarizer 3,442), inflated by follow-ups after "idk" answers. Accepted as done (D106)
- [x] Question style follows the level (D104): `junior` asks about understanding, `senior` about code detail; update the Planner and Interviewer prompts per level and the rubric's level descriptions, bumping `rubric.yaml` `version`. The text per level lives in a `question_style:` section of `interview.yaml` (all three levels required at load) and fills a `{style}` placeholder in `planner_user.md` and `interviewer_user.md`; rubric `junior`/`mid` grounding reworded, `version: "2"`
- [x] Register `Plan`, `RepoProfile` and `Evaluation` with the checkpoint serializer (`allowed_msgpack_modules`); LangGraph warns that loading unregistered types from a checkpoint will be blocked in a future version, which would break resuming. `graph.checkpoint_serde()` (nested models are rebuilt by pydantic, so the three top-level classes are enough); used by `interview_local.py` and the Postgres resume test, with a round-trip test that checks no warning is logged
- **Done when:** a full text interview about a real repo runs in the terminal, can resume from a checkpoint, and uses at most ~40k Groq tokens. Passed 16 Dec 2026 at 42.5k tokens, accepted as ~40k (D106).

### AI Phase 5: Report agent ✅ (2026-12-16)
Built in parallel with Phase 4 by a teammate (D74). The Report agent reads the Evaluator's output, so agree its shape with Phase 4 first.
- [x] **Decide:** the shapes shared with Phase 4 (plan topic, transcript turn, evaluation) and where they live: reused in place (D108)
- [x] **Decide:** whether overall and per-area scores are computed in code or written by the model: code (D109); file references checked against shown snippets (D110)
- [x] Write the Report agent: overall and per-area scores, summary, strengths, and suggestions tied to file and line ranges with a priority. `agents/interview/report.py`: scores are means in code (D109); one `report` call writes the rest; a suggestion cites a snippet id and keeps its file and lines only inside that snippet (D110); caps in `interview.yaml` `report:`. A `report` node after `evaluate` in the interview graph; the dev script prints it. Unit-tested
- [x] Make the output match the `reports` and `report_suggestions` tables (`Report` and `Suggestion` models)
- **Done when:** the terminal interview ends with a report like that. Passed 16 Dec 2026: a 2-topic interview ended with overall 31, architecture 62, security 0, 3 strengths and 5 suggestions, all with valid file and line ranges; 22,983 tokens in total (report 2,263)

### AI Phase 6: service integration (Redis and HTTP) ✅ (2026-12-20)
The ingest half (Redis, contracts for jobs and events, worker, publisher, tests) is built now, alongside Phase 4 (D75). The interview endpoints and the evaluator queue wait for Phase 4.
- [x] **Decide:** Redis client and server: redis-py + Valkey (D76)
- [x] **Decide:** schemas: Pydantic models exported to JSON Schema in `contracts/`, with a drift test (D77)
- [x] **Decide:** results reach Go on a durable result stream; progress on pub/sub (D78)
- [x] **Decide:** reclaim after 5 min, dead-letter after 3 deliveries, one channel per job `events:job:<id>` (D79)
- [x] Add a Valkey service to `infra/compose.yaml` with AOF persistence turned on
- [x] Write the job and event models and export them to `contracts/jobs/` and `contracts/events/`, with a drift test (D77)
- [x] Add the Redis settings (URL, stream, group and channel names, idle time, max attempts) to the agents config
- [x] Write the event publisher: progress on pub/sub, done and failed also on the result stream (D78)
- [x] Write the ingest worker: XREADGROUP, validate the job, read the clone at `<workspace>/<repo_id>/<commit_sha>` (D100), run the ingest graph under a per-commit advisory lock (D107), XACK; XAUTOCLAIM and the dead-letter stream (D79)
- [x] Add integration tests against a real Valkey
- After Phase 4: `contracts/openapi/agents.yaml`, the internal HTTP API (StartInterview, SubmitTurn, GetReport, SSE), question-token events, and the evaluator queue below
- [x] After merging `upstream/main`: move `graph.py`, `state.py` and the interview graph into `agents/graph/` and fix every import, on a `refactor/` branch (D103). Split by graph: `graph/ingest.py`, `graph/interview.py`, `graph/state.py`, empty `__init__.py` (D111)
- [x] **Decide:** report in the background with an event (D112), daily-limit retry from the checkpoint (D113), two processes (D114), no auth on the internal API (D115)
- [x] Write the internal HTTP API: StartInterview, SubmitTurn and GetReport, with SSE streaming. `agents/server.py` (`python -m agents.server`): `POST /interviews`, `POST /interviews/{id}/turns`, `GET /interviews/{id}/report`, plus `POST /interviews/{id}/retry` for a run that failed part way. SSE events `delta`, `done` (`ended`), `error`. Spec in `contracts/openapi/agents.yaml` (drift test). Unit-tested on the real interview graph with fakes
- [x] Queue evaluator calls that hit the daily limit (the gateway's "daily limit, retry after" error) on a Redis Stream, and run them once the limit resets (D37). Written: `agents/jobs/finisher.py` writes every report from the `interviews:finish` stream and re-queues with `retry_at` on a 429 (D112, D113); events `report_ready` / `report_delayed` / `report_failed` in `contracts/events/interview_event.json`. Tested against a real Valkey (`tests/jobs/test_finisher.py`)
- **Done when:** a job added by hand to the stream is ingested, and its events show up on pub/sub. Passed 20 Dec 2026: a job for a copy of `ai/common` was ingested (26 chunks, 3 modules, 4,959 analyzer tokens); `ingest_started` through `succeeded` arrived on `events:job:<id>`, the result was on `jobs:ingest:results`, and nothing was left pending

### AI Phase 7: voice ✅ (2026-12-25)
- [x] **Decide:** STT engine and TTS engine: local faster-whisper `small.en` (D117) and local Piper `en_US-lessac-medium` (D118), GPL accepted (D119); raw-body `/transcribe` and JSON `/speak` (D120)
- [x] Write the STT adapter (`transcribe()`) and the TTS adapter (`speak()`). `gateway/adapters/stt.py` (faster-whisper, loaded at startup; PyAV decodes any format to 16 kHz and stops past `max_audio_s`, so a small file can't expand into gigabytes) and `adapters/tts.py` (Piper, WAV out; the voice is downloaded once, since Piper's downloader has no timeout). Roles `stt` and `tts` in `models.yaml`; `POST /transcribe` (raw body) and `POST /speak` (D120); health reports both. Unit-tested with stub models
- **Done when:** an audio file is transcribed and a question is spoken, both through the gateway. Passed 25 Dec 2026: `/speak` read an interview question (197 KB WAV, ~1.7-3.5 s), and `/transcribe` returned it word for word from both the WAV and an Opus/WebM copy; garbage audio got 422 `invalid_audio`

### AI Phase 8: quality and observability ✅ (2026-12-25)
- [x] ~~Add the hardware profile and the GPU scheduler~~: dropped, no GPU (D17); a slower live turn during an ingest is accepted (D121)
- [x] **Decide:** what the evals measure: a `judge` role scores questions, and repeated Evaluator runs measure grading consistency (D122); judge model `qwen/qwen3.8-27b` (D123, superseded by D127); ~35k tokens per run (D124)
- [x] Add evals (`evals/`) to measure question quality and grading consistency. `agents/scripts/run_evals.py` runs the retrieval eval, a fresh 3-topic plan, 3 follow-up cases and the `judge` (`agents/evals.py`, prompts `judge_*.md`), then grades 4 recorded answers 3 times each against bands; cases in `agents/evals/interview.yaml`. Unit-tested with stubs
- [x] Fix found on the first eval run: ingest failed with a 413 because `docs/decision.md`'s long rows made a 22k-char chunk. Chunks are now also capped at `max_chars: 8000` (D129)
- [x] Add structured logs, request IDs and global error handling to the Python services (`ai/common`, D60–D63)
- [x] **Decide:** observability tools for metrics and LLM traces: Arize Phoenix over OpenTelemetry (D125), metadata only (D126)
- [x] Add LLM tracing. `gateway/tracing.py`: a span per chat, stream, embed, transcribe and speak call with role, model, fallback, tokens, sizes and request id (D126), exported over OTLP/HTTP when `OTEL_EXPORTER_OTLP_ENDPOINT` is set; Phoenix in `infra/compose.yaml` without auth (D128). Unit-tested with an in-memory exporter
- **Done when:** the evals run in one command, and model calls show up as traces in Phoenix (D121). Passed 25 Dec 2026: one `run_evals.py ..` run used 34,614 tokens (planner 9,808, interviewer 2,417, judge 3,976, evaluator 18,413). Questions averaged 4.44/5 over 6 (lowest 4.0). Grading put 12/12 runs in band, mean stdev 2.2. Retrieval MRR 0.71. Phoenix received spans for every role with no prompt text

### AI Phase 9: improve AI performance (after Phase 8)
Retrieval on pgvector scores MRR 0.75 on `agents/evals/retrieval.yaml` (D72, D73), and 0.71 on the full tree on 25 Dec 2026 (with `teaching/` gone and the 8000-char cap, D129; "how are vector and keyword search results merged" and "how is a source file split" now miss, their file's header chunk ranking first): two cases find the right file but rank its header chunk above the function, and "how is the retry-after header read" comes 2nd. Measure every change with `agents/scripts/eval_retrieval.py` on a tree without `teaching/`.
- [ ] **Decide:** add a reranker (cross-encoder such as `bge-reranker-base`, ~280 MB) in the gateway behind a `POST /rerank` endpoint, run on the top fused candidates. Test it in a scratch script first. Upstream rejected it in D57 as a second model and slower (~1-3 s per search on CPU)
- [ ] **Decide:** real BM25 for the keyword half (Postgres extension such as ParadeDB `pg_search`, so a different Postgres image) instead of `ts_rank`. Length-normalized `ts_rank` (normalization 1) only reached MRR 0.75
- [ ] **Decide:** a stronger embedding model (such as `bge-base`): better vectors, ~3× slower on CPU, every repo re-ingested
- [ ] Rank a file's header chunk (docstring and imports, no symbol) below its functions, or embed it differently, and measure
- [ ] The Interviewer moves to the next topic when the candidate is stuck (D106): after "I don't know" or an empty answer it still used both follow-ups (first live run, 16 Dec 2026), though its prompt says to move on after one hint
- [ ] Tune STT speed: on `ANSHIKA` a 4.5 s answer takes 6-9 s to transcribe with `beam_size` 5 (first live run, 25 Dec 2026). Options to measure: `beam_size` 1, `cpu_threads`, `base.en` (D117)
- [ ] Then run a fresh text interview with real answers (`interview_local.py`) and check it stays under 40k tokens (D106)
- [ ] Note: another vector database (Qdrant, FAISS) does not help ranking: pgvector search is already exact, and FAISS has no keyword search or commit filter. Qdrant's built-in BM25 equals the `pg_search` option above
- **Done when:** MRR on the retrieval eval is at or above 0.80, with search latency still acceptable for live interview turns.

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
