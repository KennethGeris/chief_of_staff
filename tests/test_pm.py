from __future__ import annotations

import json

from sqlalchemy import select

from cos.db.models import Agent, Task
from cos.domain.enums import AgentRole, TaskStatus
from cos.services.orchestrator import create_task
from cos.services.pm import (
    deterministic_plan,
    ensure_pm_agent,
    request_agent_plan,
    run_pm_cycle,
)
from cos.services.scheduler import dependencies_satisfied


def _pm(session, project_id: str) -> Agent:
    return session.scalar(
        select(Agent).where(
            Agent.project_id == project_id,
            Agent.role == AgentRole.PM.value,
        )
    )


def test_deterministic_plan_parses_subtasks(session, project):
    task = create_task(
        session,
        project_id=project.id,
        title="Build feature",
        description="Main description\n\nSubtasks:\n- Design schema\n- Implement API\n- Write tests",
        acceptance_criteria=["Tests pass"],
    )
    plan = deterministic_plan(task)
    assert [item.title for item in plan.subtasks] == [
        "Design schema",
        "Implement API",
        "Write tests",
    ]
    assert len(plan.dependencies) == 2


def test_pm_agent_is_persistent(session, settings, runtime, project):
    first = ensure_pm_agent(session, project, runtime=runtime, settings=settings)
    second = ensure_pm_agent(session, project, runtime=runtime, settings=settings)
    assert first.id == second.id
    assert first.herdr_pane_id == second.herdr_pane_id


def test_run_pm_cycle_creates_and_prepares_children(session, settings, project):
    task = create_task(
        session,
        project_id=project.id,
        title="Decompose me",
        description="Subtasks:\n- Plan\n- Build",
        expected_outcome="Feature complete",
    )
    stats = run_pm_cycle(session, project_id=project.id, settings=settings, schedule=False)
    assert stats["planned"] == 1
    assert stats["subtasks"] == 2

    children = session.scalars(select(Task).where(Task.parent_task_id == task.id)).all()
    assert len(children) == 2
    assert all(child.status == TaskStatus.READY.value for child in children)
    ok, pending = dependencies_satisfied(session, task)
    assert not ok
    assert set(pending) == {child.id for child in children}


def test_agent_plan_is_validated_and_applied(session, settings, runtime, project):
    task = create_task(
        session,
        project_id=project.id,
        title="Agent planned",
        description="Use the PM agent",
    )
    plan_path = settings.results_dir / f"plan-{task.id}.json"
    plan_path.write_text(
        json.dumps(
            {
                "type": "PM_PLAN",
                "task_id": task.id,
                "subtasks": [
                    {"title": "Research", "priority": "medium"},
                    {"title": "Implement", "priority": "high"},
                ],
                "dependencies": [
                    {"child_title": "Implement", "depends_on_title": "Research"}
                ],
                "notes": "agent plan",
            }
        ),
        encoding="utf-8",
    )
    pm = _pm(session, project.id)
    plan = request_agent_plan(
        session, task=task, pm=pm, runtime=runtime, settings=settings
    )
    assert len(plan.subtasks) == 2
    stats = run_pm_cycle(
        session,
        project_id=project.id,
        runtime=runtime,
        settings=settings,
        use_agent=True,
        schedule=False,
    )
    assert stats["planned"] == 1
    children = session.scalars(select(Task).where(Task.parent_task_id == task.id)).all()
    assert len(children) == 2
