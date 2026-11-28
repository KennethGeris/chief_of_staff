---
name: COS Herdr runtime
description: Use when debugging Herdr control, OpenCode panes, agent status events, socket subscriptions, event loss, or the Chief of Staff monitor.
---

# COS Herdr runtime

All Herdr interaction is behind `RuntimePort` (`src/cos/runtime/base.py`) and all event streams are behind `EventSourcePort`. Do not call `herdr` directly from orchestration code.

## Context guard

`HerdrAdapter.check_context()` requires `HERDR_ENV=1` and `HERDR_PANE_ID`. Outside a managed pane it raises `HerdrContextError` before launching a subprocess. Live tests must run inside a Herdr pane.

Expected injected variables: `HERDR_ENV`, `HERDR_WORKSPACE_ID`, `HERDR_TAB_ID`, `HERDR_PANE_ID`, `HERDR_SOCKET_PATH`.

## CLI surface

The adapter wraps JSON-producing commands such as:

- `herdr workspace create --cwd <path> --label <label> --no-focus`
- `herdr pane split <pane> --direction right|down --no-focus`
- `herdr agent start <name> --kind <kind> --pane <pane>`
- `herdr agent prompt <name> <text> --wait --timeout <ms>`
- `herdr agent get|wait <name> [--until ...] --timeout <ms>`
- `herdr worktree create --cwd <path> --branch <branch> --no-focus`
- `herdr notification show <title> --body <body>`

Agent names match `[a-z][a-z0-9_-]{0,31}`. Herdr states are `idle`, `working`, `blocked`, `done`, `unknown`.

## Socket events

`HerdrSocketClient` speaks newline-delimited JSON over `HERDR_SOCKET_PATH` (Windows named pipe or Unix domain socket):

```json
{"id":"cos-abc123","method":"ping","params":{}}
{"id":"cos-abc123","result":{"type":"pong"}}
```

`events.subscribe` is a long-lived connection: the first matching response acknowledges with `subscription_started`, then later lines are pushed events. `session.snapshot` is bootstrap-only, not a subscription.

CoS subscribes to `pane.agent_status_changed` and `pane.output_matched`.

## Monitor behavior

```powershell
uv run cos monitor --once --timeout 2
uv run cos monitor --timeout 2 --cycles 10
```

Event translation:

- `working` → agent heartbeat.
- `blocked` → running task becomes `Blocked`.
- `idle`/`done` after `blocked` → task returns to `Ready`.
- `pane.output_matched` → poll for a validated result file and collect it.
- `pane.exited` → clear agent pane/session refs and audit.

On `events_lost`, treat cached state as stale: resubscribe, take `session.snapshot` on another connection, reconcile with authoritative `herdr agent get` reads, and audit `RUNTIME_RECONCILED`. Never replay queued events onto a later snapshot.

See `docs/02-protocol-and-api.md` for exact frames and `docs/03-tech-design.md` section 5 for the recovery sequence diagram.
