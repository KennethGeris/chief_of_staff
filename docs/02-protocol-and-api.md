# Runtime protocol and JSON API

## Herdr CLI protocol

The `HerdrAdapter` wraps these JSON-producing commands (all require a Herdr pane except `ping`/schema reads):

| Method | Command shape |
| --- | --- |
| `workspace_create(cwd, label)` | `herdr workspace create --cwd <path> --label <label> --no-focus` |
| `pane_split(pane_id, direction)` | `herdr pane split <pane> --direction right|down --no-focus` |
| `agent_start(name, kind, pane_id)` | `herdr agent start <name> --kind <kind> --pane <pane>` |
| `agent_prompt(name, text, wait, timeout)` | `herdr agent prompt <name> <text> --wait --timeout <ms>` |
| `agent_get(name)` / `agent_wait(name)` | `herdr agent get|wait <name> [--until ...] --timeout <ms>` |
| `worktree_create(cwd, branch)` | `herdr worktree create --cwd <path> --branch <branch> --no-focus` |
| `notification_show(title, body)` | `herdr notification show <title> --body <body>` |

Agent names follow `[a-z][a-z0-9_-]{0,31}`. Herdr states are `idle`, `working`, `blocked`, `done`, `unknown`. The adapter raises `HerdrContextError` when `HERDR_ENV != 1` or `HERDR_PANE_ID` is missing, so no command is accidentally sent from a normal terminal.

## In-app model protocol

`COS_RUNTIME=model` selects `ModelRuntime`, an OpenAI-compatible chat-completions transport that needs no Herdr pane or socket.

| Setting | Purpose |
| --- | --- |
| `COS_RUNTIME` | `auto` (default), `herdr`, `model`, or `fake` |
| `COS_MODEL_BASE_URL` | Base URL, e.g. `https://api.openai.com/v1` or `http://127.0.0.1:11434/v1` |
| `COS_MODEL_NAME` | Model identifier passed as `model` |
| `COS_MODEL_API_KEY` | Optional bearer token; never persisted or logged |
| `COS_MODEL_TEMPERATURE` | Sampling temperature, default `0` |
| `COS_MODEL_MAX_TOKENS` | Optional `max_tokens` override |

The prompt includes the validated task/PM packet and its JSON schema. The response must be a single JSON object; it is parsed, schema-validated, and written to the packet's result path. `RuntimePort.auto_collect` tells `assign_task` to collect that file immediately, so the task reaches Review without Herdr events. The model has no filesystem or shell tools; `files_changed` should normally be empty.

## Evaluation and learning protocol

Human review writes `task.validation.evaluation` with schema `task_evaluation.v1`:

```json
{
  "schema": "task_evaluation.v1",
  "task_id": "TASK-0003",
  "project_id": "PROJECT-0001",
  "approved": true,
  "score": 88,
  "grade": "B",
  "signals": {
    "validation_ok": true,
    "acceptance_criteria": "1/1",
    "validation_steps": 1,
    "remaining_issues": 0,
    "warnings": 0,
    "review_feedback_present": false
  },
  "lessons": ["This packet shape produced an accepted result."],
  "reviewed_at": "2026-11-28T00:00:00+00:00"
}
```

The same review emits `TASK_EVALUATED` with only score/grade/feedback-presence fields. A project-scoped memory keyed `eval-<TASK>` contains the lessons and is included in future `TASK_ASSIGNMENT` packets through the existing `scoped_memory` path. Reviewer note text is not persisted in that memory or in the review event; only the fact that feedback was supplied affects the score.

## Herdr socket protocol (herdr 0.9.5, protocol 22)

`src/cos/runtime/socket_client.py` implements newline-delimited JSON over the path in `HERDR_SOCKET_PATH` (Windows named pipe or Unix domain socket). No third-party dependency is required; a background thread provides real read timeouts.

Request:

```json
{"id":"cos-abc123","method":"ping","params":{}}
```

Success:

```json
{"id":"cos-abc123","result":{"type":"pong"}}
```

Error:

```json
{"id":"cos-abc123","error":{"code":"not_found","message":"pane not found"}}
```

`events_lost` is raised as a distinct `EventsLost` exception. Clients must treat their cache as stale, resubscribe, take a `session.snapshot` on another connection, and reconcile with authoritative reads.

`events.subscribe` keeps the connection open: the first matching response acknowledges the subscription (`subscription_started`), then later lines are pushed events. CoS subscribes to:

```python
[{"type": "pane.agent_status_changed"},
 {"type": "pane.output_matched", "pane_id": "<pane>"}]
```

`session.snapshot` is a one-time bootstrap, not a subscription. Events invalidate cached state; they must not be replayed onto a later snapshot.

Monitor translation:

| Event | Effect |
| --- | --- |
| `pane.agent_status_changed` → `working` | Agent heartbeat |
| `pane.agent_status_changed` → `blocked` | Running task becomes `Blocked` |
| `pane.agent_status_changed` → `idle`/`done` (from `blocked`) | Blocked task returns to `Ready` |
| `pane.output_matched` | Poll for a valid result file and collect it |
| `pane.exited` | Clear agent pane/session refs; audit the exit |

## Task packet (request)

Written to `state/messages/<MESSAGE_ID>.json` as a `MessageEnvelope`. The agent is told the packet path in its prompt.

```json
{
  "message_id": "PMPMSG-0001",
  "type": "TASK_ASSIGNED",
  "task_id": "TASK-0003",
  "run_id": "RUN-0007",
  "project_id": "PROJECT-0001",
  "sender": {"kind": "system", "id": "cos"},
  "recipient": {"kind": "agent", "id": "dev-platoric"},
  "created_at": "2026-11-28T12:00:00+00:00",
  "payload": {
    "title": "Fix checkout bug",
    "description": "...",
    "expected_outcome": "Checkout succeeds",
    "acceptance_criteria": ["Tests pass"],
    "context_packet": "state/context/...",
    "isolation": {"mode": "workspace", "commands": [], "env": {}},
    "result_path": "state/results/RUN-0007.json"
  }
}
```

The agent writes a `TASK_COMPLETED` document to the `result_path`. No terminal output is parsed as a deliverable.

## Task result (response)

Validated by `cos.schemas.task.TaskResult` before the task can move to `Review`:

```json
{
  "type": "TASK_COMPLETED",
  "task_id": "TASK-0003",
  "what_was_asked": "Fix checkout bug",
  "what_was_completed": "Retry handler added; checkout succeeds",
  "files_changed": ["src/checkout.py", "tests/test_checkout.py"],
  "validation_performed": ["pytest -q"],
  "remaining_issues": [],
  "decision_needed": {"type": "none", "detail": ""},
  "artifact_refs": []
}
```

`validation_performed` must have at least one entry. Strict mode (`--strict`) additionally requires every claimed file to exist inside the project directory and rejects path traversal. Missing or malformed files leave the task in `Running` and emit a `RESULT_REJECTED` event.

PM agents write a `PM_PLAN` document instead:

```json
{
  "type": "PM_PLAN",
  "task_id": "TASK-0002",
  "subtasks": [
    {"title": "Design schema", "priority": "medium", "acceptance_criteria": []},
    {"title": "Implement API", "priority": "high", "acceptance_criteria": []}
  ],
  "dependencies": [
    {"child_title": "Implement API", "depends_on_title": "Design schema"}
  ],
  "notes": ""
}
```

## FastAPI endpoints

Start with `uv run cos ui` (or `uvicorn cos.main:app`). All endpoints are local-only.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Liveness |
| GET | `/selfcheck` | Local integrity report (no network calls) |
| GET | `/ui` | Server-rendered project console; optional `project=<id>` selects a project view |
| GET | `/state` | Projects, tasks, agents, approvals, budgets |
| GET | `/projects` | Registered projects |
| POST | `/projects` | Register a local directory (same behavior as `cos project add`) |
| GET | `/tasks` | Optional `project_id`, `status` filters |
| POST | `/tasks` | Create a task and move it straight to Ready (dashboard flow) |
| POST | `/tasks/{id}/prepare` | Compressed Inbox/Planned → Ready action used by the simplified console |
| POST | `/tasks/{id}/review` | Human approve/reject; records evaluation and learning memory |
| POST | `/tasks/{id}/dependencies` | Add a blocking dependency |
| POST | `/tasks/{id}/transition` | Direct state transition (state machine enforced) |
| GET | `/events?limit=50` | Recent audit events, including `TASK_EVALUATED` |
| GET | `/evaluation?project_id=&task_id=` | Evaluation summary or one task's evaluation record |
| POST | `/pm/cycle` | Run PM triage; retained for CLI/API, hidden in the dashboard |
| POST | `/schedule` | Dependency/capacity-aware assignment |
| GET | `/memory?scope=&scope_id=&key=` | Read memory entries |
| POST | `/memory` | Upsert a memory entry |
| POST | `/memory/render` | Regenerate Markdown projection |
| GET | `/budgets` | List budgets |
| POST | `/budgets` | Create/update a budget |
| GET | `/approvals` | Pending approvals (expires stale ones) |
| POST | `/approvals/request` | Explicitly request a human decision |
| POST | `/approvals/{id}/decide` | Grant/reject (agent names are rejected) |

Example:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8765/pm/cycle `
  -ContentType application/json -Body '{"project_id":"PROJECT-0001","schedule":true}'

# Dashboard flow: POST /schedule returns {"scheduled":["TASK-0001"]}.
# An empty list means there were no Ready tasks to assign.
```

## Isolation plans

`plan_isolation` produces a least-privilege plan. High-priority/approval-required tasks get a Herdr worktree command; tasks with `isolation.docker_image` get a container command; everything else runs in the project workspace. These are plans recorded in the task packet, not a claim that Herdr is a sandbox. Review mounts and credentials before enabling container or worktree execution.
