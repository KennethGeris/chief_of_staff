# Chief of Staff AI

Local-first orchestration platform for multiple projects, persistent PM agents, shared specialists, human approvals, budgets, memory, evaluation, CLI/API, and a dashboard.

This app is standalone: no GitHub remote, no push, no CI. Pilot repositories are registered only as work directories; their git state is never modified or published by this app.

> **Status:** All phases are implemented and committed in local history; the provider layer landed in `c7fe28b` and adds free OpenCode CLI transport plus catalog-driven model discovery. Automated checks pass: **114 offline tests** (1 live test skipped, 1 warning), **7/7** self-checks, and a healthy Docker core/API/dashboard. The host launcher is configured for `opencode/big-pickle`; `TASK-0002` is in `Review` and intentionally awaits a human decision. `copilot`, `google`, and `claude` profiles are defined but disabled until their auth and model catalogs are verified. No remote is configured and pilot repo git state is untouched. See [`docs/05-progress.md`](docs/05-progress.md) for the live checklist, [`docs/03-tech-design.md`](docs/03-tech-design.md) for architecture, and [`docs/04-ecosystem.md`](docs/04-ecosystem.md) for the visual map.

## Stack

| Layer | Choice |
| --- | --- |
| Core | Python 3.12, Typer CLI, FastAPI, server-rendered dashboard |
| Persistence | SQLite + Alembic; JSON/Markdown evidence under `state/` |
| Orchestration | Deterministic services, persistent PM agents, per-project specialists |
| Runtime | In-app `ModelRuntime` primary; Herdr optional behind `RuntimePort` |
| Providers | OpenCode CLI free models, OpenAI-compatible chat, Ollama; Claude/Copilot/Google profiles defined but disabled |
| Safety | Permission rules, human approvals, budgets, scoped tools, validated JSON |
| Local runtime | Docker Compose or host `uv`; `app.sh` / `app.ps1` launcher |

## Quick start

```powershell
uv sync
uv run cos init
uv run cos provider use opencode --model opencode/big-pickle
uv run cos provider check opencode --probe
uv run pytest -q
uv run cos ui
```

Open <http://127.0.0.1:8765/ui>. The dashboard flow is deliberately short: **Create task → Schedule → Review → Done**. Tasks created in the UI go straight to `Ready`; the PM cycle stays available in the CLI and API.

For an isolated container, use the launcher. PowerShell users run `./app`; Git Bash/WSL users run `./app.sh`:

```powershell
./app start                       # build + start container
./app cli project list            # run cos inside the container
./app logs                        # follow logs
./app down                        # stop and remove container/network
./app local                       # host dashboard with local model providers
```

The container persists state in `./state`, mounts pilot repos read-only under `/workspaces/`, and has no Herdr CLI or socket access. Docker Compose pins `COS_RUNTIME=auto`, so provider-backed runs use `./app local`.

## Provider profiles

```powershell
uv run cos provider list
uv run cos provider models opencode
uv run cos provider models opencode --all
uv run cos provider use opencode --model opencode/big-pickle
uv run cos provider check opencode
uv run cos provider check opencode --probe
```

| Profile | Status | Transport | Use for |
| --- | --- | --- | --- |
| `opencode` | enabled | OpenCode CLI | Free `opencode/*` chat models; no Console key |
| `claude` | disabled | OpenCode CLI | Reserved for `opencode auth login anthropic` |
| `copilot` | disabled | OpenCode CLI | Reserved for Copilot after `opencode auth login` |
| `google` | disabled | OpenCode CLI | Reserved for Google models after `opencode auth login` |
| `openai` / `custom` | enabled | Chat completions | Direct OpenAI-compatible endpoints |
| `ollama` | enabled | Chat completions | Local Ollama server |
| `opencode-console` | enabled | Chat completions | Paid OpenCode Console inference |

Model IDs come from `opencode models`; the app does not hardcode the free-model list. `provider models` filters the catalog by the profile prefix, and `--all` shows the unfiltered catalog when a prefix does not match. Disabled profiles remain inspectable but cannot be selected or run. `provider use` validates the selected model when discovery is available and only warns on a mismatch so offline setup still works. `provider check --probe` sends one small live JSON request; add `--force` to probe a disabled profile.

Free-tier Console chat models are only reachable from inside OpenCode; direct inference returns HTTP `403` for them. `cos provider use` writes only `COS_RUNTIME`, `COS_MODEL_PROFILE`, `COS_MODEL_NAME`, and `COS_MODEL_BASE_URL` for chat profiles. It never writes API keys. OpenCode runs from `state/opencode/` with all permissions denied, so the app remains the only tool executor and approval authority.

## Typical workflow

```powershell
uv run cos project add "Stock Trader" ../stock_trader --max-runs 20
uv run cos task create PROJECT-0002 "Inspect project" --criteria "Report top-level files"
uv run cos task schedule --project PROJECT-0002 --max-tasks 1
uv run cos task review TASK-0002 --approve --by you
uv run cos eval report --project PROJECT-0002
```

Run `uv run cos pm cycle --project PROJECT-0001` when you want CLI/API decomposition of inbox tasks. The dashboard intentionally hides that step.

## Safety model

- High-risk actions deny by default and require a human decision.
- Only a human may grant or reject approvals; agents cannot self-approve.
- Writes and commands are gated; read-only scoped tools run immediately.
- Every tool call is audited as `TOOL_EXECUTED`, `TOOL_DENIED`, or `TOOL_APPROVAL_REQUIRED`.
- Results must be valid `TASK_COMPLETED` JSON with non-empty validation evidence.
- Context packets include only global, current-project, operational, and the agent's own memory.
- Reviewer note text is never persisted in memory or review events.
- Pilot repositories are read-only with respect to git operations.

## Scripts

| Command | Purpose |
| --- | --- |
| `uv run cos init` | Create SQLite DB, seed policy, and prepare `state/` |
| `uv run cos provider use ...` | Select a non-secret provider profile in `.env.local` |
| `uv run cos task schedule` | Run dependency/capacity-aware assignment or the model tool loop |
| `uv run cos task review` | Human approve/reject with evaluation and learning |
| `uv run cos selfcheck` | Run 7/7 local integrity checks |
| `uv run pytest -q` | Run the 114-test offline suite |
| `$env:COS_LIVE_TESTS='1'; uv run pytest -q -m live` | Run the opt-in live provider probe |
| `uv run cos ui` | Serve the local dashboard at `http://127.0.0.1:8765/ui` |
| `./app start` / `./app local` | Start the container or host dashboard |

## Repository layout

```text
src/cos/
  cli.py, main.py, ui.py           CLI, FastAPI, dashboard
  domain/                          task machine, enums
  schemas/                         task, message, provider, evaluation envelopes
  services/                        orchestrator, PM, scheduler, governance, budgets, memory
  runtime/                         RuntimePort, Herdr, ModelRuntime, providers, tools, socket
migrations/                        Alembic schema versions
docs/                              architecture, operations, protocol, design, ecosystem, progress
.opencode/skills/                   six project-scoped agent skills
state/                             SQLite DB, messages, results, memory, evidence, OpenCode config
tests/                             unit, API, CLI, runtime, provider tests
app.sh / app.ps1                   launcher
docker-compose.yml                 deterministic container topology
```

## Verification

```powershell
uv run pytest -q                          # 114 passed, 1 skipped, 1 warning
uv run cos selfcheck                      # 7/7 local checks
uv run cos provider check opencode        # free models via OpenCode CLI
uv run cos provider check opencode --probe  # one live JSON round trip
$env:COS_LIVE_TESTS='1'; uv run pytest -q -m live  # opt-in live provider test
docker compose config --quiet
```

Live Herdr behavior remains a host-side check from a managed pane; it is intentionally not automated. See the operations guide for that checklist.

## Documentation

- [Technical design](docs/03-tech-design.md) — architecture, data model, runtime transports, failure modes
- [Ecosystem map](docs/04-ecosystem.md) — Mermaid visual index of the system, lifecycle, providers, data model, and roadmap
- [Progress](docs/05-progress.md) — phase checklist, verification status, and session log
- [Operations](docs/01-operations.md) — setup, provider setup, CLI workflow, Docker, Herdr, dashboard
- [Protocol and API](docs/02-protocol-and-api.md) — task packets, results, provider transports, REST endpoints
- [Architecture review](docs/00-architecture-review.md) — original decisions and build status
- [Agent skills](.opencode/skills/) — project-scoped OpenCode skills, including [COS technical design](.opencode/skills/cos-technical-design/SKILL.md)
