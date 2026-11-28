from __future__ import annotations

import json

import pytest

from cos.schemas.task import TaskResult
from cos.services.errors import ValidationError
from cos.services.isolation import plan_isolation
from cos.services.orchestrator import assign_task, create_task, prepare_task
from cos.services.validation import validate_result
from sqlalchemy import select
from cos.db.models import Agent
from cos.domain.enums import AgentRole


def _developer(session, project_id: str) -> Agent:
    return session.scalar(
        select(Agent).where(
            Agent.project_id == project_id,
            Agent.role == AgentRole.DEVELOPER.value,
        )
    )


def test_isolation_modes(session, settings, project):
    low = create_task(session, project_id=project.id, title="Low risk")
    assert plan_isolation(session, low, settings).mode == "workspace"

    high = create_task(session, project_id=project.id, title="High risk", priority="high")
    plan = plan_isolation(session, high, settings)
    assert plan.mode == "worktree"
    assert "worktree create" in plan.commands[0]

    container = create_task(
        session,
        project_id=project.id,
        title="Container",
        isolation={"docker_image": "python:3.12"},
    )
    assert plan_isolation(session, container, settings).mode == "container"


def test_strict_validation_rejects_escape_and_missing_file(
    session, settings, runtime, project, tmp_path
):
    task = create_task(
        session,
        project_id=project.id,
        title="Validate files",
        acceptance_criteria=["Tests pass"],
    )
    prepare_task(session, task.id)
    assign_task(
        session,
        task_id=task.id,
        agent_id=_developer(session, project.id).id,
        runtime=runtime,
        settings=settings,
    )
    result = TaskResult(
        task_id=task.id,
        what_was_asked="Validate files",
        what_was_completed="Tests pass implemented",
        files_changed=["../outside.py", "missing.py"],
        validation_performed=["Tests pass"],
    )
    report = validate_result(session, result, task, settings, strict=False)
    assert report["ok"] is False
    assert any("escapes" in warning for warning in report["warnings"])

    with pytest.raises(ValidationError):
        validate_result(session, result, task, settings, strict=True)


def test_non_strict_validation_passes_when_criteria_evidenced(session, settings, project):
    task = create_task(
        session,
        project_id=project.id,
        title="Evidence",
        acceptance_criteria=["Tests pass"],
    )
    result = TaskResult(
        task_id=task.id,
        what_was_asked="Evidence",
        what_was_completed="Tests pass is now true",
        validation_performed=["pytest -q"],
    )
    report = validate_result(session, result, task, settings)
    assert report["ok"] is True
    assert report["checks"][0]["ok"] is True
