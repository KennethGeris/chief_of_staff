from __future__ import annotations

import json
import os
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import typer
from sqlalchemy import select
from sqlalchemy.orm import Session

from cos.agents.registry import seed_global_agent
from cos.config import Settings
from cos.db.base import utcnow
from cos.db.models import Agent, Event, ExecutionBudget, Project, Task
from cos.db.session import engine_for, init_db, make_session_factory
from cos.domain.enums import RiskLevel
from cos.runtime.base import RuntimePort
from cos.runtime.factory import get_runtime
from cos.runtime.fake import FakeRuntime
from cos.runtime.herdr import HerdrAdapter, HerdrContextError, HerdrError
from cos.runtime.providers import (
    PROFILES,
    ProviderError,
    ProviderProfile,
    ProviderTransport,
    build_completion_client,
    ensure_opencode_config,
    extract_json_object,
    get_model_catalog,
    get_profile,
    is_free_opencode_model,
)
from cos.runtime.socket_client import HerdrSocketClient
from cos.services.agent_resume import resume_task, tool_state_for_task
from cos.services.budgets import attach_budget_to_project, ensure_budget
from cos.services.evaluation import evaluation_for_task, project_learning_summary
from cos.services.governance import (
    decide_approval,
    expire_approvals,
    request_approval,
    seed_rules,
)
from cos.services.memory import get_memory, render_scope, write_memory
from cos.services.monitor import (
    FakeEventSource,
    HerdrEventSource,
    MonitorService,
)
from cos.services.errors import OrchestrationError
from cos.services.orchestrator import (
    assign_task,
    attach_project_workspace,
    block_task,
    cancel_task,
    collect_result,
    create_task,
    daily_brief,
    fail_task,
    list_pending_approvals,
    list_projects,
    list_tasks,
    prepare_task,
    register_project,
    review_task,
)
from cos.services.pm import run_pm_cycle
from cos.services.scheduler import add_dependency, schedule_ready_tasks
from cos.services.selfcheck import run_selfcheck, write_selfcheck_report

app = typer.Typer(no_args_is_help=True, help="Chief of Staff orchestration CLI")
task_app = typer.Typer(no_args_is_help=True, help="Task lifecycle commands")
project_app = typer.Typer(no_args_is_help=True, help="Project commands")
agent_app = typer.Typer(no_args_is_help=True, help="Agent commands")
approval_app = typer.Typer(no_args_is_help=True, help="Approval commands")
brief_app = typer.Typer(no_args_is_help=True, help="Briefing commands")
memory_app = typer.Typer(no_args_is_help=True, help="Memory commands")
budget_app = typer.Typer(no_args_is_help=True, help="Execution budget commands")
pm_app = typer.Typer(no_args_is_help=True, help="Project manager commands")
event_app = typer.Typer(no_args_is_help=True, help="Audit event commands")
eval_app = typer.Typer(no_args_is_help=True, help="Evaluation and learning commands")
provider_app = typer.Typer(no_args_is_help=True, help="Model provider commands")

app.add_typer(task_app, name="task")
app.add_typer(project_app, name="project")
app.add_typer(agent_app, name="agent")
app.add_typer(approval_app, name="approval")
app.add_typer(brief_app, name="brief")
app.add_typer(memory_app, name="memory")
app.add_typer(budget_app, name="budget")
app.add_typer(pm_app, name="pm")
app.add_typer(event_app, name="event")
app.add_typer(eval_app, name="eval")
app.add_typer(provider_app, name="provider")


@contextmanager
def _db(settings: Settings) -> Iterator[Session]:
    engine = engine_for(settings)
    init_db(engine)
    with make_session_factory(engine)() as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise


def _runtime(settings: Settings) -> RuntimePort | None:
    return get_runtime(settings, allow_fake=False)


def _runtime_or_fake(settings: Settings) -> RuntimePort:
    return get_runtime(settings, allow_fake=True) or FakeRuntime()


def _close_runtime(runtime: RuntimePort | None) -> None:
    close = getattr(runtime, "close", None)
    if callable(close):
        close()


def _upsert_env_file(path: Path, values: dict[str, str], remove: tuple[str, ...] = ()) -> None:
    """Update non-secret launcher settings without rewriting comments."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    updated: list[str] = []
    seen: set[str] = set()
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line else ""
        if key in values:
            updated.append(f"{key}={values[key]}")
            seen.add(key)
        elif key in remove:
            continue
        else:
            updated.append(line)
    for key, value in values.items():
        if key not in seen:
            updated.append(f"{key}={value}")
    path.write_text("\n".join(updated).rstrip() + "\n", encoding="utf-8")


def _find_agent(session: Session, name_or_id: str) -> Agent:
    agent = session.get(Agent, name_or_id)
    if agent is None:
        agent = session.scalar(select(Agent).where(Agent.name == name_or_id))
    if agent is None:
        raise typer.BadParameter(f"agent not found: {name_or_id}")
    return agent


@app.command()
def init() -> None:
    """Initialize the local database and seed baseline policy + Global CoS agent."""
    settings = Settings()
    settings.ensure_dirs()
    with _db(settings) as session:
        seed_rules(session)
        seed_global_agent(session, kind=settings.default_agent_kind)
    typer.echo(f"Initialized local database: {settings.db_path}")


@project_app.command("add")
def project_add(
    name: str,
    cwd: str,
    description: str | None = typer.Option(None),
    owner: str | None = typer.Option(None),
    slug: str | None = typer.Option(None),
    max_runs: int | None = typer.Option(None, help="Project execution budget"),
) -> None:
    settings = Settings()
    runtime = _runtime(settings)
    if runtime is None:
        typer.echo(
            "Warning: not inside a Herdr pane; project registered without a workspace."
        )
    with _db(settings) as session:
        project = register_project(
            session,
            name=name,
            cwd=Path(cwd),
            description=description,
            owner=owner,
            slug=slug,
            runtime=runtime,
            settings=settings,
        )
        if max_runs is not None:
            budget = ensure_budget(
                session, scope_type="project", scope_id=project.id, max_runs=max_runs
            )
            attach_budget_to_project(session, project.id, budget.id)
    typer.echo(f"Registered {project.id} {project.slug} at {project.cwd}")


@project_app.command("attach")
@agent_app.command("attach")
def project_attach(project_id: str) -> None:
    """Create a Herdr workspace for an already-registered project."""
    settings = Settings()
    runtime = _runtime(settings)
    if runtime is None:
        raise typer.BadParameter("project attach requires a Herdr pane")
    with _db(settings) as session:
        project = session.get(Project, project_id)
        if project is None:
            raise typer.BadParameter(f"project not found: {project_id}")
        try:
            attached = attach_project_workspace(
                session, project=project, runtime=runtime
            )
        except (HerdrError, OrchestrationError) as exc:
            raise typer.BadParameter(str(exc)) from exc
    typer.echo(
        f"Attached {attached.id} {attached.slug} to workspace {attached.workspace_id}"
    )


@project_app.command("list")
def project_list() -> None:
    settings = Settings()
    with _db(settings) as session:
        for project in list_projects(session):
            typer.echo(
                f"{project.id}\t{project.slug}\t{project.status}\t{project.cwd}"
            )


@agent_app.command("list")
def agent_list(project: str | None = typer.Option(None)) -> None:
    settings = Settings()
    with _db(settings) as session:
        query = select(Agent)
        if project:
            query = query.where(Agent.project_id == project)
        for agent in session.scalars(query.order_by(Agent.name)):
            typer.echo(
                f"{agent.name}\t{agent.role}\t{agent.scope}\t{agent.kind}\t{agent.status}"
            )


@agent_app.command("capacity")
def agent_capacity(name: str, max_concurrent: int = typer.Option(1, min=1)) -> None:
    settings = Settings()
    with _db(settings) as session:
        agent = _find_agent(session, name)
        agent.max_concurrent = max_concurrent
    typer.echo(f"{agent.name} max_concurrent={agent.max_concurrent}")


@task_app.command("create")
def task_create(
    project: str,
    title: str,
    criteria: list[str] = typer.Option([], "--criteria"),
    priority: str = typer.Option("medium"),
    outcome: str | None = typer.Option(None),
    role: str | None = typer.Option(None, help="Required specialist role"),
    description: str | None = typer.Option(None),
    requires_approval: bool = typer.Option(False),
) -> None:
    settings = Settings()
    with _db(settings) as session:
        task = create_task(
            session,
            project_id=project,
            title=title,
            description=description,
            expected_outcome=outcome,
            acceptance_criteria=criteria,
            priority=priority,
            required_role=role,
            requires_approval=requires_approval,
        )
    typer.echo(f"Created {task.id} [{task.status}] {task.title}")


@task_app.command("list")
def task_list(
    project: str | None = typer.Option(None),
    status: str | None = typer.Option(None),
) -> None:
    settings = Settings()
    with _db(settings) as session:
        for task in list_tasks(session, project_id=project, status=status):
            typer.echo(f"{task.id}\t{task.status}\t{task.priority}\t{task.title}")


@task_app.command("prepare")
def task_prepare(task_id: str) -> None:
    settings = Settings()
    with _db(settings) as session:
        task = prepare_task(session, task_id)
    typer.echo(f"{task.id} is {task.status}")


@task_app.command("depend")
def task_depend(task_id: str, depends_on: str) -> None:
    settings = Settings()
    with _db(settings) as session:
        add_dependency(session, task_id=task_id, depends_on_task_id=depends_on)
    typer.echo(f"{task_id} now depends on {depends_on}")


@task_app.command("assign")
def task_assign(task_id: str, agent: str) -> None:
    settings = Settings()
    runtime = _runtime(settings)
    try:
        with _db(settings) as session:
            selected = _find_agent(session, agent)
            run = assign_task(
                session,
                task_id=task_id,
                agent_id=selected.id,
                runtime=runtime or HerdrAdapter(settings.herdr_bin),
                settings=settings,
            )
    except HerdrContextError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(f"Assigned {task_id} to {selected.name} as {run.id}")


@task_app.command("schedule")
def task_schedule(
    project: str | None = typer.Option(None),
    max_tasks: int = typer.Option(4, min=1),
) -> None:
    settings = Settings()
    runtime = _runtime(settings)
    if runtime is None:
        raise typer.BadParameter("task schedule requires a Herdr pane")
    with _db(settings) as session:
        runs = schedule_ready_tasks(
            session, runtime=runtime, settings=settings, project_id=project, max_tasks=max_tasks
        )
    typer.echo(f"Scheduled {len(runs)} task(s): {', '.join(run.task_id for run in runs) or '-'}")


@task_app.command("collect")
def task_collect(
    task_id: str,
    result_file: str | None = typer.Option(None),
    strict: bool = typer.Option(False, help="Verify claimed files inside the project"),
    tokens: int | None = typer.Option(None),
) -> None:
    settings = Settings()
    with _db(settings) as session:
        result = collect_result(
            session,
            task_id=task_id,
            settings=settings,
            result_path=result_file,
            runtime=_runtime(settings),
            strict=strict,
            tokens=tokens,
        )
    typer.echo(f"Validated result for {result.task_id}; task is awaiting review")


@task_app.command("resume")
def task_resume(task_id: str) -> None:
    """Resume an in-app tool run after its human approval decision."""
    settings = Settings()
    if tool_state_for_task(settings, task_id) is None:
        raise typer.BadParameter(f"task {task_id} has no paused tool run")
    runtime = _runtime(settings)
    if runtime is None or not hasattr(runtime, "resume_agent"):
        raise typer.BadParameter("task resume requires COS_RUNTIME=model")
    try:
        with _db(settings) as session:
            task = session.get(Task, task_id)
            if task is None:
                raise typer.BadParameter(f"task not found: {task_id}")
            run = resume_task(
                session,
                task_id=task_id,
                runtime=runtime,
                settings=settings,
            )
    finally:
        _close_runtime(runtime)
    typer.echo(f"Resumed {task_id}; {run.id} is {run.status}")


@task_app.command("review")
def task_review(
    task_id: str,
    approve: bool = typer.Option(True, "--approve/--reject"),
    reviewer: str = typer.Option("you"),
    note: str | None = typer.Option(None),
) -> None:
    settings = Settings()
    with _db(settings) as session:
        task = review_task(
            session,
            task_id=task_id,
            approve=approve,
            reviewer=reviewer,
            note=note,
            settings=settings,
        )
    evaluation = (task.validation or {}).get("evaluation") or {}
    score = evaluation.get("score")
    suffix = f" (score {score}/100)" if score is not None else ""
    typer.echo(f"{task.id} is {task.status}{suffix}")


@task_app.command("block")
def task_block(task_id: str, reason: str) -> None:
    settings = Settings()
    with _db(settings) as session:
        block_task(session, task_id=task_id, reason=reason)
    typer.echo(f"{task_id} blocked: {reason}")


@task_app.command("fail")
def task_fail(task_id: str, reason: str) -> None:
    settings = Settings()
    with _db(settings) as session:
        fail_task(session, task_id=task_id, reason=reason)
    typer.echo(f"{task_id} failed: {reason}")


@task_app.command("cancel")
def task_cancel(task_id: str) -> None:
    settings = Settings()
    with _db(settings) as session:
        cancel_task(session, task_id=task_id)
    typer.echo(f"{task_id} cancelled")


@pm_app.command("cycle")
def pm_cycle(
    project: str | None = typer.Option(None),
    use_agent: bool = typer.Option(False, help="Ask the PM agent for a structured plan"),
    schedule: bool = typer.Option(True, "--schedule/--no-schedule"),
    max_tasks: int = typer.Option(8, min=1),
) -> None:
    settings = Settings()
    runtime = _runtime(settings)
    with _db(settings) as session:
        stats = run_pm_cycle(
            session,
            project_id=project,
            runtime=runtime,
            settings=settings,
            use_agent=use_agent,
            schedule=schedule,
            max_tasks=max_tasks,
        )
    typer.echo(
        f"PM cycle: {stats['planned']} planned, {stats['subtasks']} subtasks, "
        f"{stats['scheduled']} scheduled"
    )


@memory_app.command("write")
def memory_write(
    scope: str,
    scope_id: str,
    key: str,
    text: str,
    tags: list[str] = typer.Option([], "--tag"),
) -> None:
    settings = Settings()
    with _db(settings) as session:
        entry = write_memory(
            session,
            settings,
            scope=scope,
            scope_id=scope_id,
            key=key,
            text=text,
            tags=tags,
        )
    typer.echo(f"Wrote {entry.id} {scope}/{scope_id}/{key}")


@memory_app.command("get")
def memory_get(scope: str, scope_id: str, key: str | None = typer.Option(None)) -> None:
    settings = Settings()
    with _db(settings) as session:
        for entry in get_memory(session, scope=scope, scope_id=scope_id, key=key):
            typer.echo(f"{entry.key}\t{entry.content_text or entry.content_ref or ''}")


@memory_app.command("render")
def memory_render(scope: str, scope_id: str) -> None:
    settings = Settings()
    with _db(settings) as session:
        path = render_scope(session, settings, scope=scope, scope_id=scope_id)
    typer.echo(f"Rendered {path}")


@budget_app.command("set")
def budget_set(
    scope_type: str,
    scope_id: str,
    max_runs: int | None = typer.Option(None),
    max_minutes: int | None = typer.Option(None),
    max_tokens: int | None = typer.Option(None),
    period: str = typer.Option("project"),
) -> None:
    settings = Settings()
    with _db(settings) as session:
        budget = ensure_budget(
            session,
            scope_type=scope_type,
            scope_id=scope_id,
            max_runs=max_runs,
            max_minutes=max_minutes,
            max_tokens=max_tokens,
            period=period,
        )
        if scope_type == "project":
            attach_budget_to_project(session, scope_id, budget.id)
    typer.echo(f"{budget.id} {scope_type}/{scope_id}")


@budget_app.command("list")
def budget_list() -> None:
    settings = Settings()
    with _db(settings) as session:
        budgets = session.scalars(select(ExecutionBudget)).all()
        for budget in budgets:
            typer.echo(
                f"{budget.id}\t{budget.scope_type}/{budget.scope_id}\t"
                f"{budget.spent_runs}/{budget.max_runs or '-'}\t"
                f"{budget.spent_minutes}/{budget.max_minutes or '-'}"
            )


@approval_app.command("list")
def approval_list() -> None:
    settings = Settings()
    with _db(settings) as session:
        expire_approvals(session)
        for approval in list_pending_approvals(session):
            typer.echo(
                f"{approval.id}\t{approval.action}\t{approval.risk}\t{approval.requested_by}"
            )


@approval_app.command("request")
def approval_request(
    action: str,
    rationale: str,
    actor: str = typer.Option("cos"),
    risk: RiskLevel = typer.Option(RiskLevel.HIGH),
    project: str | None = typer.Option(None),
    subject_type: str = typer.Option("action"),
    subject_id: str = typer.Option("-"),
    expires_in_minutes: int | None = typer.Option(None),
) -> None:
    settings = Settings()
    with _db(settings) as session:
        approval = request_approval(
            session,
            action=action,
            rationale=rationale,
            actor=actor,
            project_id=project,
            subject_type=subject_type,
            subject_id=subject_id,
            risk=risk,
            expires_at=(
                utcnow() + timedelta(minutes=expires_in_minutes)
                if expires_in_minutes is not None
                else None
            ),
        )
    typer.echo(f"Requested {approval.id} ({approval.risk})")


@approval_app.command("decide")
def approval_decide(
    approval_id: str,
    decision: str = typer.Option(..., "--decision"),
    by: str = typer.Option(..., "--by"),
) -> None:
    settings = Settings()
    with _db(settings) as session:
        approval = decide_approval(session, approval_id, decision=decision, decided_by=by)
        approval_task_id = approval.subject_id if approval.subject_type == "task" else None
        approval_status = approval.status
    typer.echo(f"{approval.id} {approval_status}")
    if approval_task_id and tool_state_for_task(settings, approval_task_id):
        runtime = _runtime(settings)
        if runtime is not None and hasattr(runtime, "resume_agent"):
            try:
                with _db(settings) as session:
                    try:
                        run = resume_task(
                            session,
                            task_id=approval_task_id,
                            approval_id=approval_id,
                            runtime=runtime,
                            settings=settings,
                            actor=by,
                        )
                    except OrchestrationError as exc:
                        typer.echo(f"Resume skipped: {exc}")
                    else:
                        typer.echo(f"Resumed {approval_task_id}; {run.id} is {run.status}")
            finally:
                _close_runtime(runtime)


@event_app.command("list")
def event_list(limit: int = typer.Option(20, min=1)) -> None:
    settings = Settings()
    with _db(settings) as session:
        events = session.scalars(select(Event).order_by(Event.sequence.desc()).limit(limit)).all()
        for event in events:
            typer.echo(f"{event.sequence}\t{event.event_type}\t{event.aggregate_id}\t{event.actor}")


@app.command("selfcheck")
def selfcheck_command(
    as_json: bool = typer.Option(False, "--json", help="Print the full JSON report"),
) -> None:
    """Run local integrity checks and persist a JSON report."""
    settings = Settings()
    with _db(settings) as session:
        report = run_selfcheck(settings, session)
        path = write_selfcheck_report(settings, report)
    if as_json:
        typer.echo(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        typer.echo(f"Self-check {status}: {report['summary']}")
    typer.echo(f"Report: {path}")
    if not report["ok"]:
        raise typer.Exit(code=1)


@eval_app.command("report")
def eval_report(
    project: str | None = typer.Option(None, help="Project ID; omit for all projects"),
    as_json: bool = typer.Option(False, "--json", help="Print full JSON summaries"),
) -> None:
    """Show stored evaluation scores and recurring lessons."""
    settings = Settings()
    with _db(settings) as session:
        if project:
            summaries = [project_learning_summary(session, project)]
        else:
            summaries = [
                project_learning_summary(session, row.id)
                for row in session.scalars(select(Project).order_by(Project.name)).all()
            ]
    if as_json:
        typer.echo(json.dumps(summaries, indent=2, ensure_ascii=False))
        return
    if not summaries:
        typer.echo("No projects registered.")
        return
    for summary in summaries:
        average = summary["average_score"]
        average_text = f"{average}/100" if average is not None else "-"
        typer.echo(
            f"{summary['project_id']}: {summary['evaluations']} evaluation(s), "
            f"average {average_text}"
        )
        for lesson in summary["common_lessons"][:2]:
            typer.echo(f"  - {lesson}")


@eval_app.command("task")
def eval_task(
    task_id: str,
    as_json: bool = typer.Option(False, "--json", help="Print the full evaluation"),
) -> None:
    """Show one task's evaluation record."""
    settings = Settings()
    with _db(settings) as session:
        evaluation = evaluation_for_task(session, task_id)
    if evaluation is None:
        typer.echo(f"No evaluation recorded for {task_id}")
        return
    if as_json:
        typer.echo(json.dumps(evaluation, indent=2, ensure_ascii=False))
        return
    typer.echo(
        f"{task_id}: {evaluation['score']}/100 ({evaluation['grade']}), "
        f"{'accepted' if evaluation['approved'] else 'rejected'}"
    )


def _profile_status(profile: ProviderProfile) -> str:
    return "enabled" if profile.enabled else "disabled"


def _default_model_label(profile: ProviderProfile) -> str:
    if profile.default_model:
        return profile.default_model
    if profile.transport == ProviderTransport.OPENCODE_CLI:
        return "requires --model"
    return "uses COS_MODEL_NAME"


def _probe_profile(
    settings: Settings, profile: ProviderProfile, model: str, *, force: bool
) -> tuple[float, int]:
    effective = settings.model_copy(
        update={"model_profile": profile.id, "model_name": model}
    )
    if profile.transport == ProviderTransport.CHAT:
        if profile.id == settings.model_profile and settings.model_base_url.strip():
            effective.model_base_url = settings.model_base_url
        else:
            effective.model_base_url = (
                profile.default_base_url or settings.model_base_url
            )
        env_key = os.environ.get(profile.key_env) if profile.key_env else None
        effective.model_api_key = settings.model_api_key or env_key

    client = build_completion_client(effective, allow_disabled=force)
    started = time.monotonic()
    try:
        completion = client.complete(
            [
                {
                    "role": "system",
                    "content": "Reply with exactly one JSON object and nothing else.",
                },
                {"role": "user", "content": 'Return {"ok": true} as JSON.'},
            ],
            tools=None,
            timeout_ms=settings.agent_timeout_ms,
        )
    finally:
        client.close()
    elapsed_ms = (time.monotonic() - started) * 1000
    content = completion.message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ProviderError("probe returned no text content")
    if extract_json_object(content) is None:
        raise ProviderError("probe did not return a JSON object")
    return elapsed_ms, completion.usage


@provider_app.command("list")
def provider_list() -> None:
    """Show built-in model provider profiles."""
    for profile in PROFILES:
        available = ""
        if profile.transport == ProviderTransport.OPENCODE_CLI:
            available = (
                " (available)" if shutil.which("opencode") else " (opencode CLI missing)"
            )
        typer.echo(
            f"{profile.id}\t{_profile_status(profile)}\t{profile.transport.value}\t"
            f"{_default_model_label(profile)}\t{profile.key_env or '-'}\t"
            f"{profile.label}{available}"
        )
        if profile.note:
            typer.echo(f"  {profile.note}")


@provider_app.command("models")
def provider_models(
    profile_id: str = typer.Argument("opencode"),
    as_json: bool = typer.Option(False, "--json", help="Print a JSON array"),
    all_models: bool = typer.Option(
        False, "--all", help="Show the full OpenCode catalog without profile filtering"
    ),
) -> None:
    """List discovered models for a provider profile."""
    settings = Settings()
    try:
        profile = get_profile(profile_id)
    except ProviderError as exc:
        raise typer.BadParameter(str(exc)) from exc
    catalog = get_model_catalog(
        profile=profile,
        opencode_bin=settings.opencode_bin,
        timeout_ms=settings.agent_timeout_ms,
        all_models=all_models,
    )
    if catalog.error:
        raise typer.BadParameter(catalog.error)
    models = list(catalog.models)
    if as_json:
        typer.echo(json.dumps(models, indent=2, ensure_ascii=False))
        return
    if catalog.source == "none":
        typer.echo(
            "This profile uses direct chat completions; set COS_MODEL_NAME explicitly."
        )
        return
    if not models:
        prefixes = ", ".join(profile.model_prefixes) or "none"
        typer.echo(
            f"No models matched profile {profile.id!r} (prefix: {prefixes}). "
            f"Run `cos provider models {profile.id} --all` to inspect the full catalog."
        )
        return
    has_free = False
    for model in models:
        is_free = is_free_opencode_model(model)
        has_free = has_free or is_free
        typer.echo(f"{'*' if is_free else ' '} {model}")
    if has_free:
        typer.echo("* free OpenCode model")


@provider_app.command("use")
def provider_use(
    profile_id: str,
    model: str | None = typer.Option(None, "--model", help="Provider/model selector"),
    base_url: str | None = typer.Option(None, "--base-url", help="Override chat base URL"),
) -> None:
    """Select a provider and write non-secret settings to .env.local."""
    settings = Settings()
    try:
        profile = get_profile(profile_id)
    except ProviderError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if not profile.enabled:
        raise typer.BadParameter(
            f"profile {profile.id} is disabled; enable it in cos.runtime.providers first"
        )
    selected_model = model or profile.default_model
    if not selected_model:
        raise typer.BadParameter(
            f"profile {profile.id} requires --model; run `cos provider models {profile.id}`"
        )
    if profile.transport == ProviderTransport.OPENCODE_CLI:
        if "/" not in selected_model and profile.model_prefixes:
            selected_model = f"{profile.model_prefixes[0]}{selected_model}"
        catalog = get_model_catalog(
            profile=profile,
            opencode_bin=settings.opencode_bin,
            timeout_ms=settings.agent_timeout_ms,
        )
        if catalog.error:
            typer.echo(f"Warning: could not verify models: {catalog.error}")
        elif catalog.models and selected_model not in catalog.models:
            typer.echo(
                f"Warning: {selected_model} is not in the discovered catalog. "
                f"Run `cos provider models {profile.id} --all` to inspect available IDs."
            )
    values = {
        "COS_RUNTIME": "model",
        "COS_MODEL_PROFILE": profile.id,
        "COS_MODEL_NAME": selected_model,
    }
    remove: tuple[str, ...] = ()
    if profile.transport == ProviderTransport.CHAT:
        values["COS_MODEL_BASE_URL"] = (
            base_url or profile.default_base_url or settings.model_base_url
        )
    else:
        remove = ("COS_MODEL_BASE_URL",)
        try:
            ensure_opencode_config(settings)
        except OSError as exc:
            raise typer.BadParameter(f"could not write OpenCode config: {exc}") from exc
        if shutil.which(settings.opencode_bin) is None:
            typer.echo(
                "Warning: OpenCode CLI not found on PATH. Install it with "
                "`npm install -g @opencode/cli` or use a chat profile."
            )
    env_path = settings.root / ".env.local"
    _upsert_env_file(env_path, values, remove)
    typer.echo(f"Configured {profile.id} with {selected_model} in {env_path}")
    if profile.key_env:
        typer.echo(
            f"Set {profile.key_env} in your shell or .env if it is not already configured."
        )
    if profile.transport == ProviderTransport.OPENCODE_CLI:
        typer.echo(
            "OpenCode tools are denied; this app keeps approval authority. "
            "Use `./app local` for provider-backed runs (the container has no OpenCode CLI)."
        )


@provider_app.command("check")
def provider_check(
    profile_id: str | None = typer.Argument(None),
    probe: bool = typer.Option(
        False, "--probe", help="Send one small live completion request"
    ),
    force: bool = typer.Option(
        False, "--force", help="Allow probing a profile that is disabled"
    ),
) -> None:
    """Check local configuration for a provider profile."""
    settings = Settings()
    try:
        profile = get_profile(profile_id or settings.model_profile)
    except ProviderError as exc:
        raise typer.BadParameter(str(exc)) from exc
    disabled = not profile.enabled
    if disabled and probe and not force:
        typer.echo(
            f"FAIL: profile {profile.id} is disabled; pass --force to probe it anyway"
        )
        raise typer.Exit(code=1)
    failure_label = "DISABLED" if disabled else "FAIL"
    success_label = "DISABLED" if disabled else "PASS"

    if profile.transport == ProviderTransport.OPENCODE_CLI:
        path = ensure_opencode_config(settings)
        if shutil.which(settings.opencode_bin) is None:
            typer.echo("FAIL: OpenCode CLI is not installed or not on PATH")
            raise typer.Exit(code=1)
        catalog = get_model_catalog(
            profile=profile,
            opencode_bin=settings.opencode_bin,
            timeout_ms=settings.agent_timeout_ms,
        )
        if catalog.error:
            typer.echo(f"{failure_label}: {catalog.error}")
            raise typer.Exit(code=1)
        models = list(catalog.models)
        if not models:
            prefixes = ", ".join(profile.model_prefixes) or "none"
            typer.echo(
                f"{failure_label}: no models matched profile {profile.id!r} "
                f"(prefix: {prefixes}); run `cos provider models {profile.id} --all`"
            )
            raise typer.Exit(code=1)
        if settings.model_profile == profile.id and settings.model_name.strip():
            if settings.model_name not in models:
                typer.echo(
                    f"{failure_label}: configured model {settings.model_name} is not "
                    f"in the discovered catalog; run `cos provider models {profile.id}`"
                )
                raise typer.Exit(code=1)
        model = (
            settings.model_name
            if settings.model_profile == profile.id and settings.model_name.strip()
            else (profile.default_model or models[0])
        )
        if probe:
            try:
                elapsed_ms, usage = _probe_profile(
                    settings, profile, model, force=force
                )
            except ProviderError as exc:
                typer.echo(f"FAIL: {exc}")
                raise typer.Exit(code=1) from exc
            typer.echo(
                f"PASS: {profile.id} probe via {model} "
                f"({elapsed_ms:.0f} ms, {usage} tokens)"
            )
            return
        typer.echo(
            f"{success_label}: {profile.id} via {settings.opencode_bin}, "
            f"{len(models)} model(s), config {path}"
        )
        if disabled:
            raise typer.Exit(code=1)
        return

    if profile.id == settings.model_profile and settings.model_base_url.strip():
        base_url = settings.model_base_url
    else:
        base_url = profile.default_base_url or settings.model_base_url
    model = (
        settings.model_name
        if settings.model_profile == profile.id
        else (profile.default_model or settings.model_name)
    )
    missing = []
    if profile.key_env and not (
        settings.model_api_key or os.environ.get(profile.key_env)
    ):
        missing.append(profile.key_env)
    if not base_url.strip():
        missing.append("COS_MODEL_BASE_URL")
    if missing:
        typer.echo(f"{failure_label}: missing {' and '.join(missing)}")
        raise typer.Exit(code=1)
    if probe:
        try:
            elapsed_ms, usage = _probe_profile(settings, profile, model, force=force)
        except ProviderError as exc:
            typer.echo(f"FAIL: {exc}")
            raise typer.Exit(code=1) from exc
        typer.echo(
            f"PASS: {profile.id} probe via {model} "
            f"({elapsed_ms:.0f} ms, {usage} tokens)"
        )
        return
    typer.echo(
        f"{success_label}: {profile.id} via {base_url} with {model}"
    )
    if disabled:
        raise typer.Exit(code=1)


@app.command("monitor")
def monitor(
    once: bool = typer.Option(False, help="Drain available events once, then exit"),
    timeout: float = typer.Option(2.0, min=0.0),
    max_events: int | None = typer.Option(None),
    cycles: int = typer.Option(1, min=1),
) -> None:
    """Watch Herdr events and auto-collect structured result files."""
    settings = Settings()
    runtime = _runtime(settings)
    with _db(settings) as session:
        if isinstance(runtime, HerdrAdapter):
            if not os.environ.get("HERDR_SOCKET_PATH"):
                raise typer.BadParameter(
                    "HERDR_SOCKET_PATH is required for live event monitoring"
                )
            pane_ids = [
                agent.herdr_pane_id
                for agent in session.scalars(select(Agent)).all()
                if agent.herdr_pane_id
            ]
            source: FakeEventSource | HerdrEventSource = HerdrEventSource(
                HerdrSocketClient(), pane_ids=pane_ids, timeout=timeout
            )
        else:
            # Model and fake runtimes collect results inline; no socket needed.
            source = FakeEventSource()
        service = MonitorService(session, settings, runtime or FakeRuntime(), source)
        stats = service.run(
            timeout=None if once else timeout,
            max_events=max_events,
            cycles=1 if once else cycles,
        )
    typer.echo(f"Monitor stats: {stats}")


@app.command("ui")
def ui(
    host: str = typer.Option("127.0.0.1"),
    port: int = typer.Option(8765),
) -> None:
    """Serve the local dashboard and API."""
    import uvicorn

    typer.echo(f"Starting local dashboard at http://{host}:{port}/ui")
    uvicorn.run("cos.main:app", host=host, port=port, log_level="info")


@brief_app.command("daily")
def brief_daily() -> None:
    settings = Settings()
    with _db(settings) as session:
        path, _text = daily_brief(session, settings=settings)
    typer.echo(f"Daily briefing written to {path}")


if __name__ == "__main__":
    app()
