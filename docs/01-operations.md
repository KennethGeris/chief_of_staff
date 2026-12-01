# Operations guide

## Local setup

```powershell
uv sync
uv run cos init
uv run pytest -q
```

`cos init` creates `state/db/cos.db` (SQLite), seeds the permission rules and the Global CoS agent, and makes the `messages`, `results`, `briefings`, `memory`, `evaluation`, `proposals`, and `tool_runs` directories. All state is local to `state/` under the app root. There is no remote or CI configured in this app.

Configuration is read from `COS_*` environment variables or local files (`.env` then `.env.local`):

| Variable | Default | Purpose |
| --- | --- | --- |
| `COS_ROOT` | app root | Project root |
| `COS_STATE_DIR` | `<root>/state` | Messages, results, memory, briefings |
| `COS_DB_PATH` | `<state>/db/cos.db` | SQLite source of truth |
| `COS_HERDR_BIN` | `herdr` | Herdr CLI binary |
| `COS_DEFAULT_AGENT_KIND` | `opencode` | Runtime kind for seeded agents |
| `COS_AGENT_TIMEOUT_MS` | `120000` | Agent prompt/wait timeout |
| `COS_MODEL_PROFILE` | `custom` | Provider profile/transport |
| `COS_OPENCODE_BIN` | `opencode` | OpenCode CLI binary for CLI-backed profiles |
| `COS_MODEL_TOOLS_ENABLED` | `true` | Enable scoped project tools in the model runtime |
| `COS_MODEL_TOOL_ROUNDS` | `6` | Maximum tool/model rounds per task |
| `COS_MODEL_COMMAND_ALLOWLIST` | `pytest -q,python -m pytest -q,uv run pytest -q` | Exact commands the agent may request |
| `COS_MODEL_COMMAND_TIMEOUT_MS` | `120000` | Allowlisted command timeout |
| `COS_MODEL_MAX_FILE_CHARS` | `12000` | Read/proposal character cap |

The pilot repositories (`restaurant_management`, `stock_trader`) are registered only as work directories. This app never pushes to or modifies their git remotes.

## Dockerized platform

The repo includes a Docker image and a launcher matching the restaurant management app convention.

```powershell
./app start              # PowerShell; Git Bash/WSL: ./app.sh start
./app cli project list   # run any cos command inside the container
./app logs               # follow logs
./app status
./app stop               # stop without removing
./app down               # stop and remove container/network
./app check              # host-side uv sync --frozen + pytest -q
./app local              # host-side dashboard with uv run cos ui
```

`./app start` creates `.env.local` from `.env.example` if needed, builds the image, and starts the dashboard/API at `http://127.0.0.1:8765/ui`. Override `COS_HOST` and `COS_PORT` in `.env.local` to change the published address.

The container:

- Uses Python 3.12 with `uv` and installs only the locked production dependencies.
- Runs `alembic upgrade head` and `cos init` on every start via `docker-entrypoint.sh`; both are idempotent.
- Persists `state/db/cos.db`, messages, results, memory, and briefings through a bind mount at `./state:/app/state`.
- Mounts the pilot repos read-only at `/workspaces/restaurant_management` and `/workspaces/stock_trader`.
- Serves `cos ui --host 0.0.0.0 --port 8765` and exposes `/health`.

When registering projects from inside the container, use the container paths:

```powershell
./app cli project add "Restaurant Management" /workspaces/restaurant_management
./app cli project add "Stock Trader" /workspaces/stock_trader
```

Do not mix host Windows paths and container paths in the same `state/db/cos.db`; use separate state directories if you need both views. To let container-side agents write to a pilot repo, edit `docker-compose.yml` and remove the `:ro` mount flag for that repo. Nothing in the container pushes to git.

The container intentionally has no Herdr CLI or socket access. Live agent control still runs from a host Herdr pane (`./app local`, then `herdr integration install opencode`). This keeps `HERDR_ENV` and `HERDR_PANE_ID` enforcement intact.

## Register a project

Outside a Herdr pane, project registration works but no workspace is created:

```powershell
uv run cos project add "Restaurant Management" ..\restaurant_management --max-runs 20
uv run cos project add "Stock Trader" ..\stock_trader --max-runs 20
uv run cos project list
```

Registering a project seeds a persistent PM agent plus per-project specialist instances (`dev-*`, `qa-*`, `architect-*`, etc.). Specialist names are scoped by project slug so contexts cannot bleed across projects.

If a project was registered outside Herdr and now needs live agents, attach a workspace from inside a Herdr pane instead of re-registering:

```powershell
uv run cos project attach PROJECT-0001
# alias: uv run cos agent attach PROJECT-0001
```

This creates the Herdr workspace, stores its ID and root pane on the existing project, and emits `PROJECT_WORKSPACE_ATTACHED`. The project, slug, agents and budgets are unchanged.

## Connect model providers

`cos provider` selects the model transport used by `COS_RUNTIME=model`:

| Profile | Status | Transport | Use for |
| --- | --- | --- | --- |
| `opencode` | enabled | OpenCode CLI | Free `opencode/*` chat models, no Console key needed |
| `claude` | disabled | OpenCode CLI | Reserved for Claude after `opencode auth login anthropic` |
| `copilot` | disabled | OpenCode CLI | Reserved for GitHub Copilot after `opencode auth login` |
| `google` | disabled | OpenCode CLI | Reserved for Google models after `opencode auth login` |
| `openai` / `custom` | enabled | Chat completions | Direct OpenAI-compatible endpoints |
| `ollama` | enabled | Chat completions | Local Ollama server |
| `opencode-console` | enabled | Chat completions | Paid OpenCode Console inference |

```powershell
uv run cos provider list
uv run cos provider models opencode
uv run cos provider models opencode --all
uv run cos provider use opencode --model opencode/big-pickle
uv run cos provider check opencode
uv run cos provider check opencode --probe
```

`provider use` sets `COS_RUNTIME`, `COS_MODEL_PROFILE`, and `COS_MODEL_NAME` in `.env.local`; chat profiles also set `COS_MODEL_BASE_URL`. It never writes API keys. Set `COS_MODEL_API_KEY` yourself for direct chat profiles, and use `opencode auth login` for CLI-backed providers. `provider models` filters the live `opencode models` catalog by profile prefix; `--all` shows the unfiltered catalog when a prefix does not match. Disabled profiles are inspectable but cannot be selected or run. `provider check --probe` sends one small live JSON request; add `--force` if you deliberately want to probe a disabled profile.

Free-tier chat models are only available from inside OpenCode; direct Console inference returns HTTP `403` for them. OpenCode runs from `state/opencode/` with every OpenCode permission denied, so the app remains the only tool executor and approval authority.

Docker Compose pins `COS_RUNTIME=auto` because the container has no OpenCode CLI. Use `./app local` for host-side provider-backed runs.

## Model runtime (no Herdr)

Set `COS_RUNTIME=model` (or use `cos provider use`) to run agents inside the app through the configured provider:

```powershell
uv run cos provider use opencode --model opencode/big-pickle
uv run cos task schedule --project PROJECT-0002
```

For a direct chat endpoint, set `COS_RUNTIME=model`, `COS_MODEL_PROFILE=openai` (or `custom`), `COS_MODEL_BASE_URL`, `COS_MODEL_NAME`, and `COS_MODEL_API_KEY` instead. For local Ollama use `http://127.0.0.1:11434/v1` on the host, or `http://host.docker.internal:11434/v1` from the container. `cos monitor` is not needed in this mode; approval rules and human review are unchanged.

The model runtime is now tool-using. For a task assignment it receives the validated packet plus scoped memory and can call:

- `list_files` and `read_file` inside the registered project, with `.git`, secrets, keys, caches, and path escapes denied.
- `write_file` and `replace_text`, which pause the task and store a unified diff under `state/proposals/` until a human grants an approval.
- `run_command`, limited to an exact `COS_MODEL_COMMAND_ALLOWLIST` entry, no shell metacharacters, with `COS_MODEL_COMMAND_TIMEOUT_MS`.

Read-only tools are allowed immediately. Writes and commands are denied by default and require `uv run cos approval decide <ID> --decision granted --by you` (or the dashboard's Grant button). Every tool call is audited as `TOOL_EXECUTED`, `TOOL_DENIED`, or `TOOL_APPROVAL_REQUIRED`.

When approval is required, the task moves to `Approval Required`; the paused conversation is stored at `state/tool_runs/<RUN>.json`. Manual resume is blocked until the recorded approval is granted or rejected, so the task board shows "Decide approval below" instead of a Resume button. After the decision, the app re-dispatches that exact tool call and continues the same model conversation. You can also resume manually after deciding:

```powershell
uv run cos task resume TASK-0003
```

The final response must be a `TASK_COMPLETED` document. The app writes and validates `state/results/<RUN>.json`, overwrites `files_changed` with actual tool-written artifacts, consumes the run budget, and moves the task to Review.

CLI `task schedule` remains synchronous. The dashboard uses `POST /schedule` with `background: true` and polls `GET /jobs/{id}`, so slow models do not block the page. Keep `COS_AGENT_TIMEOUT_MS` realistic for the selected model.

In Docker, pilot repos are still mounted read-only. Container-side read-only tools work; writes are rejected by the filesystem. Use the host runtime (`./app local`) for approval-gated edits to a pilot project. Nothing in the tool layer touches git remotes.

## Self-check, evaluation, and learning

Run the local integrity check before/after changes. It verifies state directories, database access, the result schema, task transitions, runtime selection, and model configuration without network calls:

```powershell
uv run cos selfcheck
uv run cos selfcheck --json
```

Reports are written to `state/evaluation/selfcheck-<UTC>.json` and the same check is available as `GET /selfcheck`.

Every human review now produces an evaluation:

```powershell
uv run cos task review TASK-0003 --approve --reviewer you
uv run cos eval task TASK-0003 --json
uv run cos eval report --project PROJECT-0001
```

The score is derived from structured validation evidence: validation result, acceptance-criterion coverage, validation steps, remaining issues, warnings, and the approval decision. The app stores `TASK_EVALUATED`, writes `task.validation.evaluation`, and creates a project-scoped memory keyed `eval-<TASK>`. That memory is included in later task packets, so evaluation becomes bounded local learning. Reviewer note text is never written to memory or review events; only its presence affects the score.

The dashboard also shows an **Evaluation** card with average score, recent outcomes, and recurring lessons. Its **Complete** action uses `/tasks/{id}/review`, so UI reviews feed the same loop as the CLI.

## Live Herdr setup

Run these commands **from inside a Herdr pane**; the adapter refuses control commands unless `HERDR_ENV=1` and `HERDR_PANE_ID` are set:

```powershell
herdr integration install opencode
uv run cos project add "Restaurant Management" ..\restaurant_management
uv run cos agent list --project PROJECT-0001
```

Expected injected environment in a managed pane: `HERDR_ENV=1`, `HERDR_WORKSPACE_ID`, `HERDR_TAB_ID`, `HERDR_PANE_ID`, `HERDR_SOCKET_PATH`. The socket client also requires `HERDR_SOCKET_PATH` for `cos monitor`.

## Daily workflow

```powershell
# 1. Capture incoming work
uv run cos task create PROJECT-0001 "Fix checkout bug" --criteria "Tests pass" --priority high

# 2. PM triage: decompose inbox tasks and prepare children
uv run cos pm cycle --project PROJECT-0001

# 3. Scheduler: dependency-aware, capacity-limited assignment
uv run cos task schedule --project PROJECT-0001 --max-tasks 4

# 4. Collect agent result files (validated JSON, never terminal scraping)
uv run cos task collect TASK-0003 --strict

# 5. Human review gate
uv run cos task review TASK-0003 --approve --by you

# 6. Briefing
uv run cos brief daily
```

The task lifecycle is:

`Inbox → Planned → Ready → Assigned → Running → Review → Completed`, with `Blocked`, `Failed`, `Cancelled`, and `Approval Required` side states. Every transition is audited in the `events` table.

The full lifecycle above remains the authoritative state machine. The dashboard presents a shorter view: tasks created there go straight to `Ready`, and queued legacy tasks get a single **Prepare** action. `uv run cos task prepare TASK-0003` also accepts `Planned → Ready`. Run `cos pm cycle` only when you want CLI/API decomposition of remaining `Inbox` tasks; it is not part of the dashboard flow.

PM planning is deterministic by default: a task description containing a `Subtasks:` list is decomposed into children with sequential dependencies. With `uv run cos pm cycle --use-agent` inside Herdr, the persistent PM agent writes a validated `PM_PLAN` JSON file instead; an invalid plan is rejected and the deterministic fallback is used.

## Approvals and budgets

High-risk actions create a pending approval and are **not** executed. Humans decide; agents cannot:

```powershell
uv run cos approval list
uv run cos approval decide APPROVAL-0001 --decision granted --by you
uv run cos approval request deploy.production "Release 1.2" --actor cos --expires-in-minutes 60

uv run cos budget set project PROJECT-0001 --max-runs 20 --max-minutes 600
uv run cos budget list
```

Default rules requiring approval include `deploy.production`, `external.communication`, `purchase`, `data.delete`, `security.infrastructure`, `irreversible`, `scope.expand`, `budget.exceed`, `tool.write_file`, `tool.replace_text`, and `tool.run_command`. Read-only `tool.read_file` and `tool.list_files` are low-risk and allowed. Exceeding a budget raises an `ApprovalRequiredError` before assignment.

## Memory

Four scopes are supported: `global`, `project`, `operational`, `agent`. SQLite is authoritative; Markdown is a human-readable projection under `state/memory/`.

```powershell
uv run cos memory write project PROJECT-0001 decisions "Use SQLite as source of truth" --tag architecture
uv run cos memory get project PROJECT-0001
uv run cos memory render project PROJECT-0001
```

Context packets only include global, project, operational, and the specific agent's own instance memory — never another project's memory. This is enforced by tests.

## Monitoring

`cos monitor` subscribes to Herdr events over the local socket and translates them into orchestration state:

```powershell
uv run cos monitor --once --timeout 2
uv run cos monitor --timeout 2 --cycles 10
```

Relevant event types: `pane.agent_status_changed`, `pane.output_matched`, `pane.exited`. A `blocked` agent status blocks its running task; recovery to `idle`/`done` unblocks it. Output matches trigger a scan for validated result files. On `events_lost`, the monitor reconciles agent state with `herdr agent get` before continuing.

Outside Herdr the monitor uses `FakeEventSource` and is safe for smoke tests but sees no live events.

## Dashboard and API

```powershell
uv run cos ui --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765/ui`. The console is project-first: the left sidebar lists registered projects with open-task counts, and the main panel changes with the selection.

- **Overview** — short orchestration guide, project cards, global task board, approval queue, specialists, runs, events and budgets. Add a project here with `+ Add project`.
- **Project view** (`/ui?project=PROJECT-0001`) — project details, scoped task board and specialists, plus an `Orchestrate` bar with: new task, schedule ready, memory note and approval request. The PM cycle is intentionally hidden from the screen. Each approval has an inline Grant/Reject control; each task has at most one contextual action (`Prepare`, `Start`, `Review`, `Complete`, or `Retry`). The Evaluation card summarizes learned review outcomes.

The page auto-refreshes every 30 seconds unless a form field is focused. Action results are stored briefly in `sessionStorage` and shown after the refresh, so an empty schedule or a successful assignment is always visible. All actions call the same JSON endpoints documented in `docs/02-protocol-and-api.md`; no separate dashboard backend is involved.

With a host provider selected (`COS_RUNTIME=model`, for example the free `opencode` profile), **Schedule ready** submits a background job and the console polls `/jobs/{id}` until the tool loop finishes. Tool activity is visible in its own card, and any pending write/command approval appears with its evidence file in the approvals table. Grant or Reject resumes the paused task automatically. The Dockerized dashboard pins `auto`, so it remains a deterministic dry run unless initiated from a Herdr pane; Herdr stays an optional live-pane transport. Run `./app local` to use the configured model provider in the UI.

## Verification checklist

```powershell
uv run pytest -q                       # 95 passed, 1 deprecation warning
uv run cos --help
uv run cos provider check opencode     # free models via local OpenCode CLI
uv run cos selfcheck                   # 7/7 local checks
uv run cos eval report
uv run alembic upgrade head            # fresh DB: baseline + agent capacity migration
```

Inside a Herdr pane, additionally confirm:

1. `herdr integration install opencode` succeeds.
2. `cos project add` creates a workspace and per-project agents.
3. `cos task assign` writes a task packet and the agent writes a result file.
4. `cos task collect` validates the result and moves the task to `Review`.
5. `cos task review --approve` completes the task.
6. `cos monitor --once` reports event stats without `events_lost`.
