from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from cos.agents.result_parser import ResultError
from cos.db.models import Agent, Event, MemoryEntry
from cos.domain.enums import AgentRole, TaskStatus
from cos.services.governance import GovernanceError, authorize, decide_approval
from cos.services.ids import next_id
from cos.services.orchestrator import (
    ApprovalRequiredError,
    OrchestrationError,
    assign_task,
    attach_project_workspace,
    block_task,
    collect_result,
    create_task,
    prepare_task,
    register_project,
    review_task,
    transition_task,
)


def _developer(session, project_id: str) -> Agent:
    return session.scalar(
        select(Agent).where(
            Agent.project_id == project_id, Agent.role == AgentRole.DEVELOPER.value
        )
    )


def test_full_task_lifecycle(session, settings, runtime, project):
    task = create_task(
        session,
        project_id=project.id,
        title="Implement authentication",
        expected_outcome="Users can register and log in",
        acceptance_criteria=["Registration works", "Login works", "Tests pass"],
    )
    prepare_task(session, task.id)
    run = assign_task(
        session,
        task_id=task.id,
        agent_id=_developer(session, project.id).id,
        runtime=runtime,
        settings=settings,
    )
    assert task.status == "running"
    assert run.status == "running"

    result_path = settings.results_dir / f"{run.id}.json"
    result_path.write_text(
        json.dumps(
            {
                "type": "TASK_COMPLETED",
                "task_id": task.id,
                "what_was_asked": "Implement authentication",
                "what_was_completed": "Registration and login implemented",
                "files_changed": ["src/auth.py"],
                "validation_performed": ["pytest -q"],
                "remaining_issues": [],
                "decision_needed": {"type": "none", "detail": ""},
                "artifact_refs": [],
            }
        ),
        encoding="utf-8",
    )
    result = collect_result(session, task_id=task.id, settings=settings)
    assert result.task_id == task.id
    assert task.status == "review"

    reviewed = review_task(session, task_id=task.id, approve=True)
    assert reviewed.status == "completed"
    assert reviewed.completed_at is not None

    event_types = set(
        session.scalars(
            select(Event.event_type).where(Event.task_id == task.id)
        ).all()
    )
    assert {
        "TASK_CREATED",
        "TASK_ASSIGNED",
        "TASK_STARTED",
        "REVIEW_REQUESTED",
        "TASK_COMPLETED",
    }.issubset(event_types)


def test_high_risk_action_requires_separate_human_decision(session, project):
    auth = authorize(
        session,
        "deploy.production",
        actor="cos",
        subject_type="task",
        subject_id=project.id,
    )
    assert auth.allowed is False
    assert auth.approval_id

    with pytest.raises(GovernanceError):
        decide_approval(
            session, auth.approval_id, decision="granted", decided_by="cos"
        )

    approval = decide_approval(
        session, auth.approval_id, decision="granted", decided_by="you"
    )
    assert approval.status == "granted"
    with pytest.raises(GovernanceError):
        decide_approval(
            session, auth.approval_id, decision="granted", decided_by="you"
        )


def test_agent_from_another_project_is_rejected(
    session, settings, runtime, project, tmp_path: Path
):
    other_dir = tmp_path / "second-project"
    other_dir.mkdir()
    other = register_project(
        session, name="Stock Trader", cwd=other_dir, settings=settings, runtime=runtime
    )
    task = create_task(session, project_id=project.id, title="Task in project one")
    prepare_task(session, task.id)

    with pytest.raises(OrchestrationError, match="different project"):
        assign_task(
            session,
            task_id=task.id,
            agent_id=_developer(session, other.id).id,
            runtime=runtime,
            settings=settings,
        )


def test_invalid_result_is_rejected(session, settings, runtime, project):
    task = create_task(session, project_id=project.id, title="Bad result task")
    prepare_task(session, task.id)
    run = assign_task(
        session,
        task_id=task.id,
        agent_id=_developer(session, project.id).id,
        runtime=runtime,
        settings=settings,
    )
    path = settings.results_dir / f"{run.id}.json"
    path.write_text(json.dumps({"task_id": task.id, "type": "TASK_COMPLETED"}), encoding="utf-8")

    with pytest.raises(ResultError):
        collect_result(session, task_id=task.id, settings=settings, result_path=path)
    assert task.status == "running"


def test_context_packet_never_includes_another_project_memory(
    session, settings, runtime, project, tmp_path: Path
):
    other_dir = tmp_path / "other-project"
    other_dir.mkdir()
    other = register_project(
        session, name="Other", cwd=other_dir, settings=settings, runtime=runtime
    )
    session.add(
        MemoryEntry(
            id=next_id(session, "MEM"),
            scope="project",
            scope_id=project.id,
            key="note",
            content_text="P1_ONLY_CONTEXT",
        )
    )
    session.add(
        MemoryEntry(
            id=next_id(session, "MEM"),
            scope="project",
            scope_id=other.id,
            key="note",
            content_text="P2_SECRET_CONTEXT",
        )
    )
    session.flush()

    task = create_task(session, project_id=project.id, title="Isolated task")
    prepare_task(session, task.id)
    run = assign_task(
        session,
        task_id=task.id,
        agent_id=_developer(session, project.id).id,
        runtime=runtime,
        settings=settings,
    )
    packet = Path(run.prompt_ref)
    text = packet.read_text(encoding="utf-8")
    assert "P1_ONLY_CONTEXT" in text
    assert "P2_SECRET_CONTEXT" not in text


def test_prepare_task_accepts_planned(session, project):
    task = create_task(session, project_id=project.id, title="Planned task")
    transition_task(session, task.id, TaskStatus.PLANNED, actor="tester")
    prepared = prepare_task(session, task.id)
    assert prepared.status == TaskStatus.READY.value


def test_attach_workspace_to_existing_project(session, runtime, project):
    project.workspace_id = None
    project.notes = {}
    session.flush()
    attached = attach_project_workspace(session, project=project, runtime=runtime)
    assert attached.workspace_id == "w-test"
    assert project.notes["root_pane_id"] == "w-test:p1"
    assert project.notes["tab_id"] == "w-test:t1"
    event = session.scalar(
        select(Event).where(Event.event_type == "PROJECT_WORKSPACE_ATTACHED")
    )
    assert event is not None


def test_fake_runtime_refs_are_not_persisted(session, settings, runtime, project):
    task = create_task(session, project_id=project.id, title="Dry run task")
    prepare_task(session, task.id)
    agent = _developer(session, project.id)
    run = assign_task(
        session,
        task_id=task.id,
        agent_id=agent.id,
        runtime=runtime,
        settings=settings,
    )
    assert agent.herdr_pane_id is None
    assert agent.herdr_agent_name is None
    assert run.herdr_pane_id is None
    assert any(call[0] == "pane_split" for call in runtime.calls)
    assert any(call[0] == "agent_start" for call in runtime.calls)


def test_blocked_task_rejects_direct_assignment(session, settings, runtime, project):
    task = create_task(session, project_id=project.id, title="Blocked task")
    prepare_task(session, task.id)
    block_task(session, task_id=task.id, reason="waiting on API keys")
    with pytest.raises(Exception):
        assign_task(
            session,
            task_id=task.id,
            agent_id=_developer(session, project.id).id,
            runtime=runtime,
            settings=settings,
        )
