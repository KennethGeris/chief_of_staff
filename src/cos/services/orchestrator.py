from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cos.agents.context_builder import build_assignment_packet
from cos.agents.registry import seed_agents_for_project, slugify
from cos.agents.result_parser import ResultError, load_result
from cos.config import Settings
from cos.db.base import utcnow
from cos.db.models import (
    Agent,
    AgentAssignment,
    AgentMessage,
    Approval,
    Project,
    Task,
    TaskRun,
)
from cos.domain.enums import ApprovalStatus, MessageType, TaskStatus
from cos.domain.task_machine import assert_transition
from cos.runtime.base import RuntimePort
from cos.schemas.task import TaskResult
from cos.services.budgets import check_budget, consume_run
from cos.services.event_bus import emit
from cos.services.errors import ApprovalRequiredError, OrchestrationError
from cos.services.evaluation import record_evaluation
from cos.services.governance import authorize
from cos.services.isolation import plan_isolation
from cos.services.governance import Authorization
from cos.services.ids import next_id
from cos.services.validation import validate_result


STATUS_EVENTS: dict[TaskStatus, str] = {
    TaskStatus.PLANNED: "TASK_PLANNED",
    TaskStatus.READY: "TASK_READY",
    TaskStatus.ASSIGNED: MessageType.TASK_ASSIGNED.value,
    TaskStatus.RUNNING: MessageType.TASK_STARTED.value,
    TaskStatus.REVIEW: MessageType.REVIEW_REQUESTED.value,
    TaskStatus.COMPLETED: MessageType.TASK_COMPLETED.value,
    TaskStatus.BLOCKED: MessageType.TASK_BLOCKED.value,
    TaskStatus.FAILED: MessageType.TASK_FAILED.value,
    TaskStatus.CANCELLED: "TASK_CANCELLED",
    TaskStatus.APPROVAL_REQUIRED: MessageType.APPROVAL_REQUIRED.value,
}


def _set_status(
    session: Session,
    task: Task,
    target: TaskStatus,
    *,
    actor: str = "core",
    payload: dict | None = None,
) -> None:
    assert_transition(task.status, target)
    previous = task.status
    task.status = target.value
    session.flush()
    emit(
        session,
        STATUS_EVENTS[target],
        aggregate_type="task",
        aggregate_id=task.id,
        project_id=task.project_id,
        task_id=task.id,
        actor=actor,
        payload={"from": previous, "to": target.value, **(payload or {})},
    )


def register_project(
    session: Session,
    *,
    name: str,
    cwd: str | Path,
    runtime: RuntimePort | None = None,
    settings: Settings,
    description: str | None = None,
    owner: str | None = None,
    slug: str | None = None,
    agent_kind: str | None = None,
) -> Project:
    path = Path(cwd).expanduser().resolve()
    if not path.is_dir():
        raise OrchestrationError(f"project directory does not exist: {path}")
    project_slug = slugify(slug or name)
    if session.scalar(select(Project).where(Project.slug == project_slug)) is not None:
        raise OrchestrationError(f"project slug already registered: {project_slug}")

    project = Project(
        id=next_id(session, "PROJECT"),
        slug=project_slug,
        name=name,
        description=description,
        owner=owner,
        status="active",
        cwd=str(path),
        notes={},
    )
    session.add(project)
    session.flush()

    if runtime is not None:
        workspace = runtime.workspace_create(path, project_slug)
        project.workspace_id = workspace.workspace_id
        project.notes = {"root_pane_id": workspace.pane_id, "tab_id": workspace.tab_id}
        session.flush()

    seed_agents_for_project(
        session, project, kind=agent_kind or settings.default_agent_kind
    )
    emit(
        session,
        "PROJECT_REGISTERED",
        aggregate_type="project",
        aggregate_id=project.id,
        project_id=project.id,
        actor="you",
        payload={"name": name, "cwd": str(path), "slug": project_slug},
    )
    return project


def attach_project_workspace(
    session: Session,
    *,
    project: Project,
    runtime: RuntimePort,
    actor: str = "you",
) -> Project:
    """Attach an existing local project to a new Herdr workspace.

    Used when a project was registered outside a Herdr pane and later needs
    live agents. It does not duplicate the project or its agents.
    """
    path = Path(project.cwd).expanduser().resolve()
    if not path.is_dir():
        raise OrchestrationError(f"project directory does not exist: {path}")
    workspace = runtime.workspace_create(path, project.slug)
    project.workspace_id = workspace.workspace_id
    notes = dict(project.notes or {})
    notes["root_pane_id"] = workspace.pane_id
    notes["tab_id"] = workspace.tab_id
    project.notes = notes
    session.flush()
    emit(
        session,
        "PROJECT_WORKSPACE_ATTACHED",
        aggregate_type="project",
        aggregate_id=project.id,
        project_id=project.id,
        actor=actor,
        payload={
            "workspace_id": workspace.workspace_id,
            "root_pane_id": workspace.pane_id,
        },
    )
    return project


def create_task(
    session: Session,
    *,
    project_id: str,
    title: str,
    description: str | None = None,
    expected_outcome: str | None = None,
    acceptance_criteria: list[str] | None = None,
    priority: str = "medium",
    required_role: str | None = None,
    created_by: str = "you",
    requires_approval: bool = False,
    parent_task_id: str | None = None,
    isolation: dict | None = None,
) -> Task:
    if session.get(Project, project_id) is None:
        raise OrchestrationError(f"project not found: {project_id}")
    task = Task(
        id=next_id(session, "TASK"),
        project_id=project_id,
        parent_task_id=parent_task_id,
        title=title,
        description=description,
        expected_outcome=expected_outcome,
        acceptance_criteria=list(acceptance_criteria or []),
        priority=priority,
        required_role=required_role,
        isolation=isolation,
        status=TaskStatus.INBOX.value,
        requires_approval=requires_approval,
        created_by=created_by,
    )
    session.add(task)
    session.flush()
    emit(
        session,
        MessageType.TASK_CREATED.value,
        aggregate_type="task",
        aggregate_id=task.id,
        project_id=project_id,
        task_id=task.id,
        actor=created_by,
        payload={"title": title, "priority": priority},
    )
    return task


def prepare_task(session: Session, task_id: str) -> Task:
    """Move a task Inbox -> Planned -> Ready, or Planned -> Ready."""
    task = session.get(Task, task_id)
    if task is None:
        raise OrchestrationError(f"task not found: {task_id}")
    if task.status not in (
        TaskStatus.INBOX.value,
        TaskStatus.PLANNED.value,
        TaskStatus.READY.value,
    ):
        raise OrchestrationError(
            f"task {task_id} cannot be prepared from {task.status}"
        )
    if task.status == TaskStatus.INBOX.value:
        _set_status(session, task, TaskStatus.PLANNED)
    if task.status == TaskStatus.PLANNED.value:
        _set_status(session, task, TaskStatus.READY)
    return task


def latest_run(session: Session, task_id: str) -> TaskRun | None:
    return session.scalar(
        select(TaskRun).where(TaskRun.task_id == task_id).order_by(TaskRun.attempt.desc())
    )


def latest_run_for_agent(session: Session, agent_id: str) -> TaskRun | None:
    """Most recent run for an agent, used by the monitor on status changes."""
    return session.scalar(
        select(TaskRun)
        .where(
            (TaskRun.agent_id == agent_id)
            & (TaskRun.status.in_(["assigned", "running"]))
        )
        .order_by(TaskRun.started_at.desc(), TaskRun.created_at.desc())
    )


def assign_task(
    session: Session,
    *,
    task_id: str,
    agent_id: str,
    runtime: RuntimePort,
    settings: Settings,
    actor: str = "cos",
    prompt: str | None = None,
) -> TaskRun:
    task = session.get(Task, task_id)
    agent = session.get(Agent, agent_id)
    if task is None:
        raise OrchestrationError(f"task not found: {task_id}")
    if agent is None:
        raise OrchestrationError(f"agent not found: {agent_id}")
    if agent.project_id != task.project_id:
        raise OrchestrationError(
            f"agent {agent.name} belongs to a different project than {task.id}"
        )
    if task.status != TaskStatus.READY.value:
        assert_transition(task.status, TaskStatus.ASSIGNED)

    check_budget(session, scope_type="project", scope_id=task.project_id, actor=actor)
    if task.isolation is None:
        task.isolation = plan_isolation(session, task, settings).as_dict()
        session.flush()

    auth: Authorization = authorize(
        session,
        "agent.task.execute",
        actor=actor,
        project_id=task.project_id,
        subject_type="task",
        subject_id=task.id,
    )
    if not auth.allowed:
        raise ApprovalRequiredError(auth.approval_id or "", auth.action)

    project = session.get(Project, task.project_id)
    if project is None:
        raise OrchestrationError(f"project not found: {task.project_id}")

    pane_id = agent.herdr_pane_id
    if not pane_id:
        root_pane = (project.notes or {}).get("root_pane_id", "w-test:p1")
        pane_id = runtime.pane_split(root_pane, direction="right").pane_id
        if runtime.persistent_refs:
            agent.herdr_pane_id = pane_id
    agent_name = agent.herdr_agent_name or agent.name
    if not agent.herdr_agent_name:
        info = runtime.agent_start(agent.name, agent.kind, pane_id)
        agent_name = info.name
        if runtime.persistent_refs:
            agent.herdr_agent_name = info.name
            agent.herdr_session_ref = info.session_ref
            agent.status = info.status or "idle"

    run = TaskRun(
        id=next_id(session, "RUN"),
        task_id=task.id,
        agent_id=agent.id,
        attempt=task.attempt + 1,
        status="assigned",
        herdr_pane_id=pane_id if runtime.persistent_refs else None,
        herdr_agent_name=agent_name if runtime.persistent_refs else None,
        herdr_session_ref=agent.herdr_session_ref if runtime.persistent_refs else None,
    )
    session.add(run)
    session.flush()
    task.attempt += 1
    session.add(
        AgentAssignment(
            id=next_id(session, "ASSIGN"),
            task_id=task.id,
            agent_id=agent.id,
            role_in_task=agent.role,
            assigned_at=utcnow(),
        )
    )
    session.flush()

    packet_path, _envelope = build_assignment_packet(
        session, task=task, run=run, agent=agent, settings=settings
    )
    run.prompt_ref = str(packet_path)
    task.assigned_agent_id = agent.id
    _set_status(session, task, TaskStatus.ASSIGNED, actor=actor)

    result_path = settings.results_dir / f"{run.id}.json"
    prompt_text = prompt or (
        f"TASK_PACKET_PATH: {packet_path}\n"
        f"RESULT_PATH: {result_path}\n"
        f"Read the task packet. Follow its acceptance criteria. "
        f"Write a structured task_result.v1 JSON report to {result_path}. "
        "Reply only with the result file path when done."
    )

    run.status = "running"
    run.started_at = utcnow()
    _set_status(session, task, TaskStatus.RUNNING, actor=actor)

    # In-process runtimes need the current transaction and project boundary to
    # expose scoped tools. Herdr ignores this optional context.
    runtime.bind_context(
        session=session,
        settings=settings,
        task=task,
        run=run,
        agent=agent,
        agent_name=agent_name,
        packet_path=str(packet_path),
        result_path=str(result_path),
        actor=actor,
    )

    try:
        response = runtime.agent_prompt(
            agent_name,
            prompt_text,
            wait=True,
            timeout_ms=settings.agent_timeout_ms,
        )
    except Exception as exc:
        run.status = "failed"
        run.error = str(exc)
        run.ended_at = utcnow()
        session.flush()
        _set_status(session, task, TaskStatus.FAILED, actor=actor, payload={"error": str(exc)})
        raise

    if response.pending:
        run.status = "awaiting_approval"
        run.error = None
        session.flush()
        _set_status(
            session,
            task,
            TaskStatus.APPROVAL_REQUIRED,
            actor=actor,
            payload={"approval_id": response.approval_id},
        )
        emit(
            session,
            "TOOL_RUN_PAUSED",
            aggregate_type="run",
            aggregate_id=run.id,
            project_id=task.project_id,
            task_id=task.id,
            actor=actor,
            payload={"approval_id": response.approval_id},
        )
        return run

    if runtime.auto_collect:
        try:
            collect_result(
                session,
                task_id=task.id,
                settings=settings,
                result_path=result_path,
                runtime=runtime,
                actor=actor,
                tokens=response.tokens,
            )
        except Exception as exc:
            run.status = "failed"
            run.error = f"auto-collect failed: {exc}"
            run.ended_at = utcnow()
            session.flush()
            _set_status(
                session,
                task,
                TaskStatus.FAILED,
                actor=actor,
                payload={"error": run.error},
            )
            raise
    return run


def collect_result(
    session: Session,
    *,
    task_id: str,
    settings: Settings,
    result_path: str | Path | None = None,
    runtime: RuntimePort | None = None,
    actor: str = "core",
    strict: bool = False,
    tokens: int | None = None,
) -> TaskResult:
    task = session.get(Task, task_id)
    if task is None:
        raise OrchestrationError(f"task not found: {task_id}")
    if task.status != TaskStatus.RUNNING.value:
        raise OrchestrationError(f"task {task_id} is {task.status}, not running")
    run = latest_run(session, task_id)
    if run is None:
        raise OrchestrationError(f"task {task_id} has no execution run")

    path = Path(result_path) if result_path else settings.results_dir / f"{run.id}.json"
    result = load_result(path, expected_task_id=task.id)
    report = validate_result(session, result, task, settings, strict=strict)
    run.result_ref = str(path)
    run.ended_at = utcnow()
    run.status = "review"
    task.validation = {
        "schema": "task_result.v1",
        "validated_at": utcnow().isoformat(),
        "validation_performed": result.validation_performed,
        "remaining_issues": result.remaining_issues,
        "report": report,
    }
    consume_run(session, run, tokens=tokens)
    session.flush()
    _set_status(session, task, TaskStatus.REVIEW, actor=actor)
    session.add(
        AgentMessage(
            id=next_id(session, "MSGDB"),
            task_id=task.id,
            run_id=run.id,
            project_id=task.project_id,
            type=MessageType.TASK_COMPLETED.value,
            direction="agent->cos",
            sender=agent_name_for_run(session, run),
            recipient="cos",
            payload=result.model_dump(mode="json"),
            correlation_id=task.id,
        )
    )
    session.flush()
    if result.decision_needed.type == "human" and runtime is not None:
        runtime.notification_show(f"Decision needed: {task.id}", result.decision_needed.detail)
    return result


def agent_name_for_run(session: Session, run: TaskRun) -> str:
    agent = session.get(Agent, run.agent_id)
    return agent.name if agent else "unknown"


def review_task(
    session: Session,
    *,
    task_id: str,
    approve: bool,
    reviewer: str = "you",
    note: str | None = None,
    settings: Settings | None = None,
) -> Task:
    task = session.get(Task, task_id)
    if task is None:
        raise OrchestrationError(f"task not found: {task_id}")
    auth = authorize(
        session,
        "task.review",
        actor=reviewer,
        project_id=task.project_id,
        subject_type="task",
        subject_id=task.id,
    )
    if not auth.allowed:
        raise ApprovalRequiredError(auth.approval_id or "", auth.action)
    if task.status != TaskStatus.REVIEW.value:
        raise OrchestrationError(f"task {task_id} is not awaiting review")

    target = TaskStatus.COMPLETED if approve else TaskStatus.RUNNING
    _set_status(
        session,
        task,
        target,
        actor=reviewer,
        payload={"approved": approve, "feedback_present": bool(note)},
    )
    if approve:
        task.completed_at = utcnow()
        task.validation = {**(task.validation or {}), "reviewed_by": reviewer}
    evaluation = record_evaluation(
        session,
        task=task,
        approve=approve,
        reviewer=reviewer,
        note=note,
        settings=settings,
    )
    emit(
        session,
        MessageType.REVIEW_RESULT.value,
        aggregate_type="task",
        aggregate_id=task.id,
        project_id=task.project_id,
        task_id=task.id,
        actor=reviewer,
        payload={
            "approved": approve,
            "feedback_present": bool(note),
            "score": evaluation["score"],
        },
    )
    session.flush()
    return task


def block_task(session: Session, *, task_id: str, reason: str, actor: str = "core") -> Task:
    task = session.get(Task, task_id)
    if task is None:
        raise OrchestrationError(f"task not found: {task_id}")
    _set_status(session, task, TaskStatus.BLOCKED, actor=actor, payload={"reason": reason})
    return task


def fail_task(session: Session, *, task_id: str, reason: str, actor: str = "core") -> Task:
    task = session.get(Task, task_id)
    if task is None:
        raise OrchestrationError(f"task not found: {task_id}")
    run = latest_run(session, task_id)
    if run is not None:
        run.status = "failed"
        run.error = reason
        run.ended_at = utcnow()
    _set_status(session, task, TaskStatus.FAILED, actor=actor, payload={"reason": reason})
    return task


def cancel_task(session: Session, *, task_id: str, actor: str = "you") -> Task:
    task = session.get(Task, task_id)
    if task is None:
        raise OrchestrationError(f"task not found: {task_id}")
    _set_status(session, task, TaskStatus.CANCELLED, actor=actor)
    return task


def transition_task(
    session: Session,
    task_id: str,
    target: TaskStatus,
    *,
    actor: str = "core",
    payload: dict | None = None,
) -> Task:
    """Public, audited transition helper for schedulers and monitors."""
    task = session.get(Task, task_id)
    if task is None:
        raise OrchestrationError(f"task not found: {task_id}")
    _set_status(session, task, target, actor=actor, payload=payload)
    return task


def list_projects(session: Session) -> list[Project]:
    return list(session.scalars(select(Project).order_by(Project.created_at)).all())


def list_tasks(
    session: Session, *, project_id: str | None = None, status: str | None = None
) -> list[Task]:
    query = select(Task)
    if project_id:
        query = query.where(Task.project_id == project_id)
    if status:
        query = query.where(Task.status == status)
    return list(session.scalars(query.order_by(Task.created_at)).all())


def list_pending_approvals(session: Session) -> list[Approval]:
    return list(
        session.scalars(
            select(Approval)
            .where(Approval.status == ApprovalStatus.PENDING.value)
            .order_by(Approval.requested_at)
        ).all()
    )


def daily_brief(
    session: Session, *, settings: Settings, as_of: datetime | None = None
) -> tuple[Path, str]:
    """Render a daily briefing as Markdown and persist it locally."""
    settings.ensure_dirs()
    as_of = as_of or datetime.now(timezone.utc) - timedelta(days=1)
    counts = dict(
        session.execute(select(Task.status, func.count(Task.id)).group_by(Task.status)).all()
    )
    projects = list_projects(session)
    approvals = list_pending_approvals(session)
    active_runs = list(
        session.scalars(select(TaskRun).where(TaskRun.status == "running")).all()
    )
    completed = list(
        session.scalars(
            select(Task).where(
                (Task.status == TaskStatus.COMPLETED.value)
                & (Task.completed_at >= as_of)
            )
        ).all()
    )
    blockers = list(
        session.scalars(select(Task).where(Task.status == TaskStatus.BLOCKED.value)).all()
    )
    at_risk = [p for p in projects if p.status in {"at_risk", "on_hold"}]

    lines = [
        "# Daily briefing",
        "",
        f"Generated: {datetime.now(timezone.utc).isoformat()}",
        "",
        "## Portfolio health",
        "",
        f"- Projects: {len(projects)}",
        f"- At risk / on hold: {len(at_risk)}",
        "",
        "## Task status",
        "",
    ]
    for status in TaskStatus:
        lines.append(f"- {status.value}: {counts.get(status.value, 0)}")
    lines.extend(["", "## Active agent runs", ""])
    if active_runs:
        for run in active_runs:
            lines.append(f"- {run.id}: {run.herdr_agent_name or run.agent_id} ({run.task_id})")
    else:
        lines.append("- None")
    lines.extend(["", "## Completed since last briefing", ""])
    lines.extend([f"- {t.id}: {t.title}" for t in completed] or ["- None"])
    lines.extend(["", "## Blockers", ""])
    lines.extend([f"- {t.id}: {t.title}" for t in blockers] or ["- None"])
    lines.extend(["", "## Pending approvals", ""])
    lines.extend([f"- {a.id}: {a.action} ({a.risk})" for a in approvals] or ["- None"])
    lines.extend(["", "## Recommended next actions", ""])
    if approvals:
        lines.append("- Decide pending approvals before continuing affected work.")
    if blockers:
        lines.append("- Inspect blocked tasks and clear dependencies.")
    if not approvals and not blockers:
        lines.append("- Continue with the highest-priority ready tasks.")
    lines.append("")

    text = "\n".join(lines)
    day = (as_of + timedelta(days=1)).date() if isinstance(as_of, datetime) else date.today()
    path = settings.briefings_dir / f"daily-{day.isoformat()}.md"
    path.write_text(text, encoding="utf-8")
    return path, text
