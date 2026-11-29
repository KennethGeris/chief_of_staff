from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from cos.config import Settings
from cos.db.models import Agent, Approval, Task, TaskRun
from cos.domain.enums import ApprovalStatus, TaskStatus
from cos.runtime.base import RuntimePort
from cos.services.event_bus import emit
from cos.services.errors import OrchestrationError
from cos.services.orchestrator import collect_result, fail_task, transition_task


def tool_state_for_task(settings: Settings, task_id: str) -> dict[str, Any] | None:
    """Return the newest paused tool-run state file for a task, if any."""
    settings.ensure_dirs()
    candidates = sorted(
        settings.tool_runs_dir.glob("*.json"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for path in candidates:
        if path.name == "jobs.json":
            continue
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(state, dict) and state.get("task_id") == task_id:
            return state
    return None


def resume_task(
    session: Session,
    *,
    task_id: str,
    runtime: RuntimePort,
    settings: Settings,
    approval_id: str | None = None,
    actor: str = "you",
) -> TaskRun:
    """Continue a paused in-app tool run after a human decision."""
    state = tool_state_for_task(settings, task_id)
    if state is None:
        raise OrchestrationError(f"task {task_id} has no paused tool run")

    # The paused state records which decision unblocked the run. Never allow a
    # manual resume while that decision is still pending.
    paused_approval_id = str(state.get("approval_id") or "") or None
    for candidate_id in {paused_approval_id, approval_id}:
        if not candidate_id:
            continue
        approval = session.get(Approval, candidate_id)
        if approval is not None and approval.status == ApprovalStatus.PENDING.value:
            raise OrchestrationError(f"approval {candidate_id} is still pending")

    task = session.get(Task, task_id)
    if task is None:
        raise OrchestrationError(f"task not found: {task_id}")
    if task.status != TaskStatus.APPROVAL_REQUIRED.value:
        raise OrchestrationError(
            f"task {task_id} is {task.status}, not awaiting approval"
        )

    run_id = str(state.get("run_id") or "")
    run = session.get(TaskRun, run_id)
    if run is None:
        raise OrchestrationError(f"run not found: {run_id}")
    agent = session.get(Agent, run.agent_id)
    if agent is None:
        raise OrchestrationError(f"agent not found: {run.agent_id}")

    packet_path = Path(str(state.get("packet_path") or run.prompt_ref or ""))
    result_path = Path(str(state.get("result_path") or ""))
    if not packet_path.is_file():
        raise OrchestrationError(f"task packet is missing: {packet_path}")

    runtime.bind_context(
        session=session,
        settings=settings,
        task=task,
        run=run,
        agent=agent,
        agent_name=agent.herdr_agent_name or agent.name,
        packet_path=str(packet_path),
        result_path=str(result_path),
        actor=actor,
    )

    transition_task(
        session,
        task.id,
        TaskStatus.RUNNING,
        actor=actor,
        payload={"approval_id": approval_id},
    )
    run.status = "running"
    run.error = None
    session.flush()
    emit(
        session,
        "TOOL_RUN_RESUMED",
        aggregate_type="run",
        aggregate_id=run.id,
        project_id=task.project_id,
        task_id=task.id,
        actor=actor,
        payload={"approval_id": approval_id},
    )

    try:
        response = runtime.resume_agent(
            agent.name,
            run.id,
            approval_id,
            timeout_ms=settings.agent_timeout_ms,
        )
    except Exception as exc:
        fail_task(session, task_id=task.id, reason=str(exc), actor=actor)
        raise

    if response.pending:
        run.status = "awaiting_approval"
        session.flush()
        transition_task(
            session,
            task.id,
            TaskStatus.APPROVAL_REQUIRED,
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
            fail_task(session, task_id=task.id, reason=f"auto-collect failed: {exc}", actor=actor)
            raise
    return run
