from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from cos.db.base import utcnow
from cos.db.models import ExecutionBudget, Project, Task, TaskRun
from cos.services.errors import ApprovalRequiredError
from cos.services.governance import authorize
from cos.services.ids import next_id


def ensure_budget(
    session: Session,
    *,
    scope_type: str,
    scope_id: str,
    max_runs: int | None = None,
    max_minutes: int | None = None,
    max_tokens: int | None = None,
    period: str = "project",
) -> ExecutionBudget:
    budget = session.scalar(
        select(ExecutionBudget).where(
            (ExecutionBudget.scope_type == scope_type)
            & (ExecutionBudget.scope_id == scope_id)
        )
    )
    if budget is None:
        budget = ExecutionBudget(
            id=next_id(session, "BUDGET"),
            scope_type=scope_type,
            scope_id=scope_id,
            max_runs=max_runs,
            max_minutes=max_minutes,
            max_tokens=max_tokens,
            period=period,
        )
        session.add(budget)
        session.flush()
        return budget
    for field, value in (
        ("max_runs", max_runs),
        ("max_minutes", max_minutes),
        ("max_tokens", max_tokens),
        ("period", period),
    ):
        if value is not None:
            setattr(budget, field, value)
    session.flush()
    return budget


def attach_budget_to_project(session: Session, project_id: str, budget_id: str) -> None:
    project = session.get(Project, project_id)
    if project is None:
        raise ValueError(f"project not found: {project_id}")
    project.budget_id = budget_id
    session.flush()


def check_budget(
    session: Session, *, scope_type: str, scope_id: str, actor: str = "cos"
) -> ExecutionBudget | None:
    """Raise ApprovalRequiredError when a configured limit is already exhausted."""
    budget = session.scalar(
        select(ExecutionBudget).where(
            (ExecutionBudget.scope_type == scope_type)
            & (ExecutionBudget.scope_id == scope_id)
        )
    )
    if budget is None:
        return None
    exceeded = (
        (budget.max_runs is not None and budget.spent_runs >= budget.max_runs)
        or (budget.max_minutes is not None and budget.spent_minutes >= budget.max_minutes)
        or (budget.max_tokens is not None and budget.spent_tokens >= budget.max_tokens)
    )
    if not exceeded:
        return budget
    auth = authorize(
        session,
        "budget.exceed",
        actor=actor,
        project_id=scope_id if scope_type == "project" else None,
        subject_type=scope_type,
        subject_id=scope_id,
        rationale=f"{scope_type} {scope_id} has exhausted its execution budget",
    )
    if not auth.allowed:
        raise ApprovalRequiredError(auth.approval_id or "", auth.action)
    return budget


def project_budget(session: Session, project_id: str) -> ExecutionBudget | None:
    project = session.get(Project, project_id)
    if project is None or not project.budget_id:
        return None
    return session.get(ExecutionBudget, project.budget_id)


def consume_run(
    session: Session,
    run: TaskRun,
    *,
    minutes: int | None = None,
    tokens: int | None = None,
) -> ExecutionBudget | None:
    task = session.get(Task, run.task_id)
    if task is None:
        return None
    budget = project_budget(session, task.project_id)
    if budget is None:
        return None

    if minutes is None and run.started_at is not None:
        delta = utcnow() - run.started_at
        minutes = max(0, int(delta.total_seconds() // 60))
    minutes = minutes or 0
    tokens = tokens or 0

    budget.spent_runs += 1
    budget.spent_minutes += minutes
    budget.spent_tokens += tokens
    run.metrics = {
        **(run.metrics or {}),
        "minutes": minutes,
        "tokens": tokens,
    }
    session.flush()
    return budget
