# Chief of Staff AI

Local-first orchestration platform for multiple projects, persistent PM agents, and shared specialists. This app is standalone: it does not modify or publish any other repository, and it has no GitHub remote.

- [Architecture and build status](docs/00-architecture-review.md)
- [Technical design](docs/03-tech-design.md) — formal design, component/task/event/data diagrams, failure modes
- [Operations guide](docs/01-operations.md) — setup, CLI workflow, live Herdr steps, monitoring, dashboard
- [Protocol and API](docs/02-protocol-and-api.md) — Herdr CLI/socket protocol, task packets and results, REST endpoints
- [Agent skills](.opencode/skills/) — project-scoped OpenCode skills for CoS operations

## Setup

```powershell
uv sync
uv run cos init
uv run pytest -q        # 80 tests
uv run cos ui           # local dashboard at http://127.0.0.1:8765/ui
```

## Docker / launcher

The repo includes the same `./app` launcher pattern used by the restaurant management app:

```powershell
./app start                       # build + start container at http://127.0.0.1:8765/ui
./app cli project list            # run cos inside the container
./app logs                        # follow container logs
./app down                        # stop and remove the container
```

From Git Bash/WSL, use `./app.sh` instead of `./app`. The container persists state in `./state` and mounts the pilot repos under `/workspaces/...` read-only. Live Herdr control still belongs in a host Herdr pane; use `./app local` for that workflow.

## Dashboard

`http://127.0.0.1:8765/ui` is a project-first console with a deliberately short flow: **Create task → Schedule → Review → Done**. Pick a project in the sidebar to see its board, specialists, budget, memory, runs and approvals. Tasks created in the UI go straight to Ready; the PM cycle is no longer exposed on the screen (it remains available in the CLI/API). Action results survive the automatic refresh so a schedule is never silently "nothing happened".

## In-app model runtime

Herdr is no longer required for orchestration. Set `COS_RUNTIME=model` and point the app at any OpenAI-compatible chat completions endpoint (OpenAI, Ollama, vLLM, LM Studio, etc.):

```powershell
$env:COS_RUNTIME = "model"
$env:COS_MODEL_BASE_URL = "https://api.openai.com/v1"
$env:COS_MODEL_NAME = "gpt-4o-mini"
$env:COS_MODEL_API_KEY = "your-key"
uv run cos task schedule --project PROJECT-0002
```

The model receives the existing task packet and scoped memory, then returns a validated `TASK_COMPLETED` JSON document. The app writes it to `state/results/<RUN>.json`, validates it, consumes the run budget, and moves the task to Review immediately. No Herdr pane, socket, or `cos monitor` step is needed. Approval rules and human review are unchanged. The model has no shell or file tools in this version, so it produces structured analysis/reports rather than editing repositories.

## Self-check, evaluation, and learning

The app now checks and improves its own operating loop without changing pilot repositories:

```powershell
uv run cos selfcheck          # 6 local integrity checks; writes state/evaluation/*.json
uv run cos eval report        # project scores and recurring lessons
uv run cos eval task TASK-0001 --json
```

Completing a review records a `TASK_EVALUATED` audit event, stores a numeric score in `task.validation`, and writes a sanitized project-scoped `eval-<TASK>` memory. Those memories are already included in future task packets, so the next assignment sees the lessons. Free-form reviewer notes are used only as a presence signal; note text is not persisted in memory or review events.

Run from inside a Herdr pane only when you want live Herdr control. Projects added outside Herdr can be attached later with `uv run cos project attach PROJECT-0001` from a managed pane. The default `COS_RUNTIME=auto` preserves that behavior; unit tests use a fake runtime.
