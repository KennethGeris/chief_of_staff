from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from cos.config import Settings
from cos.db.base import utcnow
from cos.db.models import Agent, Approval, Event, ExecutionBudget, Task
from cos.db.session import engine_for, init_db, make_session_factory
from cos.domain.enums import RiskLevel, TaskStatus
from cos.runtime.base import RuntimePort
from cos.runtime.factory import get_runtime
from cos.runtime.fake import FakeRuntime
from cos.services.agent_resume import resume_task, tool_state_for_task
from cos.services.budgets import attach_budget_to_project, ensure_budget
from cos.services.governance import (
    GovernanceError,
    decide_approval,
    expire_approvals,
    request_approval,
    seed_rules,
)
from cos.services.errors import OrchestrationError
from cos.services.evaluation import evaluation_for_task, project_learning_summary
from cos.services.jobs import JobManager
from cos.services.memory import get_memory, render_scope, write_memory
from cos.services.orchestrator import (
    create_task,
    list_pending_approvals,
    list_projects,
    list_tasks,
    prepare_task,
    register_project,
    review_task,
    transition_task,
)
from cos.services.pm import run_pm_cycle
from cos.services.scheduler import add_dependency, schedule_ready_tasks
from cos.services.selfcheck import run_selfcheck
from cos.ui import render_dashboard

app = FastAPI(title="Chief of Staff API", version="0.1.0")
job_manager = JobManager()


@lru_cache(maxsize=1)
def _session_factory() -> sessionmaker[Session]:
    settings = Settings()
    engine = engine_for(settings)
    init_db(engine)
    factory = make_session_factory(engine)
    with factory() as session:
        seed_rules(session)
        session.commit()
    return factory


def get_session() -> Iterator[Session]:
    with _session_factory()() as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise


def _runtime(settings: Settings) -> RuntimePort:
    return get_runtime(settings, allow_fake=True) or FakeRuntime()


def _close_runtime(runtime: RuntimePort | None) -> None:
    close = getattr(runtime, "close", None)
    if callable(close):
        close()


def _schedule_job(settings: Settings, project_id: str | None, max_tasks: int) -> dict:
    with _session_factory()() as session:
        runtime = _runtime(settings)
        try:
            runs = schedule_ready_tasks(
                session,
                runtime=runtime,
                settings=settings,
                project_id=project_id,
                max_tasks=max_tasks,
            )
            session.commit()
            return {"scheduled": [run.task_id for run in runs]}
        except Exception:
            session.rollback()
            raise
        finally:
            _close_runtime(runtime)


def _resume_job(settings: Settings, task_id: str, approval_id: str | None, actor: str) -> dict:
    with _session_factory()() as session:
        runtime = _runtime(settings)
        if not hasattr(runtime, "resume_agent"):
            _close_runtime(runtime)
            raise RuntimeError("resume requires COS_RUNTIME=model")
        try:
            run = resume_task(
                session,
                task_id=task_id,
                approval_id=approval_id,
                runtime=runtime,
                settings=settings,
                actor=actor,
            )
            session.commit()
            return {"task_id": task_id, "run_id": run.id, "run_status": run.status}
        except Exception:
            session.rollback()
            raise
        finally:
            _close_runtime(runtime)


class ProjectCreate(BaseModel):
    name: str
    cwd: str
    description: str | None = None
    owner: str | None = None
    slug: str | None = None
    max_runs: int | None = None


class TaskCreate(BaseModel):
    project_id: str
    title: str
    description: str | None = None
    expected_outcome: str | None = None
    acceptance_criteria: list[str] = Field(default_factory=list)
    priority: str = "medium"
    required_role: str | None = None
    requires_approval: bool = False


class ApprovalDecision(BaseModel):
    decision: str
    decided_by: str


class ApprovalRequest(BaseModel):
    action: str
    rationale: str
    actor: str = "cos"
    risk: RiskLevel = RiskLevel.HIGH
    project_id: str | None = None
    subject_type: str = "action"
    subject_id: str = "-"
    expires_in_minutes: int | None = None


class DependencyCreate(BaseModel):
    depends_on_task_id: str


class PMRequest(BaseModel):
    project_id: str | None = None
    use_agent: bool = False
    schedule: bool = True
    max_tasks: int = 8


class ScheduleRequest(BaseModel):
    project_id: str | None = None
    max_tasks: int = 4
    background: bool = False


class ResumeRequest(BaseModel):
    actor: str = "you"


class MemoryWrite(BaseModel):
    scope: str
    scope_id: str
    key: str
    text: str
    tags: list[str] = Field(default_factory=list)


class BudgetCreate(BaseModel):
    scope_type: str
    scope_id: str
    max_runs: int | None = None
    max_minutes: int | None = None
    max_tokens: int | None = None
    period: str = "project"


class TransitionRequest(BaseModel):
    status: TaskStatus


class ReviewRequest(BaseModel):
    approve: bool = True
    reviewer: str = "you"
    note: str | None = None


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "chief-of-staff"}


@app.get("/selfcheck")
def selfcheck(session: Session = Depends(get_session)) -> dict:
    return run_selfcheck(Settings(), session)


@app.get("/ui", response_class=HTMLResponse)
def dashboard(project: str | None = None, session: Session = Depends(get_session)) -> str:
    return render_dashboard(session, project_id=project)


@app.get("/state")
def state(session: Session = Depends(get_session)) -> dict:
    return {
        "projects": [
            {
                "id": p.id,
                "name": p.name,
                "slug": p.slug,
                "status": p.status,
                "cwd": p.cwd,
            }
            for p in list_projects(session)
        ],
        "tasks": [
            {
                "id": t.id,
                "project_id": t.project_id,
                "title": t.title,
                "status": t.status,
                "priority": t.priority,
                "required_role": t.required_role,
            }
            for t in list_tasks(session)
        ],
        "agents": [
            {
                "name": a.name,
                "role": a.role,
                "scope": a.scope,
                "status": a.status,
                "project_id": a.project_id,
                "max_concurrent": a.max_concurrent,
            }
            for a in session.scalars(select(Agent)).all()
        ],
        "approvals": [
            {
                "id": a.id,
                "action": a.action,
                "risk": a.risk,
                "status": a.status,
            }
            for a in list_pending_approvals(session)
        ],
        "budgets": [
            {
                "id": b.id,
                "scope_type": b.scope_type,
                "scope_id": b.scope_id,
                "spent_runs": b.spent_runs,
                "max_runs": b.max_runs,
            }
            for b in session.scalars(select(ExecutionBudget)).all()
        ],
    }


@app.get("/projects")
def projects(session: Session = Depends(get_session)) -> list[dict]:
    return [
        {
            "id": p.id,
            "name": p.name,
            "slug": p.slug,
            "status": p.status,
            "cwd": p.cwd,
        }
        for p in list_projects(session)
    ]


@app.post("/projects", status_code=201)
def post_project(payload: ProjectCreate, session: Session = Depends(get_session)) -> dict:
    settings = Settings()
    # Do not persist fake workspace refs from the dry-run runtime.
    runtime = get_runtime(settings, allow_fake=False)
    try:
        project = register_project(
            session,
            name=payload.name,
            cwd=Path(payload.cwd),
            description=payload.description,
            owner=payload.owner,
            slug=payload.slug,
            runtime=runtime,
            settings=settings,
        )
        if payload.max_runs is not None:
            budget = ensure_budget(
                session, scope_type="project", scope_id=project.id, max_runs=payload.max_runs
            )
            attach_budget_to_project(session, project.id, budget.id)
    except OrchestrationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"id": project.id, "slug": project.slug, "cwd": project.cwd}


@app.get("/tasks")
def tasks(
    project_id: str | None = None,
    status: str | None = None,
    session: Session = Depends(get_session),
) -> list[dict]:
    return [
        {
            "id": t.id,
            "project_id": t.project_id,
            "title": t.title,
            "status": t.status,
            "priority": t.priority,
            "required_role": t.required_role,
        }
        for t in list_tasks(session, project_id=project_id, status=status)
    ]


@app.post("/tasks", status_code=201)
def post_task(payload: TaskCreate, session: Session = Depends(get_session)) -> dict:
    task = create_task(
        session,
        project_id=payload.project_id,
        title=payload.title,
        description=payload.description,
        expected_outcome=payload.expected_outcome,
        acceptance_criteria=payload.acceptance_criteria,
        priority=payload.priority,
        required_role=payload.required_role,
        requires_approval=payload.requires_approval,
    )
    # The dashboard uses a deliberately short flow: new tasks are ready to schedule.
    task = prepare_task(session, task.id)
    return {"id": task.id, "status": task.status}


@app.post("/tasks/{task_id}/prepare")
def post_prepare(task_id: str, session: Session = Depends(get_session)) -> dict:
    """Compressed Inbox/Planned -> Ready action used by the simplified console."""
    try:
        task = prepare_task(session, task_id)
    except OrchestrationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"id": task.id, "status": task.status}


@app.post("/tasks/{task_id}/review")
def post_review(
    task_id: str,
    payload: ReviewRequest,
    session: Session = Depends(get_session),
) -> dict:
    """Human review action; records an evaluation and learning memory."""
    try:
        task = review_task(
            session,
            task_id=task_id,
            approve=payload.approve,
            reviewer=payload.reviewer,
            note=payload.note,
            settings=Settings(),
        )
    except OrchestrationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "id": task.id,
        "status": task.status,
        "evaluation": (task.validation or {}).get("evaluation"),
    }


@app.post("/tasks/{task_id}/resume")
def post_resume_task(
    task_id: str,
    payload: ResumeRequest,
    session: Session = Depends(get_session),
) -> dict:
    """Resume an in-app tool run paused on a human approval."""
    settings = Settings()
    task = session.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"task not found: {task_id}")
    if task.status != TaskStatus.APPROVAL_REQUIRED.value:
        raise HTTPException(
            status_code=400, detail=f"task {task_id} is not awaiting approval"
        )
    state = tool_state_for_task(settings, task_id)
    if state is None:
        raise HTTPException(
            status_code=400, detail=f"task {task_id} has no paused tool run"
        )
    paused_approval_id = str(state.get("approval_id") or "")
    if paused_approval_id:
        approval = session.get(Approval, paused_approval_id)
        if approval is not None and approval.status == "pending":
            raise HTTPException(
                status_code=400,
                detail=f"approval {paused_approval_id} is still pending",
            )
    job_manager.configure(settings)
    return job_manager.submit(
        "resume",
        lambda: _resume_job(settings, task_id, None, payload.actor),
        project_id=task.project_id,
        task_ids=[task_id],
    )


@app.post("/tasks/{task_id}/dependencies")
def post_dependency(
    task_id: str, payload: DependencyCreate, session: Session = Depends(get_session)
) -> dict:
    try:
        dependency = add_dependency(
            session, task_id=task_id, depends_on_task_id=payload.depends_on_task_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"task_id": dependency.task_id, "depends_on": dependency.depends_on_task_id}


@app.post("/tasks/{task_id}/transition")
def post_transition(
    task_id: str, payload: TransitionRequest, session: Session = Depends(get_session)
) -> dict:
    from cos.domain.task_machine import InvalidTransition

    try:
        task = transition_task(session, task_id, payload.status, actor="api")
    except (ValueError, InvalidTransition) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"id": task.id, "status": task.status}


@app.get("/events")
def events(limit: int = 50, session: Session = Depends(get_session)) -> list[dict]:
    rows = session.scalars(select(Event).order_by(Event.sequence.desc()).limit(limit)).all()
    return [
        {
            "sequence": e.sequence,
            "type": e.event_type,
            "aggregate": e.aggregate_id,
            "actor": e.actor,
            "payload": e.payload,
        }
        for e in rows
    ]


@app.get("/evaluation")
def evaluation(
    project_id: str | None = None,
    task_id: str | None = None,
    session: Session = Depends(get_session),
) -> dict | list[dict]:
    if task_id:
        record = evaluation_for_task(session, task_id)
        if record is None:
            raise HTTPException(status_code=404, detail=f"no evaluation for {task_id}")
        return record
    if project_id:
        return project_learning_summary(session, project_id)
    return [
        project_learning_summary(session, row.id)
        for row in session.scalars(select(Project)).all()
    ]


@app.post("/pm/cycle")
def post_pm_cycle(payload: PMRequest, session: Session = Depends(get_session)) -> dict:
    settings = Settings()
    return run_pm_cycle(
        session,
        project_id=payload.project_id,
        runtime=_runtime(settings),
        settings=settings,
        use_agent=payload.use_agent,
        schedule=payload.schedule,
        max_tasks=payload.max_tasks,
    )


@app.post("/schedule")
def post_schedule(payload: ScheduleRequest, session: Session = Depends(get_session)) -> dict:
    settings = Settings()
    if payload.background:
        job_manager.configure(settings)
        return job_manager.submit(
            "schedule",
            lambda: _schedule_job(settings, payload.project_id, payload.max_tasks),
            project_id=payload.project_id,
        )
    runtime = _runtime(settings)
    try:
        runs = schedule_ready_tasks(
            session,
            runtime=runtime,
            settings=settings,
            project_id=payload.project_id,
            max_tasks=payload.max_tasks,
        )
    finally:
        _close_runtime(runtime)
    return {"scheduled": [run.task_id for run in runs]}


@app.get("/memory")
def memory_list(
    scope: str, scope_id: str, key: str | None = None, session: Session = Depends(get_session)
) -> list[dict]:
    return [
        {"key": e.key, "scope": e.scope, "content": e.content_text or e.content_ref}
        for e in get_memory(session, scope=scope, scope_id=scope_id, key=key)
    ]


@app.post("/memory", status_code=201)
def memory_post(payload: MemoryWrite, session: Session = Depends(get_session)) -> dict:
    settings = Settings()
    try:
        entry = write_memory(
            session,
            settings,
            scope=payload.scope,
            scope_id=payload.scope_id,
            key=payload.key,
            text=payload.text,
            tags=payload.tags,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"id": entry.id, "key": entry.key}


@app.post("/memory/render")
def memory_render_endpoint(
    payload: MemoryWrite, session: Session = Depends(get_session)
) -> dict:
    settings = Settings()
    path = render_scope(
        session, settings, scope=payload.scope, scope_id=payload.scope_id
    )
    return {"path": str(path)}


@app.get("/budgets")
def budgets(session: Session = Depends(get_session)) -> list[dict]:
    return [
        {
            "id": b.id,
            "scope_type": b.scope_type,
            "scope_id": b.scope_id,
            "max_runs": b.max_runs,
            "spent_runs": b.spent_runs,
            "max_minutes": b.max_minutes,
            "spent_minutes": b.spent_minutes,
        }
        for b in session.scalars(select(ExecutionBudget)).all()
    ]


@app.post("/budgets", status_code=201)
def budgets_post(payload: BudgetCreate, session: Session = Depends(get_session)) -> dict:
    budget = ensure_budget(
        session,
        scope_type=payload.scope_type,
        scope_id=payload.scope_id,
        max_runs=payload.max_runs,
        max_minutes=payload.max_minutes,
        max_tokens=payload.max_tokens,
        period=payload.period,
    )
    if payload.scope_type == "project":
        attach_budget_to_project(session, payload.scope_id, budget.id)
    return {"id": budget.id}


@app.get("/approvals")
def approvals(session: Session = Depends(get_session)) -> list[dict]:
    expire_approvals(session)
    return [
        {
            "id": a.id,
            "action": a.action,
            "risk": a.risk,
            "status": a.status,
            "requested_by": a.requested_by,
        }
        for a in list_pending_approvals(session)
    ]


@app.post("/approvals/request", status_code=201)
def approvals_request(
    payload: ApprovalRequest, session: Session = Depends(get_session)
) -> dict:
    approval = request_approval(
        session,
        action=payload.action,
        rationale=payload.rationale,
        actor=payload.actor,
        project_id=payload.project_id,
        subject_type=payload.subject_type,
        subject_id=payload.subject_id,
        risk=payload.risk,
        expires_at=(
            utcnow() + timedelta(minutes=payload.expires_in_minutes)
            if payload.expires_in_minutes is not None
            else None
        ),
    )
    return {"id": approval.id, "status": approval.status}


@app.post("/approvals/{approval_id}/decide")
def post_approval_decision(
    approval_id: str,
    payload: ApprovalDecision,
    session: Session = Depends(get_session),
) -> dict:
    try:
        approval = decide_approval(
            session,
            approval_id,
            decision=payload.decision,
            decided_by=payload.decided_by,
        )
    except GovernanceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    job: dict | None = None
    if approval.subject_type == "task" and approval.status in {"granted", "rejected"}:
        task = session.get(Task, approval.subject_id)
        settings = Settings()
        if (
            task is not None
            and task.status == TaskStatus.APPROVAL_REQUIRED.value
            and tool_state_for_task(settings, task.id) is not None
        ):
            # Commit the human decision before the worker observes it.
            session.commit()
            job_manager.configure(settings)
            job = job_manager.submit(
                "resume",
                lambda: _resume_job(
                    settings, task.id, approval.id, payload.decided_by
                ),
                project_id=task.project_id,
                task_ids=[task.id],
            )
    return {"id": approval.id, "status": approval.status, "job": job}


@app.get("/jobs")
def list_jobs(project_id: str | None = None) -> list[dict]:
    return job_manager.list(project_id=project_id)


@app.get("/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    job = job_manager.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"job not found: {job_id}")
    return job
