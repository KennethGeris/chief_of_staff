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

`COS_RUNTIME=model` selects `ModelRuntime`. It needs no Herdr pane or socket and obtains assistant messages through a `CompletionClient`; `COS_MODEL_PROFILE` chooses the transport.

### Provider commands

| Command | Purpose |
| --- | --- |
| `cos provider list` | Show built-in profiles, enabled/disabled state, transport, default model, and key requirement |
| `cos provider models opencode` | List models discovered through an OpenCode-backed profile |
| `cos provider models opencode --all` | Show the full OpenCode catalog without profile-prefix filtering |
| `cos provider use opencode --model opencode/big-pickle` | Write non-secret provider settings to `.env.local` |
| `cos provider check opencode` | Verify CLI availability, config, and model discovery |
| `cos provider check opencode --probe` | Send one small live JSON completion; `--force` allows a disabled profile |

`provider use` never writes API keys. Direct chat profiles use `COS_MODEL_API_KEY`; CLI-backed profiles use credentials already connected to OpenCode (`opencode auth login`). `provider use` validates the selected model against the discovered catalog when possible and warns rather than blocks when discovery is unavailable. Free-model labeling is derived from the `opencode/*` namespace; the app does not keep a duplicate model list.

| Profile | Status | Transport | Default model | Notes |
| --- | --- | --- | --- | --- |
| `custom` | enabled | chat | set `COS_MODEL_NAME` | Base URL supplied by `COS_MODEL_BASE_URL` |
| `openai` | enabled | chat | `gpt-4o-mini` | Requires `COS_MODEL_API_KEY` |
| `ollama` | enabled | chat | `qwen2.5-coder` | Local HTTP endpoint, no key required |
| `opencode-console` | enabled | chat | `glm-5.3-flash` | Paid inference; free-tier models are rejected |
| `opencode` | enabled | OpenCode CLI | `opencode/big-pickle` | Free `opencode/*` models, no Console key |
| `claude` | disabled | OpenCode CLI | requires `--model` | Reserved for `opencode auth login anthropic`; no `anthropic/*` models are discovered locally |
| `copilot` | disabled | OpenCode CLI | `github-copilot/gpt-5.3-codex` | Reserved for Copilot after `opencode auth login`; confirm the live catalog with `provider models copilot` |
| `google` | disabled | OpenCode CLI | `google/gemini-4-argon` | Reserved for Google after `opencode auth login`; confirm the live catalog with `provider models google` |

Disabled profiles remain visible and inspectable through `provider list`, `provider models`, and `provider check`, but `provider use` and runtime client construction reject them. A disabled profile is a product state, not an auth diagnosis: a profile can be enabled and still fail `--probe` because its provider is unauthenticated or the model is unavailable.

| Setting | Purpose |
| --- | --- |
| `COS_RUNTIME` | `auto` (default), `herdr`, `model`, or `fake` |
| `COS_MODEL_PROFILE` | Provider profile from the table above, default `custom` |
| `COS_OPENCODE_BIN` | OpenCode CLI binary, default `opencode` |
| `COS_MODEL_BASE_URL` | Base URL for chat profiles, e.g. `https://api.openai.com/v1` |
| `COS_MODEL_NAME` | Full provider/model selector, e.g. `opencode/big-pickle` |
| `COS_MODEL_API_KEY` | Optional bearer token for chat profiles; never persisted or logged |
| `COS_MODEL_TEMPERATURE` | Sampling temperature, default `0` |
| `COS_MODEL_MAX_TOKENS` | Optional `max_tokens` override for chat profiles |
| `COS_MODEL_TOOLS_ENABLED` | Enable scoped project tools for task assignments, default `true` |
| `COS_MODEL_TOOL_ROUNDS` | Maximum tool/model rounds before failing, default `6` |
| `COS_MODEL_COMMAND_ALLOWLIST` | Comma-separated exact commands, default `pytest -q,python -m pytest -q,uv run pytest -q` |
| `COS_MODEL_COMMAND_TIMEOUT_MS` | Command timeout, default `120000` |
| `COS_MODEL_MAX_FILE_CHARS` | Read/proposal character cap, default `12000` |

### OpenCode CLI transport

For CLI-backed profiles, `OpenCodeCliClient` runs:

```text
opencode run --model <full-selector> --format json --title cos-protocol --archived
```

It runs from `state/opencode/`, where the app writes an `opencode.json` that denies every OpenCode permission and overrides the `build` agent with `steps: 1`. OpenCode is therefore only a model transport; the app remains the only tool executor and approval authority. Streamed JSON `text` parts are concatenated. An optional `{"tool_calls":[...]}` (or single `{"name":...,"arguments":{...}}`) envelope is converted to OpenAI-style tool calls; otherwise the JSON object is treated as the final response. Token usage is summed from `step_finish` events.

Free-tier Console chat models are only available from inside OpenCode; direct Console inference returns HTTP `403` for them even with a key. The Docker image has no OpenCode CLI, and Compose pins `COS_RUNTIME=auto`; use `./app local` for provider-backed runs.

### Tool loop

For PM plan requests, the prompt includes the PM packet and `PMPlan` schema; the model must return one JSON object. For task assignments with tools enabled, the model receives OpenAI-style function schemas for:

| Tool | Risk | Behavior |
| --- | --- | --- |
| `list_files` | low | Glob inside the project; hides `.git`, `.venv`, caches, and dependencies |
| `read_file` | low | UTF-8 text from a contained path; denies `.env`, key/certificate files, and escapes |
| `write_file` | medium | Writes a file only after a human grants an approval; stores a unified diff as evidence |
| `replace_text` | medium | Exact one-shot patch with diff evidence and human approval |
| `run_command` | high | Exact allowlist match, no shell metacharacters, timeout, and human approval |

Every tool call emits `TOOL_EXECUTED`, `TOOL_DENIED`, or `TOOL_APPROVAL_REQUIRED` in the event log. A pending tool call writes `state/tool_runs/<RUN_ID>.json` and returns `PromptResult(pending=True)`. The orchestrator moves the task from `Running` to `Approval Required`. Manual resume is rejected while that decision is still pending; only a human Grant/Reject decision may unblock it. After the decision, `resume_task` re-dispatches the pending call: granted approvals are reused for that exact task/rationale, rejected approvals return a denial to the model, and the paused messages continue. Write and patch rationales include a content hash so an approval cannot be silently reused for different content. The final response must be a validated `task_result.v1` object and is written to the packet's result path. `files_changed` is overwritten with actual tool-written artifact paths whenever tools made changes.

If a chat endpoint rejects function schemas, `ChatCompletionClient` retries once without tools and falls back to structured JSON. `RuntimePort.auto_collect` still collects the result immediately, so a completed tool loop reaches Review without Herdr events.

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
| POST | `/tasks/{id}/resume` | Resume a paused in-app tool run after human approval |
| POST | `/tasks/{id}/dependencies` | Add a blocking dependency |
| POST | `/tasks/{id}/transition` | Direct state transition (state machine enforced) |
| GET | `/events?limit=50` | Recent audit events, including `TASK_EVALUATED` |
| GET | `/evaluation?project_id=&task_id=` | Evaluation summary or one task's evaluation record |
| POST | `/pm/cycle` | Run PM triage; retained for CLI/API, hidden in the dashboard |
| POST | `/schedule` | Dependency/capacity-aware assignment; `background: true` returns a job ID |
| GET | `/jobs` / `/jobs/{id}` | Background schedule/resume job status |
| GET | `/memory?scope=&scope_id=&key=` | Read memory entries |
| POST | `/memory` | Upsert a memory entry |
| POST | `/memory/render` | Regenerate Markdown projection |
| GET | `/budgets` | List budgets |
| POST | `/budgets` | Create/update a budget |
| GET | `/approvals` | Pending approvals (expires stale ones) |
| POST | `/approvals/request` | Explicitly request a human decision |
| POST | `/approvals/{id}/decide` | Grant/reject (agent names are rejected); auto-resumes a paused tool run |

Example:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8765/pm/cycle `
  -ContentType application/json -Body '{"project_id":"PROJECT-0001","schedule":true}'

# CLI/API flow: POST /schedule returns {"scheduled":["TASK-0001"]}.
# An empty list means there were no Ready tasks to assign.
# Dashboard flow: POST /schedule with {"background":true} returns a job ID;
# poll GET /jobs/{id} until status is succeeded or failed.
```

## Isolation plans

`plan_isolation` produces a least-privilege plan. High-priority/approval-required tasks get a Herdr worktree command; tasks with `isolation.docker_image` get a container command; everything else runs in the project workspace. These are plans recorded in the task packet, not a claim that Herdr is a sandbox. Review mounts and credentials before enabling container or worktree execution.
