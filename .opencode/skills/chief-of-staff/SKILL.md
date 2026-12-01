---
name: Chief of Staff
description: Use when working on the local Chief of Staff orchestration platform, its architecture, CLI, API, runtime adapters, or agent workflow.
---

# Chief of Staff platform

This project is a local-first orchestration platform rooted at the current repository directory. It manages multiple projects with one Global CoS agent, a persistent PM agent per project, and per-project specialist agent instances.

## Architecture in one page

- The deterministic Python core owns state, transitions, policy, budgets, and audit.
- `HerdrAdapter`, `HerdrSocketClient`, and `ModelRuntime` are transports only. Herdr and model APIs are not approval authorities or security sandboxes.
- SQLite (`state/db/cos.db`) is the source of truth. Markdown under `state/memory/` is a human-readable projection.
- Work is exchanged as validated JSON files (`TASK_ASSIGNED` packets, `TASK_COMPLETED` results, `PM_PLAN` plans). Never scrape terminal output for deliverables.
- Specialist agents are named per project (for example `dev-platoric`, `dev-stock`) so contexts do not bleed across projects.

Read `docs/03-tech-design.md` for diagrams and detailed design, `docs/04-ecosystem.md` for the Mermaid visual index, `docs/05-progress.md` for current status, `docs/01-operations.md` for runbooks, and `docs/02-protocol-and-api.md` for wire formats. Use the `cos-technical-design` skill for the compact architecture map and change checklist.

## Command map

```powershell
uv run cos init
uv run cos provider list
uv run cos provider use opencode --model opencode/big-pickle
uv run cos provider check opencode
uv run cos project add "Restaurant Management" ..\restaurant_management
uv run cos project list
uv run cos project attach PROJECT-0001       # from a Herdr pane, for projects added outside Herdr
uv run cos agent list --project PROJECT-0001
uv run cos task create PROJECT-0001 "Title" --criteria "Tests pass"
uv run cos pm cycle --project PROJECT-0001
uv run cos task schedule --project PROJECT-0001
uv run cos task collect TASK-0003 --strict
uv run cos task review TASK-0003 --approve --reviewer you
uv run cos eval report --project PROJECT-0001
uv run cos eval task TASK-0003 --json
uv run cos selfcheck
uv run cos monitor --once
uv run cos ui
```

## Docker launcher

`./app start` (PowerShell) or `./app.sh start` (Git Bash/WSL) builds and starts the dashboard/API container at `http://127.0.0.1:8765/ui`. Use `./app cli <args>` to run `cos` inside it, `./app logs` to follow output, and `./app down` to remove it. The container has no Herdr CLI/socket access and no OpenCode CLI. Compose pins `COS_RUNTIME=auto`, so provider-backed runs use `./app local` on the host; live Herdr control also stays on the host from a managed pane.

## Dashboard orchestration

`/ui` is a project-first console. Select a project in the sidebar for `/ui?project=<id>`. The simplified flow is **Create task → Schedule → Review → Done**: newly created tasks go straight to Ready, the PM cycle is hidden from the screen, and each task row has at most one contextual action. `Orchestrate` also stores memory notes and requests approvals; approvals are decided inline by a human. Results are persisted across the 30-second auto-refresh so they are never silently lost. The Evaluation card shows stored scores and recurring lessons; the Complete action calls `/tasks/<id>/review` so UI reviews feed the learning loop. These actions call the same JSON endpoints as the CLI. With `COS_RUNTIME=model` and a configured provider profile, Schedule runs the approval-gated model tool loop and moves tasks to Review immediately; with `auto`, it is a dry run unless launched from a Herdr pane.

## Guardrails

1. Keep everything local: no GitHub remote, push, Actions, or modification of pilot repos' git state.
2. Run `uv run pytest -q` and `uv run cos selfcheck` after code changes; migrations must upgrade cleanly from an empty DB.
3. High-risk actions require human approval through `cos approval`. Agents cannot decide their own approvals.
4. Do not bypass `RuntimePort`, `task_machine`, `event_bus`, `collect_result`, or budget checks.
5. Live Herdr control requires `HERDR_ENV=1` and `HERDR_PANE_ID`; outside Herdr, control commands are intentionally refused. The model runtime instead requires explicit `COS_RUNTIME=model` and never persists pane refs.
6. Register pilot repos only as work directories; they are read-only with respect to git operations.
