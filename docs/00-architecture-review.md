# Chief of Staff AI — Architecture Review and Build Status

Last updated: 2026-12-01

> **Status:** All phases are implemented and committed in local history. The provider layer landed in `c7fe28b`; the catalog pass adds model discovery, disabled optional profiles, and opt-in live probes. Automated checks pass with **114 tests** (1 skipped live test, 1 warning) and **7/7** self-checks. Docker core/API/dashboard is healthy and the host launcher is configured for the free `opencode/big-pickle` model. No remote is configured. See [`docs/05-progress.md`](./05-progress.md) for the live checklist, [`docs/03-tech-design.md`](./03-tech-design.md) for architecture, and [`docs/04-ecosystem.md`](./04-ecosystem.md) for the visual map.

## Environment findings

- Herdr 0.9.5 is installed locally; its CLI is JSON-friendly and remains an optional transport behind `RuntimePort`.
- Herdr has no MCP support (0 mentions in full docs). MCP, if used, is exposed by this app.
- OpenCode CLI is on PATH and is the transport for free `opencode/*` models; Claude and Copilot are reachable through OpenCode auth.
- Python 3.12.16 is available through `uv`; Python is not on PATH directly.
- Local-only constraint: no git remote, no push, no GitHub Actions; pilot repos are registered work directories and are untouched.

## Architecture

Deterministic Python core owns state, transitions, approvals, budgets, and audit. A Global CoS agent is the conversational interface and calls the core through tools. In-app `ModelRuntime` is the primary execution path; Herdr is optional behind a `RuntimePort`; SQLite is the source of truth. Results are exchanged through validated JSON files, not terminal scraping.

The control plane is split into layers:

| Layer | Responsibility | Key module |
| --- | --- | --- |
| Domain | Task state machine, enums, Pydantic envelopes | `src/cos/domain`, `src/cos/schemas` |
| Persistence | SQLAlchemy models, Alembic migrations, friendly IDs | `src/cos/db`, `migrations` |
| Governance | Permission rules, approvals, expiry, human decisions | `services/governance.py` |
| Orchestration | Task lifecycle, context packets, result collection | `services/orchestrator.py` |
| Planning | Inbox triage and deterministic/agent PM decomposition | `services/pm.py` |
| Scheduling | Dependency refresh, role selection, capacity limits | `services/scheduler.py` |
| Runtime | Herdr adapter, model runtime, provider profiles, scoped tools, socket client | `src/cos/runtime` |
| Observation | Event monitor with `events_lost` recovery | `services/monitor.py` |
| Evaluation | Self-check, scoring, and sanitized learning memory | `services/evaluation.py`, `services/selfcheck.py` |
| Interfaces | Typer CLI, FastAPI API, server-rendered dashboard | `cli.py`, `main.py`, `ui.py` |

## Decisions

- Two existing repos are the first pilot projects; only their file trees are inspected, never their git state.
- Specialist agents are per-project instances to guarantee context isolation.
- Approval gate exists from Phase 1 (deny by default for high-risk actions).
- CLI wrappers first; raw socket events are implemented behind `EventSourcePort`.
- Agents never decide approvals; `decide_approval` rejects agent names as `decided_by`.
- Herdr is not a security sandbox: isolation plans are advisory and explicit.
- Event pushes are signals only; results are read from validated `TASK_COMPLETED` files.
- Provider profiles share one `CompletionClient` interface; free-tier `opencode/*` models require the OpenCode CLI profile.
- Docker Compose pins `COS_RUNTIME=auto` because the container has no OpenCode CLI; `./app local` is the provider-backed path.
- The dashboard flow is deliberately short: **Create task → Schedule → Review → Done**.

## Build status — all phases complete

The user asked to build all phases before review. The following are implemented and covered by tests (**95 passing, 1 deprecation warning**):

- **Phase 1 — Foundation:** SQLite schema (19 tables), Alembic baseline, event/audit log, task state machine, CLI, minimal API, runtime guard, project-scoped packets, result validation, approvals, daily brief.
- **Phase 2 — Multi-project operations:** per-project PM and specialists, budgets with run/minute/token accounting, four-layer memory with Markdown rendering, strict result validation, worktree/container isolation plans, dependency- and capacity-aware scheduler, monitor with Herdr socket client and `events_lost` recovery.
- **Phase 3 — Interfaces:** full CLI command tree (`task`, `project`, `agent`, `pm`, `memory`, `budget`, `approval`, `event`, `monitor`, `ui`), expanded FastAPI endpoints, server-rendered dashboard at `/ui`.
- **Phase 4 — In-app model runtime:** provider-neutral tool loop with scoped reads, approval-gated writes/commands, diff evidence, pausing/resume, automatic result collection, and provider profiles including free OpenCode CLI transport.
- **Phase 5 — Evaluation and learning:** local self-check report, `TASK_EVALUATED` events, numeric scores, sanitized project memory, dashboard Evaluation card.
- **Phase 6 — Handoff:** formal technical design with Mermaid diagrams in `docs/03-tech-design.md`, ecosystem visual index in `docs/04-ecosystem.md`, progress checklist in `docs/05-progress.md`, operational guide in `docs/01-operations.md`, protocol/API guide in `docs/02-protocol-and-api.md`, six project-scoped OpenCode skills under `.opencode/skills/`, and a Docker image with `./app start` launcher.

Live verification from inside a Herdr pane is still required (see the operations guide); the current session lacks `HERDR_ENV=1`. `TASK-0002` is in `Review` and intentionally awaits a human decision; no approval was granted in this pass.
