# Chief of Staff AI — architecture review and build status

## Environment findings

- Herdr 0.9.5 installed locally; CLI is JSON-friendly and is the primary control surface.
- Herdr has no MCP support (0 mentions in full docs). MCP, if used, is exposed by this app.
- Pilot agent runtime: OpenCode (on PATH). Claude Code is not installed.
- Python 3.12.16 is available through `uv`; Python is not on PATH directly.
- Local-only constraint: no git remote, no push, no GitHub Actions; existing repos untouched.

## Architecture

Deterministic Python core owns state, transitions, approvals, budgets, and audit. A Global CoS coding agent is the conversational interface and calls the core through tools. Herdr is behind a `RuntimePort`; SQLite is the source of truth. Results are exchanged through validated JSON files, not terminal scraping.

The control plane is split into layers:

| Layer | Responsibility | Key module |
| --- | --- | --- |
| Domain | Task state machine, enums, Pydantic envelopes | `src/cos/domain`, `src/cos/schemas` |
| Persistence | SQLAlchemy models, Alembic migrations, friendly IDs | `src/cos/db`, `migrations` |
| Governance | Permission rules, approvals, expiry, human decisions | `services/governance.py` |
| Orchestration | Task lifecycle, context packets, result collection | `services/orchestrator.py` |
| Planning | Inbox triage and deterministic/agent PM decomposition | `services/pm.py` |
| Scheduling | Dependency refresh, role selection, capacity limits | `services/scheduler.py` |
| Runtime | Herdr CLI adapter, fake adapter, low-level socket client | `src/cos/runtime` |
| Observation | Event monitor with `events_lost` recovery | `services/monitor.py` |
| Interfaces | Typer CLI, FastAPI API, server-rendered dashboard | `cli.py`, `main.py`, `ui.py` |

## Decisions

- Two existing repos are the first pilot projects.
- Specialist agents are per-project instances to guarantee context isolation.
- Approval gate exists from Phase 1 (deny by default for high-risk actions).
- CLI wrappers first; raw socket events are implemented behind `EventSourcePort`.
- Agents never decide approvals; `decide_approval` rejects agent names as `decided_by`.
- Herdr is not a security sandbox: isolation plans are advisory and explicit.
- Event pushes are signals only; results are read from validated `TASK_COMPLETED` files.

## Build status — all phases complete

The user asked to build all phases before review. The following are implemented and covered by tests (80 passing):

- **Phase 1 — Foundation:** SQLite schema (19 tables), Alembic baseline, event/audit log, task state machine, CLI, minimal API, runtime guard, project-scoped packets, result validation, approvals, daily brief.
- **Phase 2 — Multi-project operations:** per-project PM and specialists, budgets with run/minute/token accounting, four-layer memory with Markdown rendering, strict result validation, worktree/container isolation plans, dependency- and capacity-aware scheduler, monitor with Herdr socket client and `events_lost` recovery.
- **Phase 3 — Interfaces:** full CLI command tree (`task`, `project`, `agent`, `pm`, `memory`, `budget`, `approval`, `event`, `monitor`, `ui`), expanded FastAPI endpoints, server-rendered dashboard at `/ui`.
- **Phase 4 — Tests:** 88 tests across all services, routes, CLI, socket protocol, migrations, task machine, and scoped tool runtime.
- **Phase 5 — Handoff:** formal technical design with Mermaid diagrams in `docs/03-tech-design.md`, operational guide in `docs/01-operations.md`, protocol/API guide in `docs/02-protocol-and-api.md`, five project-scoped OpenCode skills under `.opencode/skills/`, and a Docker image with `./app start` launcher.

Live verification from inside a Herdr pane is still required (see the operations guide); the current session lacks `HERDR_ENV=1`.
