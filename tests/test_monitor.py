from __future__ import annotations

import json

from sqlalchemy import select

from cos.db.models import Agent, Event, Task
from cos.domain.enums import AgentRole, TaskStatus
from cos.services.monitor import FakeEventSource, MonitorService
from cos.services.orchestrator import assign_task, create_task, latest_run, prepare_task


def _developer(session, project_id: str) -> Agent:
    return session.scalar(
        select(Agent).where(
            Agent.project_id == project_id,
            Agent.role == AgentRole.DEVELOPER.value,
        )
    )


def _running_task(session, settings, runtime, project):
    task = create_task(session, project_id=project.id, title="Monitor task")
    prepare_task(session, task.id)
    agent = _developer(session, project.id)
    assign_task(
        session, task_id=task.id, agent_id=agent.id, runtime=runtime, settings=settings
    )
    return task, agent


def test_agent_blocked_event_blocks_task(session, settings, runtime, project):
    task, agent = _running_task(session, settings, runtime, project)
    source = FakeEventSource(
        [
            {
                "event": "pane.agent_status_changed",
                "data": {
                    "pane_id": agent.herdr_pane_id,
                    "agent": agent.name,
                    "agent_status": "blocked",
                },
            }
        ]
    )
    service = MonitorService(session, settings, runtime, source)
    stats = service.run(max_events=1)
    assert stats["events"] == 1
    assert task.status == TaskStatus.BLOCKED.value
    assert agent.status == "blocked"


def test_agent_recovered_event_unblocks_task(session, settings, runtime, project):
    task, agent = _running_task(session, settings, runtime, project)
    agent.status = "blocked"
    task.status = TaskStatus.BLOCKED.value
    session.flush()
    source = FakeEventSource(
        [
            {
                "event": "pane.agent_status_changed",
                "data": {
                    "pane_id": agent.herdr_pane_id,
                    "agent": agent.name,
                    "agent_status": "idle",
                },
            }
        ]
    )
    MonitorService(session, settings, runtime, source).run(max_events=1)
    assert task.status == TaskStatus.READY.value


def test_output_match_collects_validated_result(session, settings, runtime, project):
    task, agent = _running_task(session, settings, runtime, project)
    path = settings.results_dir / f"{latest_run(session, task.id).id}.json"
    path.write_text(
        json.dumps(
            {
                "type": "TASK_COMPLETED",
                "task_id": task.id,
                "what_was_asked": task.title,
                "what_was_completed": "Done via monitor",
                "validation_performed": ["pytest"],
            }
        ),
        encoding="utf-8",
    )
    source = FakeEventSource(
        [
            {
                "event": "pane.output_matched",
                "data": {"pane_id": agent.herdr_pane_id, "matched_line": str(path)},
            }
        ]
    )
    stats = MonitorService(session, settings, runtime, source).run(max_events=1)
    assert stats["results"] == 1
    assert task.status == TaskStatus.REVIEW.value


def test_events_lost_triggers_reconciliation(session, settings, runtime, project):
    _running_task(session, settings, runtime, project)
    source = FakeEventSource(raise_events_lost=True)
    service = MonitorService(session, settings, runtime, source)
    stats = service.run(max_events=1)
    assert stats["reconciles"] == 1
    assert source.reconciled is True


def test_unknown_event_is_audited(session, settings, runtime, project):
    source = FakeEventSource([{"event": "layout.updated", "data": {}}])
    MonitorService(session, settings, runtime, source).run(max_events=1)
    types = set(session.scalars(select(Event.event_type)).all())
    assert "RUNTIME_EVENT" in types
