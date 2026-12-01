# Progress

Last updated: 2026-12-01

Visual ecosystem map: [`docs/04-ecosystem.md`](./04-ecosystem.md) — Mermaid diagrams for the system, task lifecycle, provider/tool boundary, data model, roadmap, and runtime topology. Technical design: [`docs/03-tech-design.md`](./03-tech-design.md).

Legend: `[x]` done · `[~]` in progress · `[ ]` not started

## Current phase

**Phase 6 — Provider profiles and local model transport**

Goal: run orchestration from the host without Herdr while keeping one approval-gated tool loop for free OpenCode models, direct chat APIs, and Ollama. **Phase 6 is complete and committed** as `c7fe28b`; the catalog and disabled-profile pass adds model discovery and opt-in probing. Automated checks pass with **114 tests** (1 skipped live test, 1 warning) and **7/7** self-checks. Docker core/API/dashboard is healthy at `http://127.0.0.1:8765/health`. Live Herdr control and human pilot decisions remain intentionally manual.

- [x] `src/cos/runtime/providers.py` adds `custom`, `openai`, `ollama`, `opencode-console`, `opencode`, `claude`, `copilot`, and `google` profiles behind one `CompletionClient` interface
- [x] `cos provider list`, `cos provider models`, `cos provider use`, and `cos provider check` expose non-secret provider setup
- [x] Model IDs come from the live `opencode models` catalog; `--all` bypasses profile-prefix filtering
- [x] Free-model labeling derives from the `opencode/*` namespace instead of a duplicate hardcoded set
- [x] `copilot`, `google`, and `claude` are defined but disabled; `provider use`, runtime construction, and self-check reject disabled profiles
- [x] `OpenCodeCliClient` uses `opencode run --model <full-selector> --format json --title cos-protocol --archived` from `state/opencode/`
- [x] Generated `state/opencode/opencode.json` denies every OpenCode permission and overrides `build` with `steps: 1`
- [x] Free `opencode/*` models pass `cos provider check opencode`; host config uses `opencode/big-pickle`
- [x] `cos provider check opencode --probe` performs one live JSON round trip; `$env:COS_LIVE_TESTS='1'; uv run pytest -q -m live` covers the same path in the test suite
- [x] Direct Console inference for free-tier models is documented as HTTP `403`; CLI transport is the supported path
- [x] Dashboard Schedule uses a background job and polls `/jobs/{id}` so slow providers do not block the page
- [x] Docker Compose pins `COS_RUNTIME=auto`; the container has no OpenCode CLI or Herdr socket
- [x] Technical design, operations, protocol, README, and agent skills reflect the provider layer
- [x] Ecosystem map and this progress checklist follow the Platoric documentation convention
- [x] Test fixtures ignore host `.env.local` provider selection so plain `uv run pytest -q` stays deterministic
- [~] `TASK-0002` is in `Review`; approval remains a human decision and was not granted in this pass
- [~] Live Herdr checks still require a managed pane with `HERDR_ENV=1` and `HERDR_PANE_ID`
- [ ] Pilot operators decide review outcomes using the dashboard or CLI

### Phase 5 — Evaluation and learning (committed)

- [x] `TASK_EVALUATED` audit events, numeric scores, and grades come from structured validation evidence
- [x] `task.validation.evaluation` stores `task_evaluation.v1` records
- [x] Sanitized project memory keys `eval-<TASK>` feed later task packets
- [x] Reviewer note text is never persisted in memory or review events; only presence affects score
- [x] `cos selfcheck` writes bounded JSON reports and passes 7/7 local checks
- [x] Dashboard Evaluation card shows scores, recent outcomes, and recurring lessons

### Phase 4 — Interfaces and in-app orchestration (committed)

- [x] Full Typer CLI tree for `task`, `project`, `agent`, `pm`, `memory`, `budget`, `approval`, `event`, `monitor`, `provider`, `eval`, and `ui`
- [x] FastAPI endpoints for state, tasks, jobs, PM, schedule, approvals, memory, budgets, evaluation, and self-check
- [x] Server-rendered dashboard at `/ui` with project view at `/ui?project=<id>`
- [x] Simplified dashboard flow: **Create task → Schedule → Review → Done**
- [x] Scoped tools: `list_files`, `read_file`, `write_file`, `replace_text`, and allowlisted `run_command`
- [x] Pending tool runs persist under `state/tool_runs/` and resume only after a human decision
- [x] Pilot repos stay read-only with respect to git operations

### Phase 3 — Multi-project operations (committed)

- [x] Persistent PM agent per project and per-project specialist instances
- [x] Run/minute/token budgets with pre-assignment enforcement
- [x] Four memory scopes with Markdown projection
- [x] Strict result validation with path containment and evidence requirements
- [x] Worktree/container isolation plans recorded as advisory packet data
- [x] Dependency- and capacity-aware scheduler
- [x] Herdr socket monitor with `events_lost` reconciliation

### Phase 2 — Foundation (committed)

- [x] SQLite source of truth with 19 SQLAlchemy tables and Alembic migrations
- [x] Event/audit log and `task_machine` as the only transition authority
- [x] Deny-by-default permission rules and human-only approval decisions
- [x] Validated `MessageEnvelope`, `TASK_COMPLETED`, and `PM_PLAN` JSON contracts
- [x] `RuntimePort` guard so control commands cannot escape a managed Herdr pane

## Verification

```powershell
uv run pytest -q                          # 114 passed, 1 skipped, 1 warning
uv run cos selfcheck                      # 7/7 local checks
uv run cos provider check opencode        # live catalog and prefix match
uv run cos provider check opencode --probe  # one live JSON round trip
$env:COS_LIVE_TESTS='1'; uv run pytest -q -m live  # opt-in live provider test
uv run alembic upgrade head               # baseline + agent capacity migration
docker compose config --quiet
```

Inside a Herdr pane, additionally confirm:

1. `herdr integration install opencode` succeeds.
2. `cos project add` creates a workspace and per-project agents.
3. `cos task assign` writes a task packet and the agent writes a result file.
4. `cos task collect` validates the result and moves the task to `Review`.
5. `cos task review --approve` completes the task.
6. `cos monitor --once` reports event stats without `events_lost`.

## Known constraints

- No GitHub remote, push, Actions, or pilot-repo git mutation.
- `.env.local` is ignored; API keys and personal data are never committed.
- The container has no OpenCode CLI; Compose pins `COS_RUNTIME=auto`.
- `COS_MODEL_NAME` must be a full selector such as `opencode/big-pickle`; `opencode/qwen2.5-coder` is unavailable.
- Free-tier Console chat models cannot be called directly through chat completions.
- Herdr is an optional transport, not a sandbox or approval authority.
- Live Herdr behavior is intentionally not automated.

## Environment notes

- Working directory: repository root; all paths in this document are relative
- Python 3.12 through `uv`; Windows PowerShell plus Git Bash/WSL launcher aliases
- Local state: `state/db/cos.db`, `state/memory/`, `state/results/`, `state/opencode/`
- Sibling pilot repositories `restaurant_management` and `stock_trader` are registered as work directories only

## Session log

### 2026-12-01 — Catalog-driven providers and opt-in probes

- Added `enabled` to `ProviderProfile`; `copilot`, `google`, and `claude` are defined but disabled until auth and live catalogs are verified.
- Added `google` and corrected `copilot` to a model present in the current catalog; `claude` has no default because no `anthropic/*` models are discovered locally.
- Added `ModelCatalog` and `get_model_catalog`; `provider models --all` exposes the unfiltered OpenCode catalog.
- Removed the hardcoded free-model set; free status now derives from the `opencode/*` namespace.
- Added `provider check --probe` for one live JSON round trip, with `--force` required for disabled profiles.
- Added offline tests for disabled profiles, catalog filtering, prefix normalization, probe success/failure, and model mismatches; added an opt-in `live` pytest marker gated by `COS_LIVE_TESTS=1`.
- Verified `provider check opencode --probe` against `opencode/big-pickle`; the live catalog rotated during the pass, confirming why discovery must stay dynamic.

### 2026-12-01 — Documentation consistency pass

- Rewrote the README in the Platoric convention: status blockquote, stack table, quick start, launcher, scripts, repository layout, verification, and documentation list.
- Added the Mermaid ecosystem map and this progress checklist as living supporting docs.
- Updated the technical design, architecture review, and agent skills so counts, provider names, and runtime wording agree with the code.
- Confirmed the documentation remains local-only and contains no secrets or pilot-repo changes.

### 2026-11-28 — Provider profiles and documentation pass

- Added provider profiles and free OpenCode CLI transport in `c7fe28b`.
- Verified `uv run cos provider check opencode` with 11 free models.
- Scheduled a read-only task through `opencode/big-pickle`; result validation passed with no files changed and the task left in `Review`.
- Updated operations and protocol docs for provider commands, transports, and failure modes.
