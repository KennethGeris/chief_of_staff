from __future__ import annotations

import json

from sqlalchemy import select

from cos.db.models import Agent, Task
from cos.domain.enums import AgentRole, TaskStatus
from cos.services.orchestrator import (
    assign_task,
    collect_result,
    create_task,
    prepare_task,
    review_task,
)
from cos.services.scheduler import (
    active_run_count,
    add_dependency,
    dependencies_satisfied,
    refresh_dependencies,
    schedule_ready_tasks,
)


def _developer(session, project_id: str) -> Agent:
    return session.scalar(
        select(Agent).where(
            Agent.project_id == project_id,
            Agent.role == AgentRole.DEVELOPER.value,
        )
    )


def _complete_task(session, settings, runtime, task, agent) -> None:
    run = assign_task(
        session,
        task_id=task.id,
        agent_id=agent.id,
        runtime=runtime,
        settings=settings,
    )
    path = settings.results_dir / f"{run.id}.json"
    path.write_text(
        json.dumps(
            {
                "type": "TASK_COMPLETED",
                "task_id": task.id,
                "what_was_asked": task.title,
                "what_was_completed": "Done",
                "validation_performed": ["pytest"],
            }
        ),
        encoding="utf-8",
    )
    collect_result(session, task_id=task.id, settings=settings, result_path=path)
    review_task(session, task_id=task.id, approve=True)


def test_dependencies_block_then_unblock(session, settings, runtime, project):
    first = create_task(session, project_id=project.id, title="First")
    second = create_task(session, project_id=project.id, title="Second")
    add_dependency(session, task_id=second.id, depends_on_task_id=first.id)
    ok, pending = dependencies_satisfied(session, second)
    assert not ok and pending == [first.id]

    prepare_task(session, first.id)
    prepare_task(session, second.id)
    refresh_dependencies(session, project_id=project.id)
    assert second.status == TaskStatus.BLOCKED.value

    _complete_task(session, settings, runtime, first, _developer(session, project.id))
    refresh_dependencies(session, project_id=project.id)
    assert second.status == TaskStatus.READY.value


def test_capacity_limits_concurrent_assignment(session, settings, runtime, project):
    developer = _developer(session, project.id)
    developer.max_concurrent = 1
    for index in range(2):
        task = create_task(
            session,
            project_id=project.id,
            title=f"Capacity {index}",
            required_role=AgentRole.DEVELOPER.value,
        )
        prepare_task(session, task.id)

    runs = schedule_ready_tasks(
        session,
        runtime=runtime,
        settings=settings,
        project_id=project.id,
        max_tasks=4,
    )
    assert len(runs) == 1
    assert active_run_count(session, developer.id) == 1
    remaining = session.scalars(
        select(Task).where(Task.status == TaskStatus.READY.value)
    ).all()
    assert len(remaining) == 1


def test_add_dependency_rejects_self(session, project):
    task = create_task(session, project_id=project.id, title="Self")
    try:
        add_dependency(session, task_id=task.id, depends_on_task_id=task.id)
    except ValueError as exc:
        assert "cannot depend on itself" in str(exc)
    else:
        raise AssertionError("self-dependency was accepted")
