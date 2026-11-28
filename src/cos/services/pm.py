"""Persistent project-manager behavior.

Each project has a PM agent instance. Planning is deterministic by default;
when ``use_agent=True`` the PM agent writes a structured plan file that is
validated before it can change orchestration state.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from cos.agents.registry import seed_agents_for_project
from cos.config import Settings
from cos.db.models import Agent, Project, Task
from cos.domain.enums import AgentRole, TaskStatus
from cos.runtime.base import RuntimePort
from cos.schemas.messages import MessageEnvelope
from cos.schemas.pm import PMPlan, PMPlanRequest
from cos.services import orchestrator
from cos.services.event_bus import emit
from cos.services.ids import next_id
from cos.services.memory import scoped_memory
from cos.services.scheduler import add_dependency, schedule_ready_tasks


class PMError(RuntimeError):
    pass


_SUBTASK_HEADING = re.compile(r"^\s*subtasks?\s*:\s*$", re.IGNORECASE)


def ensure_pm_agent(
    session: Session,
    project: Project,
    *,
    runtime: RuntimePort | None = None,
    settings: Settings,
) -> Agent:
    """The PM instance is persistent; create it once and keep its pane stable."""
    agents = seed_agents_for_project(session, project, kind=settings.default_agent_kind)
    pm = next(agent for agent in agents if agent.role == AgentRole.PM.value)
    if runtime is not None and not pm.herdr_pane_id:
        root_pane = (project.notes or {}).get("root_pane_id")
        pane_id = root_pane or runtime.workspace_create(Path(project.cwd), project.slug).pane_id
        pm.herdr_pane_id = runtime.pane_split(pane_id, direction="down").pane_id
        info = runtime.agent_start(pm.name, pm.kind, pm.herdr_pane_id)
        pm.herdr_agent_name = info.name
        pm.herdr_session_ref = info.session_ref
        pm.status = info.status or "idle"
        session.flush()
    return pm


def deterministic_plan(task: Task) -> PMPlan:
    """Parse a simple ``Subtasks:`` list from the task description."""
    items: list[dict] = []
    in_section = False
    for raw_line in (task.description or "").splitlines():
        if _SUBTASK_HEADING.match(raw_line):
            in_section = True
            continue
        line = raw_line.strip()
        if not in_section:
            continue
        if not line.startswith(("-", "*")):
            if items:
                break
            continue
        items.append(
            {
                "title": line.lstrip("-* ").strip(),
                "description": f"Part of {task.id}: {task.title}",
                "expected_outcome": task.expected_outcome,
                "acceptance_criteria": list(task.acceptance_criteria or []),
                "priority": task.priority,
                "required_role": task.required_role,
            }
        )
    deps = [
        {"child_title": item["title"], "depends_on_title": previous["title"]}
        for previous, item in zip(items, items[1:])
    ]
    return PMPlan(
        task_id=task.id,
        subtasks=items,
        dependencies=deps,
        notes="deterministic decomposition",
    )


def build_plan_packet(
    session: Session, *, task: Task, pm: Agent, settings: Settings
) -> tuple[Path, dict]:
    settings.ensure_dirs()
    message_id = next_id(session, "PMPMSG")
    packet_path = settings.messages_dir / f"{message_id}.json"
    plan_path = settings.results_dir / f"plan-{task.id}.json"
    memory = [
        {
            "scope": entry.scope,
            "key": entry.key,
            "content": entry.content_text or entry.content_ref or "",
        }
        for entry in scoped_memory(session, project_id=task.project_id, agent=pm)
    ]
    request = PMPlanRequest(
        task_id=task.id,
        project_id=task.project_id,
        title=task.title,
        description=task.description or "",
        expected_outcome=task.expected_outcome or task.title,
        acceptance_criteria=list(task.acceptance_criteria or []),
        context_packet=str(packet_path),
        plan_path=str(plan_path),
        memory=memory,
    ).model_dump(mode="json")
    envelope = MessageEnvelope(
        message_id=message_id,
        type="PM_PLAN_REQUEST",
        correlation_id=task.id,
        task_id=task.id,
        run_id="-",
        project_id=task.project_id,
        sender={"kind": "agent", "id": "cos"},
        recipient={"kind": "agent", "id": pm.name},
        created_at=datetime.now(timezone.utc).isoformat(),
        payload=request,
    ).model_dump(mode="json")
    packet_path.write_text(
        json.dumps(envelope, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return packet_path, envelope


def request_agent_plan(
    session: Session,
    *,
    task: Task,
    pm: Agent,
    runtime: RuntimePort,
    settings: Settings,
) -> PMPlan:
    """Ask the persistent PM agent for a validated decomposition."""
    packet_path, envelope = build_plan_packet(session, task=task, pm=pm, settings=settings)
    plan_path = Path(envelope["payload"]["plan_path"])
    prompt = (
        f"PACKET_PATH: {packet_path}\n"
        f"RESULT_PATH: {plan_path}\n"
        "Read the PM planning packet. Decompose the task into concrete subtasks "
        f"and dependencies. Write a PM_PLAN JSON document to {plan_path}. "
        "Reply only with the plan file path."
    )
    runtime.agent_prompt(
        pm.name,
        prompt,
        wait=True,
        timeout_ms=settings.agent_timeout_ms,
    )
    if not plan_path.exists():
        raise PMError(f"PM agent did not write a plan file: {plan_path}")
    try:
        plan = PMPlan.model_validate(json.loads(plan_path.read_text(encoding="utf-8")))
    except Exception as exc:
        raise PMError(f"PM agent wrote an invalid plan: {exc}") from exc
    if plan.task_id != task.id:
        raise PMError(f"PM plan is for {plan.task_id}, expected {task.id}")
    return plan


def apply_plan(session: Session, *, task: Task, plan: PMPlan) -> list[Task]:
    """Create children, wire dependencies, and make the parent wait for them."""
    created: list[Task] = []
    by_title: dict[str, Task] = {}
    for item in plan.subtasks:
        child = orchestrator.create_task(
            session,
            project_id=task.project_id,
            parent_task_id=task.id,
            title=item.title,
            description=item.description,
            expected_outcome=item.expected_outcome,
            acceptance_criteria=item.acceptance_criteria,
            priority=item.priority,
            required_role=item.required_role,
            created_by="pm",
        )
        created.append(child)
        by_title[item.title] = child
    for dependency in plan.dependencies:
        child = by_title.get(dependency.child_title)
        parent = by_title.get(dependency.depends_on_title)
        if child is not None and parent is not None:
            add_dependency(
                session, task_id=child.id, depends_on_task_id=parent.id, dep_type="pm-plan"
            )
    for child in created:
        add_dependency(
            session, task_id=task.id, depends_on_task_id=child.id, dep_type="parent-waits"
        )
    emit(
        session,
        "PM_PLAN_APPLIED",
        aggregate_type="task",
        aggregate_id=task.id,
        project_id=task.project_id,
        task_id=task.id,
        actor="pm",
        payload={
            "subtasks": [child.id for child in created],
            "notes": plan.notes,
        },
    )
    return created


def run_pm_cycle(
    session: Session,
    *,
    project_id: str | None = None,
    runtime: RuntimePort | None = None,
    settings: Settings,
    use_agent: bool = False,
    schedule: bool = True,
    max_tasks: int = 8,
) -> dict:
    """Plan inbox tasks, then let the scheduler assign ready ones."""
    query = select(Project)
    if project_id:
        query = query.where(Project.id == project_id)
    projects = list(session.scalars(query).all())
    stats = {"projects": len(projects), "planned": 0, "subtasks": 0, "scheduled": 0}

    for project in projects:
        pm = ensure_pm_agent(session, project, runtime=runtime, settings=settings)
        inbox = list(
            session.scalars(
                select(Task).where(
                    (Task.project_id == project.id)
                    & (Task.status == TaskStatus.INBOX.value)
                )
            ).all()
        )[:max_tasks]
        for task in inbox:
            plan = None
            if use_agent and runtime is not None:
                try:
                    plan = request_agent_plan(
                        session, task=task, pm=pm, runtime=runtime, settings=settings
                    )
                except PMError as exc:
                    emit(
                        session,
                        "PM_PLAN_FAILED",
                        aggregate_type="task",
                        aggregate_id=task.id,
                        project_id=project.id,
                        task_id=task.id,
                        actor="pm",
                        payload={"error": str(exc)},
                    )
                    plan = None
            if plan is None:
                plan = deterministic_plan(task)
            stats["subtasks"] += len(apply_plan(session, task=task, plan=plan))
            orchestrator.prepare_task(session, task.id)
            for child in session.scalars(
                select(Task).where(Task.parent_task_id == task.id)
            ).all():
                if child.status == TaskStatus.INBOX.value:
                    orchestrator.prepare_task(session, child.id)
            stats["planned"] += 1

    emit(
        session,
        "PM_CYCLE_COMPLETED",
        aggregate_type="pm",
        aggregate_id=project_id or "global",
        actor="pm",
        payload=stats,
    )
    session.flush()

    if runtime is not None and schedule:
        runs = schedule_ready_tasks(
            session, runtime=runtime, settings=settings, project_id=project_id
        )
        stats["scheduled"] = len(runs)
    session.commit()
    return stats
