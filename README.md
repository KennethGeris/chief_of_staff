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
uv run pytest -q        # 69 tests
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

`http://127.0.0.1:8765/ui` is a project-first console. Pick a project in the sidebar to see its task board, agents, budget, memory, runs and approvals. From that screen you can register projects, create tasks, run a PM cycle, schedule ready tasks, decide approvals, advance tasks, and store memory notes. Live agent execution still requires a Herdr pane; the screen drives the deterministic core and `cos monitor --once` ingests results on the host.

Run from inside a Herdr pane when you want live agent control. Projects added outside Herdr can be attached later with `uv run cos project attach PROJECT-0001` from a managed pane. Outside Herdr, the runtime adapter refuses control commands; unit tests use a fake runtime. Live Herdr setup requires `herdr integration install opencode` from a managed pane.
