from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cos.agents.registry import SPECIALIST_PREFIXES
from cos.config import Settings
from cos.db.models import Agent, Task, TaskDependency, TaskRun
from cos.domain.enums import AgentRole, TaskStatus
from cos.runtime.base import RuntimePort
from cos.services.event_bus import emit
from cos.services.orchestrator import (
    assign_task,
    block_task,
    transition_task,
)

ROLE_ORDER: tuple[str, ...] = (
    AgentRole.DEVELOPER.value,
    AgentRole.ARCHITECT.value,
    AgentRole.RESEARCHER.value,
    AgentRole.QA.value,
    AgentRole.REVIEWER.value,
    AgentRole.ANALYST.value,
    AgentRole.WRITER.value,
    AgentRole.AUTOMATION.value,
)


def dependencies_satisfied(session: Session, task: Task) -> tuple[bool, list[str]]:
    deps = session.scalars(
        select(TaskDependency).where(TaskDependency.task_id == task.id)
    ).all()
    pending: list[str] = []
    for dependency in deps:
        parent = session.get(Task, dependency.depends_on_task_id)
        if parent is None or parent.status != TaskStatus.COMPLETED.value:
            pending.append(dependency.depends_on_task_id)
    return not pending, pending


def add_dependency(
    session: Session, *, task_id: str, depends_on_task_id: str, dep_type: str = "blocks"
) -> TaskDependency:
    if task_id == depends_on_task_id:
        raise ValueError("a task cannot depend on itself")
    existing = session.scalar(
        select(TaskDependency).where(
            (TaskDependency.task_id == task_id)
            & (TaskDependency.depends_on_task_id == depends_on_task_id)
        )
    )
    if existing:
        return existing
    dependency = TaskDependency(
        id=f"DEP-{task_id}-{depends_on_task_id}"[:64],
        task_id=task_id,
        depends_on_task_id=depends_on_task_id,
        type=dep_type,
    )
    session.add(dependency)
    session.flush()
    return dependency


def refresh_dependencies(session: Session, *, project_id: str | None = None) -> None:
    query = select(Task).where(
        (Task.status == TaskStatus.READY.value)
        | (Task.status == TaskStatus.BLOCKED.value)
    )
    if project_id:
        query = query.where(Task.project_id == project_id)
    for task in session.scalars(query).all():
        satisfied, pending = dependencies_satisfied(session, task)
        if task.status == TaskStatus.READY.value and not satisfied:
            block_task(
                session,
                task_id=task.id,
                reason=f"dependency: waiting for {', '.join(pending)}",
                actor="scheduler",
            )
        elif task.status == TaskStatus.BLOCKED.value and satisfied:
            transition_task(
                session,
                task.id,
                TaskStatus.READY,
                actor="scheduler",
                payload={"reason": "dependencies satisfied"},
            )


def active_run_count(session: Session, agent_id: str) -> int:
    return int(
        session.scalar(
            select(func.count(TaskRun.id)).where(
                (TaskRun.agent_id == agent_id)
                & (TaskRun.status.in_(["assigned", "running"]))
            )
        )
        or 0
    )


def _candidate_roles(task: Task) -> tuple[str, ...]:
    if task.required_role:
        return (task.required_role,)
    return ROLE_ORDER


def schedule_ready_tasks(
    session: Session,
    *,
    runtime: RuntimePort,
    settings: Settings,
    project_id: str | None = None,
    max_tasks: int = 4,
    actor: str = "scheduler",
) -> list[TaskRun]:
    """Dependency-aware, capacity-limited concurrent assignment."""
    refresh_dependencies(session, project_id=project_id)
    query = (
        select(Task)
        .where(Task.status == TaskStatus.READY.value)
        .order_by(
            Task.priority.desc(),
            Task.created_at,
        )
    )
    if project_id:
        query = query.where(Task.project_id == project_id)
    runs: list[TaskRun] = []
    for task in session.scalars(query).all():
        if len(runs) >= max_tasks:
            break
        for role in _candidate_roles(task):
            agent = session.scalar(
                select(Agent).where(
                    (Agent.project_id == task.project_id) & (Agent.role == role)
                )
            )
            if agent is None or agent.status == "blocked":
                continue
            if active_run_count(session, agent.id) >= (agent.max_concurrent or 1):
                continue
            runs.append(
                assign_task(
                    session,
                    task_id=task.id,
                    agent_id=agent.id,
                    runtime=runtime,
                    settings=settings,
                    actor=actor,
                )
            )
            break
    return runs


def emit_schedule_summary(session: Session, runs: list[TaskRun]) -> None:
    emit(
        session,
        "SCHEDULE_SUMMARY",
        aggregate_type="scheduler",
        aggregate_id="global",
        actor="scheduler",
        payload={"assigned": [run.task_id for run in runs]},
    )
