# Chief of Staff AI — Ecosystem Map

Last updated: 2026-12-01

Living visual index of the product. Diagrams are plain Mermaid so they render on GitHub and can be edited as text as the app evolves. For decisions and rationale see [`tech design`](./03-tech-design.md), for current status see [`progress`](./05-progress.md), and for commands see [`operations`](./01-operations.md).

## 1. System ecosystem

```mermaid
flowchart TB
  subgraph Operator["Operator surface"]
    Human["Human operator"]
    CLI["cos CLI"]
    API["FastAPI /health + /ui"]
    UI["Dashboard /ui"]
  end

  subgraph Core["Deterministic CoS core"]
    PM["Persistent PM agents"]
    ORCH["Orchestrator + task_machine"]
    GOV["Approvals + budgets"]
    MEM["Memory scopes"]
    EVAL["Evaluation + selfcheck"]
    BUS["Event and audit log"]
  end

  subgraph Runtime["Runtime transports"]
    PORT["RuntimePort"]
    MODEL["ModelRuntime"]
    PROVIDERS["Provider profiles"]
    OCLI["OpenCode CLI transport"]
    CHAT["Chat completions transport"]
    TOOLS["Scoped workspace tools"]
    HERDR["Herdr CLI + panes"]
    SOCK["Herdr socket events"]
  end

  subgraph Files["Local state"]
    DB[(state/db/cos.db<br/>SQLite source of truth)]
    JSON[(state JSON<br/>messages, results, tool_runs, evidence)]
    MD[(state/memory<br/>Markdown projection)]
  end

  REPOS[(Pilot repos<br/>registered work dirs<br/>git state untouched)]

  Human --> CLI
  Human --> UI
  CLI --> ORCH
  API --> ORCH
  UI --> API
  ORCH --> PM
  ORCH --> GOV
  ORCH --> MEM
  ORCH --> EVAL
  ORCH --> BUS
  ORCH --> PORT
  PORT --> MODEL
  PORT --> HERDR
  MODEL --> PROVIDERS
  PROVIDERS --> OCLI
  PROVIDERS --> CHAT
  MODEL --> TOOLS
  TOOLS --> REPOS
  TOOLS --> GOV
  HERDR --> REPOS
  HERDR --> JSON
  MODEL --> JSON
  ORCH --> DB
  EVAL --> JSON
  MEM --> MD
  SOCK --> BUS
```

The operator edge is the only approval authority. `RuntimePort`, model providers, and Herdr deliver prompts and results; none of them own task state or decide policy.

## 2. Task lifecycle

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
  blocked --> ready: recovered or dependency satisfied
  running --> approval_required: policy or tool action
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

`src/cos/domain/task_machine.py` is the only authority for these transitions. The dashboard presents the short path **Create task → Schedule → Review → Done**; created UI tasks enter `Ready` directly.

## 3. Provider and tool boundary

```mermaid
sequenceDiagram
  participant O as Operator
  participant C as Deterministic core
  participant P as Provider profile
  participant M as ModelRuntime
  participant T as Scoped workspace tools
  participant G as Human approval
  participant R as Result file

  O->>C: schedule ready task
  C->>P: packet + scoped memory + tool schemas
  P-->>M: completion or text tool envelope
  M->>T: list_files / read_file / write_file / replace_text / run_command
  alt read-only tool
    T-->>M: contained result
  else write or command
    T->>G: approval request with diff or evidence
    G-->>T: granted or rejected
    T-->>M: executed result or denial
  end
  M-->>C: TASK_COMPLETED JSON
  C->>R: validate, evaluate, audit, charge budget
  C-->>O: task in Review
```

Free-tier `opencode/*` models require the `opencode` CLI profile. Direct Console inference returns HTTP `403` for them. OpenCode runs with all permissions denied; the app remains the only tool executor.

## 4. Core data model

```mermaid
erDiagram
  PROJECT ||--o{ AGENT : seeds
  PROJECT ||--o{ TASK : contains
  PROJECT ||--o{ ARTIFACT : owns
  PROJECT ||--o{ EXECUTION_BUDGET : limited_by
  TASK ||--o{ TASK : parent_of
  TASK ||--o{ TASK_DEPENDENCY : blocks
  TASK ||--o{ TASK_RUN : executed_by
  TASK ||--o{ AGENT_ASSIGNMENT : assigned_to
  TASK ||--o{ AGENT_MESSAGE : exchanges
  TASK_RUN ||--o{ AGENT_MESSAGE : correlates
  APPROVAL ||--o| TASK_RUN : gates
  PORTFOLIO ||--o{ PROJECT : contains
  OBJECTIVE ||--o{ TASK : frames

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

SQLite is authoritative. Markdown under `state/memory/` is a generated projection. Nineteen tables are managed by two Alembic revisions: `6f3fa77db627` and `be530cc1cb77`.

## 5. Delivery roadmap

```mermaid
flowchart LR
  P1["Phase 1 - Foundation - done"] --> P2["Phase 2 - Multi-project operations - done"]
  P2 --> P3["Phase 3 - Interfaces - done"]
  P3 --> P4["Phase 4 - In-app model runtime - done"]
  P4 --> P5["Phase 5 - Evaluation and learning - done"]
  P5 --> P6["Phase 6 - Provider profiles and free OpenCode CLI - done"]
  P6 --> NEXT["Next - human pilot reviews and host-side Herdr checks"]
```

## 6. Runtime and launcher topology

```mermaid
flowchart LR
  subgraph Host["Local machine"]
    DEV["Developer"] -->|./app start| LAUNCH["app.sh / app.ps1"]
    LAUNCH --> COMPOSE["Docker Compose"]
    COMPOSE --> CONTAINER["CoS container<br/>Python 3.12 + uv"]
    CONTAINER --> API["FastAPI + /ui on 8765"]
    API --> STATE[("./state bind mount")]
    CONTAINER --> PILOT[("Pilot repos read-only at /workspaces")]

    DEV -->|./app local| LOCAL["Host CoS core"]
    LOCAL --> MODEL["ModelRuntime + provider profile"]
    LOCAL --> HERDR["Herdr CLI + socket"]
    HERDR --> PANES["Global CoS, PM, specialist panes"]
  end

  MODEL --> STATE
  HERDR --> STATE
  PANES --> PILOT
```

The container is for the deterministic core, API, and dashboard. It intentionally has no Herdr CLI or socket, and Compose pins `COS_RUNTIME=auto`. Use `./app local` for provider-backed runs.
