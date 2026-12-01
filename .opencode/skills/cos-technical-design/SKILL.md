---
name: COS technical design
description: Use when reviewing or changing Chief of Staff architecture, runtime transports, provider profiles, persistence boundaries, safety invariants, or Mermaid documentation.
---

# COS technical design

Authoritative behavior lives in the code and tests. This skill is the compact design map; the full rationale, diagrams, data model, and failure modes are in `docs/03-tech-design.md`.

## Architecture in one diagram

```mermaid
flowchart TB
    subgraph I[Interfaces]
        CLI[cos CLI]
        API[FastAPI]
        UI[Dashboard]
    end

    subgraph C[Deterministic core]
        ORCH[orchestrator and task_machine]
        GOV[governance and approvals]
        BUD[budgets]
        EVAL[evaluation and memory]
        BUS[event and audit log]
    end

    subgraph R[Runtime transports]
        PORT[RuntimePort]
        HERDR[HerdrAdapter]
        MR[ModelRuntime]
        PROV[providers]
        CHAT[ChatCompletionClient]
        OCLI[OpenCodeCliClient]
        TOOLS[WorkspaceTools]
    end

    subgraph P[Persistence and files]
        DB[(SQLite cos.db)]
        FILES[(state JSON, memory, evidence)]
    end

    CLI --> ORCH
    API --> ORCH
    UI --> API
    ORCH --> GOV
    ORCH --> BUD
    ORCH --> EVAL
    ORCH --> BUS
    ORCH --> PORT
    PORT --> HERDR
    PORT --> MR
    MR --> PROV
    PROV --> CHAT
    PROV --> OCLI
    MR --> TOOLS
    ORCH --> DB
    ORCH --> FILES
```

## Layer ownership

| Layer | Owns | Never does |
| --- | --- | --- |
| Interfaces | Commands, HTTP, rendered dashboard | Direct state mutation |
| Core services | Lifecycle, policy, budgets, audit | Trust agent claims or terminal text |
| Runtime adapters | Prompt delivery and transport | Decide approvals or own state |
| Model tools | Scoped read/write/command proposals | Escape project root or self-approve |
| Persistence | SQLite source of truth plus file evidence | Treat Markdown projection as authority |

## Model provider decision

```mermaid
flowchart LR
    SET[COS_MODEL_PROFILE] --> BUILD[build_completion_client]
    BUILD -->|chat| CHAT[ChatCompletionClient]
    BUILD -->|opencode-cli| CLI[OpenCodeCliClient]
    CLI --> CAT[opencode models catalog]
    CLI --> CFG[state/opencode/opencode.json - all permissions denied]
    CLI --> RUN[opencode run --format json --archived]
    RUN --> FREE[free opencode/* models]
    CLI --> ENV[text JSON tool envelope]
    ENV --> MR[ModelRuntime]
    CHAT --> MR
```

- Model IDs come from `opencode models`; `provider models --all` bypasses prefix filtering. Free status derives from the `opencode/*` namespace.
- Free-tier chat models work only through the OpenCode CLI profile. Direct Console inference returns `403`.
- `provider use` writes only non-secret settings to `.env.local`; API keys stay in the environment.
- `copilot`, `google`, and `claude` are defined but disabled. Disabled profiles are inspectable but cannot be selected or run.
- `provider check --probe` performs one live JSON round trip; `--force` is required for a disabled profile.
- OpenCode is a model transport only. The app owns tools, approvals, and audit.
- The container has no OpenCode CLI; Compose pins `COS_RUNTIME=auto`. Use `./app local` for provider-backed runs.

## Non-negotiable invariants

1. Keep everything local: no remote, push, Actions, or pilot-repo git mutation.
2. `task_machine` is the only authority for task status changes.
3. SQLite is authoritative; Markdown under `state/memory/` is a projection.
4. Deliverables must be validated `TASK_COMPLETED`, `PM_PLAN`, and `MessageEnvelope` JSON.
5. Humans decide approvals; agents cannot be `decided_by`.
6. Writes and commands deny by default and record diff/evidence before execution.
7. Context is scoped to global, current project, operational, and the requesting agent's own memory.
8. Herdr and model providers are transports, not sandboxes or policy engines.
9. Runtime refs from simulated adapters are in-memory only; never persist placeholders.
10. Reviewer note text is never persisted in memory or audit events.

## Change checklist

Before calling a design change complete:

- [ ] Update code and tests together; keep `task_machine`, `event_bus`, and budgets on the same path.
- [ ] Run `uv run pytest -q` and `uv run cos selfcheck`.
- [ ] Apply Alembic migrations cleanly from an empty DB if schema changed.
- [ ] Update `docs/03-tech-design.md` and relevant Mermaid diagrams.
- [ ] Update `README.md`, `docs/01-operations.md`, or `docs/02-protocol-and-api.md` when behavior or commands change.
- [ ] Update affected skills under `.opencode/skills/` so agents see the same design.
- [ ] Confirm no secrets, personal data, pilot-repo changes, or remote configuration entered the tree.

## Documentation map

| Need | Source |
| --- | --- |
| Full design and diagrams | `docs/03-tech-design.md` |
| Runbooks and provider setup | `docs/01-operations.md` |
| Wire formats and REST API | `docs/02-protocol-and-api.md` |
| Mermaid visual index | `docs/04-ecosystem.md` |
| Live phase checklist | `docs/05-progress.md` |
| Build status and decisions | `docs/00-architecture-review.md` |
| Compact platform overview | `.opencode/skills/chief-of-staff/SKILL.md` |
| User-facing entry point | `README.md` |
