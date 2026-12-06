# IntervIQ: Git workflow

How Akshat and Anshika work together. The decisions behind it are D26–D28 in [decision.md](decision.md).

## Remotes
- `upstream` is Anshika's repo, `anshikaraj08/IntervIQ`. It is the source of truth. Nobody pushes to it directly: changes only land through Pull Requests.
- `origin` is your fork. Push your branches here.

## Branches
- `main` always matches `upstream/main`. Never commit directly on `main`.
- Each task gets a short-lived branch, made from an up-to-date `main`. Delete it after it's merged.
- Branch names follow `type/short-description`, in lowercase with hyphens:

| Type | Use for | Example |
|------|---------|---------|
| `feat` | new behaviour | `feat/gateway-groq-adapter` |
| `fix` | bug fixes | `fix/ingest-retry-loop` |
| `docs` | docs only | `docs/phase-0-decisions` |
| `chore` | setup, tooling, dependencies, config | `chore/ai-uv-workspace` |
| `refactor` | a code change with no behaviour change | `refactor/rag-chunker` |
| `test` | tests only | `test/gateway-registry` |

- **One concern per branch and PR.** Keep docs and code in separate PRs, and keep each PR small enough to review in one sitting.

## Commits
- Use [Conventional Commits](https://www.conventionalcommits.org):
  ```
  <type>(<scope>): <summary>

  <body: what changed and why, wrapped at 72 chars>

  <footer: BREAKING CHANGE: ..., Refs #<issue>>
  ```
  - **type**: `feat`, `fix`, `refactor`, `perf`, `test`, `docs`, `build` (dependencies, tooling), `ci`, `chore`.
  - **scope**: the area touched: `ai`, `gateway`, `agents`, `backend`, `frontend`, `contracts`, `docs`, `infra`.
  - **summary**: imperative mood ("add", not "added"), lowercase, no trailing period, at most 72 characters.
  - **body**: optional for trivial changes. Required when adding a dependency (say why, rules.md §5).
  - **breaking changes**: add `!` after the scope (`feat(contracts)!: ...`) and a `BREAKING CHANGE:` footer.
  - **no AI co-author lines**: never add `Co-Authored-By: Claude ...` (or any AI tool) to a commit or PR. GitHub would list the AI as a contributor (D40).
  - Examples: `docs(ai): record phase 0 decisions`, `chore(ai): add uv workspace`.
- Keep each commit small and focused. Never commit `.env`, `data/`, secrets or large binaries (rules.md §10).

## The cycle for every task
1. Sync: `git switch main`, then `git fetch upstream`, then `git merge --ff-only upstream/main`, then `git push origin main`.
2. Branch: `git switch -c type/short-description`.
3. Work and commit: `git add <files>`, then `git commit`.
4. Before pushing, catch up with upstream: `git fetch upstream`, then `git rebase upstream/main`.
5. Push: `git push -u origin <branch>`. After a rebase, use `git push --force-with-lease`. Only do this on your own branch.
6. Open a PR from `origin/<branch>` into `upstream/main`. The other person reviews it.
7. **Squash and merge**: the PR title becomes the commit on `main`, so give it a Conventional Commit title.
8. Clean up: delete the branch on GitHub and locally (`git branch -d <branch>`), then go back to step 1.

## Recommended GitHub settings (Anshika's repo)
- Branch protection on `main`: require a PR and 1 approval, block force pushes.
- Under Settings → General → Pull Requests, allow only "Squash merging" and turn on "Automatically delete head branches".
