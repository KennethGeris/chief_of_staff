from __future__ import annotations

import json

from sqlalchemy import select

from cos.db.models import Agent, Event, MemoryEntry
from cos.domain.enums import AgentRole, TaskStatus
from cos.runtime.fake import FakeRuntime
from cos.services.evaluation import (
    project_learning_summary,
    redact,
    score_task,
)
from cos.services.orchestrator import (
    assign_task,
    collect_result,
    create_task,
    prepare_task,
    review_task,
)
from cos.services.selfcheck import run_selfcheck, write_selfcheck_report


def _developer(session, project_id: str) -> Agent:
    return session.scalar(
        select(Agent).where(
            Agent.project_id == project_id, Agent.role == AgentRole.DEVELOPER.value
        )
    )


def _review_ready_task(session, settings, project, runtime, *, note=None, approve=True):
    task = create_task(
        session,
        project_id=project.id,
        title="Evaluate this result",
        description="Produce a report",
        acceptance_criteria=["Evidence is explicit", "No open issues"],
    )
    prepare_task(session, task.id)
    run = assign_task(
        session,
        task_id=task.id,
        agent_id=_developer(session, project.id).id,
        runtime=runtime,
        settings=settings,
    )
    result_path = settings.results_dir / f"{run.id}.json"
    result_path.write_text(
        json.dumps(
            {
                "type": "TASK_COMPLETED",
                "task_id": task.id,
                "what_was_asked": "Produce a report",
                "what_was_completed": "Evidence is explicit",
                "files_changed": [],
                "validation_performed": ["checked acceptance criteria"],
                "remaining_issues": ["No open issues still needs verification"],
                "decision_needed": {"type": "none", "detail": ""},
                "artifact_refs": [],
            }
        ),
        encoding="utf-8",
    )
    collect_result(session, task_id=task.id, settings=settings)
    return review_task(
        session,
        task_id=task.id,
        approve=approve,
        note=note,
        settings=settings,
    )


def test_review_records_evaluation_and_sanitized_learning(
    session, settings, project, runtime
):
    task = _review_ready_task(
        session,
        settings,
        project,
        runtime,
        note="jane@example.com call 555-123-4567",
    )
    assert task.status == TaskStatus.COMPLETED.value
    evaluation = task.validation["evaluation"]
    assert evaluation["schema"] == "task_evaluation.v1"
    assert 0 <= evaluation["score"] < 100
    assert evaluation["signals"]["review_feedback_present"] is True

    memory = session.scalar(
        select(MemoryEntry).where(MemoryEntry.key == f"eval-{task.id}")
    )
    assert memory is not None
    assert "Score:" in memory.content_text
    assert "jane@example.com" not in memory.content_text
    assert "555-123-4567" not in memory.content_text

    events = list(
        session.scalars(
            select(Event).where(Event.event_type == "TASK_EVALUATED")
        ).all()
    )
    assert len(events) == 1
    assert "jane@example.com" not in json.dumps(events[0].payload)
    assert events[0].payload["score"] == evaluation["score"]


def test_learning_summary_and_redaction(session, settings, project, runtime):
    task = _review_ready_task(session, settings, project, runtime, approve=False)
    summary = project_learning_summary(session, project.id)
    assert summary["evaluations"] == 1
    assert summary["average_score"] == task.validation["evaluation"]["score"]
    assert summary["latest"][0]["task_id"] == task.id
    assert summary["common_lessons"]
    assert "555-123-4567" not in redact("call 555-123-4567 about 4111-1111-1111-1111")


def test_score_rewards_strong_evidence(session, settings, project, runtime):
    task = _review_ready_task(session, settings, project, runtime)
    strong = score_task(task=task, approve=True)
    weak = score_task(task=task, approve=False, feedback_present=True)
    assert strong["score"] > weak["score"]
    assert strong["grade"] in {"A", "B", "C", "D", "F"}


def test_selfcheck_passes_and_persists_report(session, settings):
    report = run_selfcheck(settings, session)
    assert report["ok"], report["checks"]
    assert report["summary"].endswith("checks passed")
    path = write_selfcheck_report(settings, report)
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["schema"] == "selfcheck.v1"
    assert stored["ok"] is True


def test_selfcheck_flags_incomplete_model_config(session, settings):
    settings.runtime = "model"
    settings.model_base_url = ""
    report = run_selfcheck(settings, session)
    model_check = next(c for c in report["checks"] if c["name"] == "model config")
    assert model_check["ok"] is False
    assert report["ok"] is False
