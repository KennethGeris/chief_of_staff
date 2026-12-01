# Chief of Staff — Technical Design

Last updated: 2026-12-01

Visual index: [`docs/04-ecosystem.md`](./04-ecosystem.md) — Mermaid diagrams for the system, task lifecycle, provider/tool boundary, data model, roadmap, and runtime topology. Current status: [`docs/05-progress.md`](./05-progress.md). Source of truth for behavior is the code and tests; this document explains the design intent, boundaries, and operating model.

## 1. Purpose and scope

Chief of Staff (CoS) is a local-first orchestration platform that manages multiple projects at once. A single Global CoS agent is the conversational front end, each project has a persistent PM agent, and specialist agents are shared by role but instantiated per project to prevent context bleed.

The deterministic Python core owns all state, transitions, policy, budgets, and audit. In-app execution is the primary path; Herdr is an optional runtime transport, not an authority or a security boundary.

### Goals

- One audit trail for every project, task, approval, and agent transition.
- Multiple projects active simultaneously with isolated agent contexts.
- No terminal scraping: deliverables are validated JSON files.
- Deny-by-default for high-risk actions; humans, never agents, decide approvals.
- Fully local: no remote, no push, no CI, no modification of pilot repos' git state.

### Non-goals

- Herdr as a sandbox or permission authority.
- A browser build step or hosted dashboard.
- Automatic merging, deployment, or external communication.
- Cross-project memory reuse without explicit global scope.

## 2. System context

```mermaid
flowchart LR
    OP[Human operator] --> IF[CLI / FastAPI / dashboard]
    COS[Global CoS agent] --> IF
    IF --> CORE[Deterministic CoS core]
    CORE --> RT[RuntimePort]
    RT --> HD[Herdr 0.9.5 CLI]
    HD --> PANE[OpenCode agent panes]
    RT --> MR[ModelRuntime - in-app tool loop]
    MR --> PROV[Provider profiles]
    PROV --> OCLI[OpenCode CLI - free models]
    PROV --> CHAT[Chat completions API]
    MR --> TOOLS[WorkspaceTools - scoped files and commands]
    CORE --> PM[Persistent PM agents]
    PM --> PANE
    PM --> MR
    PANE --> RES[(state/results/*.json)]
    MR --> RES
    CORE --> VAL[Result validation]
    VAL --> RES
    CORE --> DB[(state/db/cos.db SQLite)]
    CORE --> MEM[(state/memory/*.md)]
    HD -. NDJSON socket events .-> MON[Event monitor]
    MON --> CORE
    PANE --> REPO[(Pilot repos - git read-only)]
    TOOLS --> REPO
    TOOLS --> GOV[Human approval gate]
```

Trust boundaries are marked by: (1) the operator/API edge, where humans authorize high-risk work; (2) the runtime port, where all agent control is gated; (3) the workspace tool boundary, where paths are contained and writes/commands require approval; (4) the result boundary, where agent output is validated before it can alter task state.

## 3. Component architecture

```mermaid
flowchart TB
    subgraph I[Interfaces]
        CLI[cli.py - Typer]
        API[main.py - FastAPI]
        UI[ui.py - server-rendered dashboard]
    end
    subgraph S[Services]
        ORCH[orchestrator - lifecycle and packets]
        RESUME[agent_resume - approval continuation]
        JOBS[jobs - local background actions]
        PM[pm - triage and decomposition]
        SCH[scheduler - dependencies and capacity]
        GOV[governance - rules and approvals]
        BUD[budgets - run/minute/token accounting]
        MEMSVC[memory - four scopes]
        EVAL[evaluation - scoring and learning]
        SELF[selfcheck - integrity reports]
        VAL[validation - result checks]
        ISO[isolation - execution plans]
        MON[monitor - event translation]
        BUS[event_bus - audit writes]
    end
    subgraph D[Domain]
        TM[task_machine - allowed transitions]
        ENM[enums]
        SCHEMA[Pydantic envelopes and results]
    end
    subgraph R[Runtime adapters]
        PORT[RuntimePort ABC]
        HERDR[HerdrAdapter - JSON CLI]
        MODEL[ModelRuntime - provider transport + tools]
        PROV[providers - profile and completion clients]
        CHAT[ChatCompletionClient - OpenAI compatible]
        OCLI[OpenCodeCliClient - restricted CLI transport]
        TOOL[tools - scoped workspace tool schemas]
        FAKE[FakeRuntime - tests]
        SOCK[HerdrSocketClient - NDJSON]
        EVT[EventSourcePort - live and fake]
    end
    subgraph P[Persistence and files]
        MODELS[SQLAlchemy models - 19 tables]
        MIG[Alembic migrations]
        FILES[(state: messages, results, memory, briefings, evaluation, proposals, tool_runs)]
    end

    CLI --> ORCH
    API --> ORCH
    API --> PM
    API --> SCH
    API --> EVAL
    API --> SELF
    UI --> MODELS
    ORCH --> TM
    ORCH --> GOV
    ORCH --> BUD
    ORCH --> VAL
    ORCH --> ISO
    ORCH --> PORT
    ORCH --> BUS
    PM --> SCH
    PM --> MEMSVC
    ORCH --> EVAL
    EVAL --> MEMSVC
    EVAL --> BUS
    CLI --> SELF
    SCH --> ORCH
    MON --> EVT
    MON --> ORCH
    MON --> PORT
    GOV --> BUS
    PORT --> HERDR
    PORT --> FAKE
    PORT --> MODEL
    MODEL --> PROV
    PROV --> CHAT
    PROV --> OCLI
    MODEL --> TOOL
    EVT --> SOCK
    ORCH --> MODELS
    MIG --> MODELS
    ORCH --> FILES
```

Layer rules: interfaces never mutate domain state directly; services call `orchestrator` or `event_bus`; all Herdr interaction goes through `RuntimePort`; all model calls go through a `CompletionClient` selected by `COS_MODEL_PROFILE`; all socket interaction goes through `EventSourcePort`. Human review calls `evaluation.record_evaluation`, which only reads structured validation evidence, writes `task.validation.evaluation`, emits `TASK_EVALUATED`, and stores a sanitized project memory. Free-form reviewer notes are never copied into memory or events. `selfcheck` is read-only aside from its bounded JSON report under `state/evaluation/`.

## 4. Task lifecycle

```mermaid
stateDiagram-v2
    [*] --> inbox
    inbox --> planned: PM triage
    planned --> ready: prepare
    ready --> assigned: scheduler
    assigned --> running: prompt accepted
    running --> review: validated result
    review --> completed: human approve
    review --> running: rejected rework
    ready --> blocked: dependency or agent blocked
    assigned --> blocked: agent blocked
    running --> blocked: agent blocked
    blocked --> ready: agent recovered or dependency satisfied
    running --> approval_required: policy action
    approval_required --> running: human grants
    approval_required --> ready: human rejects
    running --> failed: runtime or validation failure
    failed --> ready: retry
    inbox --> cancelled
    planned --> cancelled
    ready --> cancelled
    assigned --> cancelled
    running --> cancelled
    blocked --> cancelled
    approval_required --> cancelled
    completed --> [*]
    cancelled --> [*]
```

`src/cos/domain/task_machine.py` is the only authority for these transitions. Every accepted and rejected transition is written to the `event` table by `event_bus.emit`.

### End-to-end flow

```mermaid
sequenceDiagram
    participant O as Operator / Global CoS
    participant C as CLI or API core
    participant P as PM agent
    participant S as Scheduler
    participant H as Herdr adapter
    participant A as Specialist agent
    participant F as results/ JSON
    participant R as Human reviewer

    O->>C: task create + pm cycle
    C->>P: PM_PLAN_REQUEST packet
    P-->>C: PM_PLAN JSON (validated)
    Note over C: deterministic fallback if plan invalid
    C->>S: schedule_ready_tasks
    S->>S: refresh dependencies, check capacity
    S->>C: assign_task (budget, isolation, packet)
    C->>H: agent prompt with packet path
    H->>A: prompt in project pane
    A->>F: write TASK_COMPLETED
    A-->>H: result path
    C->>F: collect_result validates schema and files
    C->>R: task awaiting review
    R->>C: review approve
    C->>C: status completed + audit event
```

## 5. Event monitoring and recovery

```mermaid
sequenceDiagram
    participant H as Herdr socket
    participant E as HerdrEventSource
    participant M as MonitorService
    participant DB as SQLite
    participant RT as Herdr CLI

    E->>H: events.subscribe
    H-->>E: subscription_started
    loop pushed events
        H-->>E: pane.agent_status_changed
        E->>M: handle_event
        M->>DB: heartbeat / block / unblock
        H-->>E: pane.output_matched
        E->>M: handle_event
        M->>DB: collect validated result
    end
    H-->>E: error events_lost
    E->>M: raise EventsLost
    M->>RT: agent get (authoritative refresh)
    M->>DB: reconcile + RUNTIME_RECONCILED
    M->>E: resubscribe
```

Events are signals, never deliverables. `session.snapshot` is bootstrap-only; after `events_lost` the cache is treated as stale and reconciled against authoritative reads rather than replaying queued events.

## 6. Data model

```mermaid
erDiagram
    PORTFOLIO ||--o{ OBJECTIVE : contains
    PORTFOLIO ||--o{ PROJECT : contains
    OBJECTIVE ||--o{ TASK : frames
    PROJECT ||--o{ PROJECT_DEPENDENCY : depends_on
    PROJECT ||--o{ MILESTONE : has
    PROJECT ||--o{ AGENT : seeds
    PROJECT ||--o{ TASK : contains
    PROJECT ||--o{ ARTIFACT : owns
    TASK ||--o{ TASK : parent_of
    TASK ||--o{ TASK_DEPENDENCY : blocks
    TASK ||--o{ TASK_RUN : executed_by
    TASK ||--o{ AGENT_ASSIGNMENT : assigned_to
    TASK ||--o{ AGENT_MESSAGE : exchanges
    AGENT ||--o{ AGENT_CAPABILITY : declares
    TASK_RUN ||--o{ AGENT_MESSAGE : correlates
    EXECUTION_BUDGET ||--o| PROJECT : limits
    EXECUTION_BUDGET ||--o| TASK : limits

    PROJECT {
        string id PK
        string slug UK
        string cwd
        string status
        string manager_agent_id FK
        string budget_id FK
    }
    AGENT {
        string id PK
        string name UK
        string role
        string scope
        string project_id FK
        int max_concurrent
        string status
    }
    TASK {
        string id PK
        string project_id FK
        string parent_task_id FK
        string status
        string required_role
        json acceptance_criteria
        json isolation
        string assigned_agent_id FK
    }
    TASK_DEPENDENCY {
        string task_id FK
        string depends_on_task_id FK
        string type
    }
    TASK_RUN {
        string id PK
        string task_id FK
        string agent_id FK
        string status
        string prompt_ref
        string result_ref
        json metrics
    }
    APPROVAL {
        string id PK
        string action
        string risk
        string status
        string requested_by
        string decided_by
        datetime expires_at
    }
    PERMISSION_RULE {
        string action_pattern UK
        string risk
        bool requires_approval
    }
    MEMORY_ENTRY {
        string scope
        string scope_id
        string key
        string content_text
    }
    EXECUTION_BUDGET {
        string id PK
        string scope_type
        string scope_id
        int max_runs
        int spent_runs
        int max_tokens
        int spent_tokens
    }
    EVENT {
        int sequence UK
        string event_type
        string aggregate_id
        string actor
        json payload
    }
```

SQLite is the source of truth. Markdown under `state/memory/` is a human-readable projection, never an authority. Alembic migrations are `6f3fa77db627` (baseline) and `be530cc1cb77` (agent capacity and task role).

## 7. Protocols and file contracts

Three structured envelopes cross process boundaries:

| Contract | Schema | Producer | Consumer |
| --- | --- | --- | --- |
| Task packet | `MessageEnvelope` + assignment payload | core | specialist agent |
| Result | `TaskResult` (`TASK_COMPLETED`) | specialist agent | core `collect_result` |
| Plan | `PMPlan` (`PM_PLAN`) | PM agent | core `apply_plan` |

Validation rules: result `task_id` must match, `validation_performed` must be non-empty, claimed files must stay inside the project (`--strict` also requires existence), and a mismatched PM plan task ID is rejected. Invalid results leave the task in `Running` and emit `RESULT_REJECTED`.

Herdr CLI and socket details are documented in `docs/02-protocol-and-api.md`.

## 8. Governance model

`PermissionRule` entries define exact or prefix-matched actions with a risk level and an `requires_approval` flag. Exact matches win over prefix matches; the longest prefix wins among prefixes.

- `authorize` creates a pending approval and returns `allowed=False` for protected actions.
- `request_approval` creates an explicit decision request with optional expiry and evidence reference.
- `decide_approval` accepts only `granted`/`rejected`, rejects empty or agent-name `decided_by`, and rejects self-decision by the requester.
- `expire_approvals` moves timed-out pending approvals to `expired` and audits the change.
- Budget exhaustion raises `ApprovalRequiredError` before assignment, not after.

## 9. Isolation and scheduling

`plan_isolation` emits a least-privilege plan recorded in the task packet:

| Condition | Mode | Effect |
| --- | --- | --- |
| `isolation.docker_image` set | `container` | `docker run --rm` with project mounted |
| high/critical priority, approval required, or explicit worktree | `worktree` | `herdr worktree create --no-focus` |
| otherwise | `workspace` | project workspace with project-scoped permissions |

The scheduler refreshes dependencies (`READY → BLOCKED → READY`), orders ready tasks by priority then age, selects an agent by `required_role` (or a fixed role preference order), skips blocked agents, and enforces `Agent.max_concurrent` against active runs. All assignments still pass through the same budget, packet, approval, and audit path.

## 10. Memory and context isolation

Scopes: `global`, `project`, `operational`, `agent`. `scoped_memory` includes global memory, the current project's memory, operational memory, and the requesting agent's own instance memory. Other projects' entries are excluded by construction; a test asserts this directly. `render_scope` writes a Markdown `README.md` projection for humans.

## 11. Failure modes and recovery

| Failure | Detection | Behavior |
| --- | --- | --- |
| Command outside Herdr pane | `HERDR_ENV`/`HERDR_PANE_ID` guard | `HerdrContextError`; no subprocess launched |
| Agent prompt fails | exception in `assign_task` | run and task marked `failed`, error audited |
| Invalid result file | `ResultError` / Pydantic | Herdr path: task stays `Running`, `RESULT_REJECTED` emitted; model auto-collect path: run/task marked `Failed` |
| Model API or JSON failure | `ModelRuntimeError` / Pydantic | no result written; run/task marked `Failed` with error audited |
| Agent reports blocked | `pane.agent_status_changed` | task `Blocked`; recovery to `idle`/`done` returns to `Ready` |
| Event history overrun | `events_lost` error | resubscribe, `session.snapshot`, authoritative `agent get` reconciliation |
| Budget exhausted | pre-assignment check | `ApprovalRequiredError`; no agent prompt |
| Unversioned or partially upgraded DB | missing/empty `alembic_version` | `cos.bootstrap` repairs Phase 2 columns and stamps head |
| Approval expiry | `expires_at < now` | status `expired`, audited |
| Cross-project agent assignment | project ID comparison | rejected before packet creation |
| Simulated runtime used for UI/dry run | `RuntimePort.persistent_refs = False` | placeholder pane/agent refs stay in memory; agent rows remain attachable to live Herdr |
| Project registered outside Herdr | no `workspace_id` | `cos project attach` from a managed pane creates the workspace without duplicating the project |
| Free model selected with a direct chat profile | HTTP `403` from Console inference | Use the `opencode` CLI profile with a full `provider/model` selector |
| OpenCode CLI missing for a CLI profile | `shutil.which` returns `None` | `cos provider check opencode` fails; install OpenCode or switch to a chat profile |
| Disabled profile selected | `ProviderProfile.enabled` is false | `provider use`, runtime construction, and self-check reject it; inspect with `provider models` or `provider check --force --probe` |
| Profile prefix matches no discovered models | empty filtered catalog | `provider models <profile> --all` shows the full catalog for diagnosis |
| Container inherits a host OpenCode profile | no OpenCode binary in the image | Compose pins `COS_RUNTIME=auto`; use `./app local` for provider-backed runs |

## 12. Runtime topology

```mermaid
flowchart LR
    subgraph Local machine
        CLI[cos CLI] --> CORE[Core process]
        API[uvicorn cos.main:app] --> CORE
        CORE --> DB[(SQLite cos.db)]
        CORE --> FS[(state/ files)]
        CORE --> HDCLI[herdr CLI]
        MON[cos monitor] --> SOCK[HERDR_SOCKET_PATH named pipe]
        SOCK --> HD[Herdr service]
        HDCLI --> HD
        HD --> P1[Pane: Global CoS]
        HD --> P2[Pane: PM per project]
        HD --> P3[Pane: specialists]
    end
```

On Windows the socket path is a named pipe; on Unix a domain socket. Both are opened as normal files with a background line reader. The dashboard binds to `127.0.0.1` by default.

### Provider transports

```mermaid
flowchart TB
    SET[COS_MODEL_PROFILE] --> BUILD[build_completion_client]
    BUILD -->|chat| CHAT[ChatCompletionClient]
    BUILD -->|opencode-cli| CLI[OpenCodeCliClient]
    CHAT --> URL[COS_MODEL_BASE_URL]
    CHAT --> KEY[COS_MODEL_API_KEY]
    CLI --> BIN[COS_OPENCODE_BIN]
    CLI --> CFG[state/opencode/opencode.json - all permissions denied]
    CLI --> RUN[opencode run --format json --archived]
    RUN --> FREE[free opencode/* models]
    CLI --> ENV[text JSON tool envelope]
    ENV --> MR[ModelRuntime]
    CHAT --> MR
    MR --> TOOLS[Scoped workspace tools]
    TOOLS --> GOV[Human approval gate]
```

`ChatCompletionClient` preserves the original OpenAI-compatible transport, including the no-tools fallback for endpoints that reject function schemas. `OpenCodeCliClient` runs `opencode run --model <full-selector> --format json --title cos-protocol --archived` from `state/opencode/`. Generated configuration denies every OpenCode permission and overrides the `build` agent with `steps: 1`, so OpenCode cannot edit files or run commands. Text envelopes such as `{"tool_calls":[...]}` are converted to OpenAI-style tool calls and pass through the same approval-gated tool loop.

Model IDs come from the provider rather than from a static list. `get_model_catalog` calls `opencode models` for CLI profiles and filters by the profile prefix; `provider models --all` bypasses the filter for diagnosis. Free status is derived from the `opencode/*` namespace, so the former hardcoded free-model set is gone. Profiles carry an `enabled` flag: `copilot`, `google`, and `claude` are defined but disabled until their auth and live catalogs are verified. Disabled profiles can be listed, inspected, and explicitly probed with `--force`, but `provider use`, `build_completion_client`, and self-check reject them.

Free-tier Console chat models are only available from inside OpenCode; direct inference returns HTTP `403` even with a key. `COS_MODEL_NAME` must be a full selector such as `opencode/big-pickle`. The container has no OpenCode CLI and Compose pins `COS_RUNTIME=auto`; use `./app local` for provider-backed runs.

## 13. Decisions and tradeoffs

| Decision | Rationale | Tradeoff |
| --- | --- | --- |
| Deterministic Python core, agent as interface | Policy and state must not depend on model judgment | Less flexible than a fully agent-driven orchestrator |
| SQLite as source of truth | Local-first, transactional, zero service | Single writer; adequate for pilot scale |
| Per-project specialist instances | Hard context isolation | More panes and agents to manage |
| JSON files for deliverables | Auditable, language-neutral, no terminal scraping | Agents must follow a strict schema |
| Herdr behind a port | Testable, swappable, guarded | Adapter must track Herdr CLI changes |
| Provider profiles behind one `CompletionClient` interface | Free OpenCode models and direct APIs share one approval-gated tool loop | CLI transport parses text envelopes instead of native tool calls |
| Events as signals only | Survives dropped history | Requires snapshot/reconcile path |
| Advisory isolation plans | Herdr is not a sandbox | Operators must review mounts and credentials |
| Project skills in `.opencode/skills` | Agents learn the platform without prompt bloat | Skills must be kept in sync with this design |
| Containerized dashboard/core plus `./app start` | Reproducible local runtime with a familiar launcher | Live Herdr control stays on the host so pane guards remain meaningful |

## 14. Testing strategy

114 tests cover: fresh Alembic upgrade, unversioned-database bootstrap, workspace attachment, simulated-runtime ref safety, model runtime selection and inline collection, provider profile selection and enabled/disabled enforcement, catalog discovery and prefix filtering, free-model derivation, OpenCode CLI transport and text tool envelopes, live-probe validation, 403 handling for free Console models, scoped tool reads, approval-gated writes with diff evidence and resume, rejected-approval reuse, path containment, allowlisted command approvals, background job endpoints, preparation from Planned, ready-on-create dashboard tasks, simplified console actions, task state machine transitions, full lifecycle, approval gate and human-only decisions, cross-project isolation, invalid result rejection, context leakage, budgets, memory scoping and path safety, validation, isolation plans, scheduler dependencies and capacity, PM decomposition and agent plans, Herdr adapter guards and command shapes, socket request/subscribe/error frames, monitor event translation and recovery, evaluation scoring, sanitized learning memory, self-check reporting, extended API endpoints, dashboard rendering, and the CLI workflow. Live provider and Herdr behavior is opt-in and intentionally not part of the default run: the provider smoke test requires `COS_LIVE_TESTS=1`, and Herdr is verified from a managed pane using the operations guide.

## 15. Agent skills

Project-scoped OpenCode skills encode this design for the agents that operate the platform:

| Skill ID | Purpose |
| --- | --- |
| `chief-of-staff` | Platform overview, command map, operating guardrails |
| `cos-task-lifecycle` | Create, plan, schedule, collect, and review tasks; result schema |
| `cos-governance` | Approvals, budgets, and human decision gates |
| `cos-herdr-runtime` | Runtime adapter, socket events, monitor, and recovery |
| `cos-memory-context` | Memory scopes, context packets, and isolation guarantees |
| `cos-technical-design` | Compact architecture map, provider decision, invariants, change checklist |

Each skill lives in `.opencode/skills/<id>/SKILL.md` and points back to these docs for detail. The visual index is `docs/04-ecosystem.md`; the live phase checklist is `docs/05-progress.md`.

## 16. Containerization and launcher

```mermaid
flowchart LR
    DEV[Developer] -->|./app start| LAUNCH[app.sh / app.ps1]
    LAUNCH --> COMPOSE[Docker Compose]
    COMPOSE --> IMG[CoS container - Python 3.12 + uv]
    IMG --> ENTRY[Entrypoint - alembic upgrade + cos init]
    ENTRY --> API[FastAPI + /ui on port 8765]
    API --> STATE[(./state bind mount)]
    IMG --> PILOT[(pilot repos read-only at /workspaces)]
    HOST[Herdr pane on host] --> LOCAL[./app local]
    LOCAL --> HCORE[host CoS core]
    HCORE --> HERDR[Herdr CLI + socket]
```

The container is for the deterministic core, dashboard, and CLI. It is not a Herdr pane and intentionally has no Herdr CLI or socket mounted, so `HERDR_ENV`/`HERDR_PANE_ID` enforcement remains meaningful. The entrypoint applies migrations and seeds baseline policy on every start against the bind-mounted state directory. Pilot repositories are mounted read-only by default; changing that is an explicit edit to `docker-compose.yml`.

See `docs/01-operations.md` for the full launcher command list and container registration paths.
