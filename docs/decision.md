# IntervIQ: decision log

Every decision made on this project, of every type: process, architecture, stack, data, models, infra, privacy, UX.
Coding agents **add a row here as soon as a decision is made**, in the same change that records it in project.md / task.md.

How to add an entry:
- Give it the next ID and today's date (YYYY-MM-DD), and put it under the matching category.
- Write the choice, the options that were considered, and the reason (or the tradeoff that was accepted).
- **By** is who made it. Claude never decides alone (rules.md §8), so a Claude suggestion is recorded only once Akshat agrees.
- Never delete a row. If a decision changes, add a new row, and mark the old one `Superseded by D<n>`.
- Open questions are not decisions. They stay under "Still open" in project.md until they are made.

## Process

| ID | Date | Decision | Options / reason | By |
|----|------|----------|------------------|----|
| D1 | 2026-12-01 | Claude doesn't make design decisions. Every unmade choice is listed with options and tradeoffs for Akshat to pick. | Keeps Akshat in control of the design. | Akshat |
| D2 | not recorded | Coding agents never run `git` or `gh`. They write the exact commands and Akshat runs them. **Superseded by D33.** | Akshat is learning Git through the project and owns the repo history. | Akshat |
| D33 | 2026-12-05 | Coding agents may run git commands themselves, **except `commit` and `push`**, which Akshat always runs. | Replaces D2. Saves round trips on read-only and staging commands (status, log, fetch, add), while Akshat still controls what enters the history and what leaves the machine. | Akshat |
| D3 | 2026-12-04 | Keep this file, `docs/decision.md`, as the log of every decision. Agents update it automatically. | Decisions were scattered across project.md and task.md. | Akshat |
| D26 | 2026-12-04 | Branch names follow `type/short-description` (feat, fix, docs, chore, refactor, test). Commits follow Conventional Commits. See [git-workflow.md](git-workflow.md). | Other options: `type/area/desc` and `type/issue-id-desc`. This is the most common style, and it matches the commit types. | Akshat |
| D27 | 2026-12-04 | One concern per branch and PR. Docs and code go in separate PRs. | Other option: one PR per phase (large, mixed, hard to review). Small PRs are easier to review and to revert. | Akshat |
| D37 | 2026-12-06 | Queuing evaluator calls made during a daily limit moves from AI Phase 1 to AI Phase 6 (Redis Streams). In Phase 1 the gateway raises a clear "daily limit, retry after &lt;time&gt;" error. | Other option: an in-memory queue in Phase 1 (lost on restart, replaced in Phase 6). Avoids throwaway code. | Akshat (Claude suggested) |
| D40 | 2026-12-06 | Commits and PRs never carry an AI `Co-Authored-By` line. The 5 existing commits that had one were rewritten without it and `main` was force-pushed. | Other options: keep adding the line, or stop adding it but leave the old commits (no force push). The line made GitHub list `claude` as a contributor, and Akshat wanted it gone. Cost: every commit from the first of the five onward has a new ID, and every clone had to reset to the new `main`. | Akshat |
| D28 | 2026-12-04 | PRs are merged with **squash and merge**. | Other options: rebase and merge, or a merge commit. Akshat asked for the production default, and Claude suggested squash, the common choice for short-lived branches: one clean commit per PR on `main`. | Akshat (Claude suggested) |

## Structure and architecture

| ID | Date | Decision | Options / reason | By |
|----|------|----------|------------------|----|
| D4 | 2026-12-01 | Top-level folders are `frontend/`, `backend/` and `ai/`. They replace `apps/`. | Clearer split by area. Contents unchanged. | Akshat |
| D5 | 2026-12-01 | Browser app: Next.js (App Router, TypeScript). | v1 had "Next.js or React". | Akshat |
| D6 | 2026-12-01 | Relational DB: Postgres. Only the Go backend writes to it. | v1 had "SQLite or Postgres". | Akshat |
| D7 | 2026-12-01 | Job queue: Redis Streams. Live events: Redis pub/sub. Job status lives in Postgres. Turn on AOF persistence. | Redis was already kept for pub/sub, so all messaging stays in one place with lower latency, for about 30 lines of retry code. Postgres as the queue would only win if Redis were dropped. | Akshat |
| D8 | 2026-12-01 | Go clones repos into `data/workspace`. Python only reads them. | v1 had the ingest worker cloning. | Akshat |
| D9 | 2026-12-01 | Go ↔ Python talk over HTTP (SSE for streaming), specified in `contracts/openapi`. | Replaced `.proto` / gRPC (v1 had "HTTP or gRPC"). | Akshat |
| D10 | 2026-12-01 | The voice relay lives in Go. | Go already owns the session and the socket. | Akshat |
| D11 | 2026-12-01 | The hardware profile lives in the Model Gateway, not Go. | It belongs next to the model code. | Akshat |
| D29 | 2026-12-04 | The uv workspace root is `ai/`, not the repo root. `ai/pyproject.toml`, `ai/uv.lock`, `ai/.python-version` (Python 3.12, to match `ANSHIKA`) and `ai/.venv` all live there, and the members are `gateway` and `agents`. | Other option: the repo root, as first planned in project.md. Python is only used in `ai/`, so the root stays free of Python files. Side effect: `packages/contracts-py` must move under `ai/`, because uv workspace members must be inside the root (still open). | Akshat |

## Tooling

| ID | Date | Decision | Options / reason | By |
|----|------|----------|------------------|----|
| D30 | 2026-12-05 | Python lint and format: **ruff**. Python tests: **pytest**. | Other options: ruff + pytest + mypy (adds a type checker, slower checks; can be added later), or black + flake8 + isort + pytest (four tools that ruff replaces). Fewest tools that cover lint, format and tests. | Akshat (Claude suggested) |
| D34 | 2026-12-06 | Gateway HTTP server: **FastAPI + uvicorn**. | Other options: Starlette (lighter, but validation and OpenAPI by hand) or the standard library (no async or SSE helpers). Production standard; pydantic validation, SSE, and generated OpenAPI that can feed `contracts/openapi/gateway.yaml`. | Akshat (Claude suggested) |
| D35 | 2026-12-06 | The token budget counts prompt tokens with **tiktoken** (o200k encoding), and corrects itself from Groq's `x-ratelimit-*` headers after each call. | Other option: estimate characters / 4 (no dependency, less exact). tiktoken is close to gpt-oss's real tokenizer. | Akshat |
| D31 | 2026-12-05 | Dev tools are declared once, as a `dev` dependency group in `ai/pyproject.toml`, with one `[tool.ruff]` and one `[tool.pytest.ini_options]` there, shared by `gateway` and `agents`. | Other option: each package lists its own dev tools and config (duplication). uv installs the `dev` group by default, and ruff uses the root config for members that have no `[tool.ruff]`. | Akshat (Claude suggested) |

## Data

| ID | Date | Decision | Options / reason | By |
|----|------|----------|------------------|----|
| D12 | 2026-12-01 | 10 tables, including `users` (a single local user in v1). | Grew from the 9 proposed tables. | Akshat |
| D13 | 2026-12-01 | A repo with interviews can't be deleted. A separate "delete with history" action removes everything in one transaction. | Protects history by default. This default can still be changed. | Akshat |

## Models and providers

| ID | Date | Decision | Options / reason | By |
|----|------|----------|------------------|----|
| D14 | 2026-12-01 | Groq is a provider option. It sits behind the Model Gateway, and its keys go in `.env`. | Free tier, fast. Groq serves chat, STT and TTS, but has no embeddings endpoint. | Akshat |
| D15 | 2026-12-01 | Embedder: local sentence-transformers, in-process in `ai/gateway`. CPU-only PyTorch, load the model once, encode in batches, never `trust_remote_code`. | Also considered: Ollama `nomic-embed-text` and fastembed (ONNX). | Akshat |
| D16 | 2026-12-01 | Local models run on `ANSHIKA`. Since D17, that is only the embedder. | Neither machine has a usable GPU, and `ANSHIKA` already has the toolchain. | Akshat |
| D17 | 2026-12-04 | **No local LLM.** No Ollama, llama.cpp or vLLM. Every LLM role uses Groq. Embeddings stay local (D15). | CPU-only machines are too slow for live turns (~4–8 tokens/s). This removes the local LLM runtime and the local fallback model from the plan. | Akshat |
| D18 | 2026-12-04 | Groq LLM: `openai/gpt-oss-120b`. | Other option: `llama-3.3-70b-versatile`. gpt-oss-120b is stronger at code and has 200k tokens/day, but only 8k tokens/min. | Akshat |
| D19 | 2026-12-04 | Two Groq API keys. Key A: Interviewer. Key B: Planner, Evaluator and Report. | Other option: one key. Two keys double the limits. **Risk accepted:** two accounts may break Groq's terms. **Superseded by D38.** | Akshat |
| D38 | 2026-12-06 | **One Groq API key** (`GROQ_API_KEY`), from Akshat's own account, for every role. | Replaces D19. Groq's AI policy bars exceeding rate limits "by registering multiple accounts or orchestrating usage between multiple organizations", which covers using a friend's key too. All roles now share one account's limits (8k tokens/min, 200k tokens/day on gpt-oss-120b). Each role still names its key env var in `models.yaml` (D23), so a paid key can be swapped in later by config. | Akshat |
| D20 | 2026-12-04 | When a key hits its daily limit, the role falls back to a smaller Groq model that has its own daily limit. Which model is still open. | Other options: pause and resume after the reset, or switch to the other key. Quality is lower while the fallback is active. | Akshat |
| D21 | 2026-12-04 | Score answers once, at the end of the interview. | Other option: after each turn (live feedback, ~2x tokens per turn). Scoring at the end stays under 8k tokens/min. Who decides follow-ups during the interview is now open. | Akshat |
| D22 | 2026-12-04 | Embedding model: `bge-small-en-v1.5`. | Other options: `all-MiniLM-L6-v2` (only 256 tokens, cuts chunks) and `bge-base-en-v1.5` (~3x slower). It is small and fast, with 512 tokens of input. | Akshat |
| D23 | 2026-12-04 | Provider, model, params and key are chosen **per role** in `models.yaml`. | Other option: one global switch. Per role is needed for the two-key split (D19, since replaced by one key in D38) and the per-role fallback (D20). | Akshat |
| D32 | 2026-12-05 | Groq gets **its own adapter** in `ai/gateway`, built on the official `groq` SDK. | Other option: one OpenAI-compatible remote adapter configured for Groq (any compatible provider by config, but more general than needed, and Groq-specific parts still need custom code). Groq is the only LLM provider (D17), and its own adapter reads Groq's rate-limit headers directly for the token budget, 429 retries and daily-limit fallback. | Akshat (Claude suggested) |
| D39 | 2026-12-06 | Models per role (from the Phase 1 benchmark): **`openai/gpt-oss-120b` for every role**, fallback `gpt-oss-20b`. Interviewer: `max_completion_tokens` 512 (was 1024), reasoning low. Report: reasoning **low** (was medium). Planner and Evaluator unchanged (2048, medium). | Other options: 20b for the planner (3x faster, weaker questions) or 20b for every role (got a fact backwards when grading, and used *more* completion tokens). Akshat asked for the choice that saves tokens without losing quality. 120b was as cheap or cheaper in tokens and more accurate. Low reasoning cut the report's tokens by ~21% with the same quality. The interviewer's replies used ~40 tokens, so the lower cap lets more live turns fit in the per-minute budget. | Akshat (Claude chose, on request) |
| D36 | 2026-12-06 | Daily-limit fallback model (D20): `openai/gpt-oss-20b`. | Other options: `llama-3.1-8b-instant` (fast, but weaker and no `reasoning_effort`) and `qwen/qwen3-32b` (different output format). Same family as gpt-oss-120b, so prompts, JSON output and `reasoning_effort` work unchanged. | Akshat (Claude suggested) |

## Privacy and UX

| ID | Date | Decision | Options / reason | By |
|----|------|----------|------------------|----|
| D24 | 2026-12-04 | Show a visible note that repo code is sent to Groq. There is no accept step. | Other options: a notice the user must accept, or no warning. | Akshat |

## Docs and diagrams

| ID | Date | Decision | Options / reason | By |
|----|------|----------|------------------|----|
| D25 | 2026-12-01 | Diagram style: dark fills with white text. Components dark blue, gateway dark purple, Redis dark red, storage dark green, open decisions dark amber with dashed borders. Direct arrows, layers as bands with numbered steps read top to bottom. | Akshat's preferred style. | Akshat |
