from __future__ import annotations

import json

import pytest

from cos.db.models import Agent
from cos.domain.enums import AgentRole
from cos.services.budgets import (
    attach_budget_to_project,
    ensure_budget,
    project_budget,
)
from cos.services.errors import ApprovalRequiredError
from cos.services.orchestrator import (
    assign_task,
    collect_result,
    create_task,
    prepare_task,
)
from sqlalchemy import select


def _developer(session, project_id):
    return session.scalar(
        select(Agent).where(
            Agent.project_id == project_id,
            Agent.role == AgentRole.DEVELOPER.value,
        )
    )


def test_ensure_budget_is_idempotent_and_updatable(session):
    first = ensure_budget(
        session, scope_type="project", scope_id="PROJECT-9999", max_runs=3
    )
    second = ensure_budget(
        session, scope_type="project", scope_id="PROJECT-9999", max_runs=5
    )
    assert first.id == second.id
    assert second.max_runs == 5


def test_budget_blocks_assignment_when_exhausted(session, settings, runtime, project):
    budget = ensure_budget(session, scope_type="project", scope_id=project.id, max_runs=1)
    attach_budget_to_project(session, project.id, budget.id)
    budget.spent_runs = 1
    session.flush()

    task = create_task(session, project_id=project.id, title="Over budget")
    prepare_task(session, task.id)
    with pytest.raises(ApprovalRequiredError, match="budget.exceed"):
        assign_task(
            session,
            task_id=task.id,
            agent_id=_developer(session, project.id).id,
            runtime=runtime,
            settings=settings,
        )


def test_collect_result_consumes_project_budget(session, settings, runtime, project):
    budget = ensure_budget(session, scope_type="project", scope_id=project.id)
    attach_budget_to_project(session, project.id, budget.id)

    task = create_task(session, project_id=project.id, title="Budgeted task")
    prepare_task(session, task.id)
    run = assign_task(
        session,
        task_id=task.id,
        agent_id=_developer(session, project.id).id,
        runtime=runtime,
        settings=settings,
    )
    path = settings.results_dir / f"{run.id}.json"
    path.write_text(
        json.dumps(
            {
                "type": "TASK_COMPLETED",
                "task_id": task.id,
                "what_was_asked": "Budgeted task",
                "what_was_completed": "Done",
                "validation_performed": ["pytest"],
            }
        ),
        encoding="utf-8",
    )
    collect_result(session, task_id=task.id, settings=settings, tokens=42)
    assert budget.spent_runs == 1
    assert budget.spent_tokens == 42
    assert run.metrics == {"minutes": 0, "tokens": 42}
    assert project_budget(session, project.id).id == budget.id
