---
name: COS task lifecycle
description: Use when creating, planning, scheduling, assigning, collecting, reviewing, blocking, failing, or cancelling Chief of Staff tasks, or when writing task/PM result JSON.
---

# COS task lifecycle

The only authority for task transitions is `src/cos/domain/task_machine.py`. Do not mutate task status directly in SQL.

## Canonical states

`Inbox → Planned → Ready → Assigned → Running → Review → Completed`

Side states: `Blocked`, `Failed`, `Cancelled`, `Approval Required`.

Common recoveries:

- `Blocked → Ready` when the blocking agent recovers or dependency is satisfied.
- `Review → Running` when a result is rejected and rework is needed.
- `Failed → Ready` on retry.
- `Approval Required → Running` after a human grants approval; `→ Ready` if rejected.

## Standard workflow

```powershell
uv run cos provider use opencode --model opencode/big-pickle   # when COS_RUNTIME=model
uv run cos provider check opencode
uv run cos task create PROJECT-0001 "Fix checkout bug" --criteria "Tests pass" --priority high --role developer
uv run cos pm cycle --project PROJECT-0001
uv run cos task schedule --project PROJECT-0001 --max-tasks 4
uv run cos task collect TASK-0003 --strict
uv run cos task review TASK-0003 --approve --by you --note "LGTM"
```

Use explicit assignment only when scheduler role/capacity selection is not desired:

```powershell
uv run cos task depend TASK-0004 TASK-0003
uv run cos task assign TASK-0004 dev-platoric
```

`task assign` is Herdr-specific and requires a managed pane. `task schedule` requires either a Herdr pane (`COS_RUNTIME=auto` or `herdr`) or a configured provider profile (`COS_RUNTIME=model`); with the model runtime, Schedule runs the approval-gated tool loop and collects the result automatically. `task collect` and `task review` do not require a pane.

## PM planning

PM agents receive `PM_PLAN_REQUEST` and must return a validated `PM_PLAN` JSON document:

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

A mismatched `task_id`, invalid schema, or invalid dependency is rejected. The deterministic fallback decomposes descriptions containing `Subtasks:` and creates sequential dependencies.

## Specialist result contract

Specialists receive a task packet containing a `result_path` and must write this document there:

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

Rules:

- `task_id` must match the assigned task.
- `validation_performed` must contain at least one item.
- `files_changed` paths must stay inside the project directory; `--strict` also requires the files to exist.
- Missing or invalid results leave the task in `Running` and emit `RESULT_REJECTED`.
- Never infer completion from terminal text or agent chat.

See `docs/02-protocol-and-api.md` for the full packet and result schemas, `docs/04-ecosystem.md` for the lifecycle and provider diagrams, and the `cos-technical-design` skill for design invariants.
