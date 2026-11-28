---
name: COS governance
description: Use when handling Chief of Staff approvals, permission rules, risk levels, budgets, expiry, or any high-risk or irreversible action.
---

# COS governance

Governance is deterministic and centralized. Agents do not decide approvals; humans do.

## Permission rules

`PermissionRule` rows in `permission_rule` map action patterns to risk and `requires_approval`.

- Exact action matches win.
- Among prefix matches, the longest prefix wins.
- Protected actions create a pending approval and are not executed until a human grants it.

Defaults requiring approval include `deploy.production`, `external.communication`, `purchase`, `data.delete`, `security.infrastructure`, `irreversible`, `scope.expand`, and `budget.exceed`.

## Approval workflow

```powershell
uv run cos approval list
uv run cos approval request deploy.production "Release 1.2" --actor cos --expires-in-minutes 60
uv run cos approval decide APPROVAL-0001 --decision granted --by you
```

`decide_approval` accepts only `granted` or `rejected`, rejects empty `decided_by`, rejects agent names, and rejects self-decision by the requester. `cos approval list` expires stale pending approvals first; `expire_approvals` audits each expiry.

Do not work around a pending approval by using a raw runtime command.

## Budgets

Budgets can be attached to a project or scoped to other entities:

```powershell
uv run cos budget set project PROJECT-0001 --max-runs 20 --max-minutes 600 --max-tokens 500000
uv run cos budget list
```

`assign_task` checks budgets before prompting an agent. Exhaustion raises `ApprovalRequiredError` before assignment. `collect_result` consumes run/minute/token usage and audits it.

## Isolation is advisory

`plan_isolation` records a least-privilege plan in the task packet:

- `container` when `isolation.docker_image` is set.
- `worktree` for high/critical priority, approval-required, or explicit worktree requests.
- `workspace` otherwise.

Herdr is not a sandbox. Operators must review mounts, branch names, and credentials before container/worktree execution. See `docs/03-tech-design.md` sections 8–9 and `docs/01-operations.md`.
