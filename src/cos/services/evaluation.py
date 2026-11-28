from __future__ import annotations

import re
from collections import Counter
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cos.config import Settings
from cos.db.base import utcnow
from cos.db.models import MemoryEntry, Task
from cos.domain.enums import MemoryScope
from cos.services.event_bus import emit
from cos.services.memory import write_memory

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE = re.compile(r"(?<!\w)(?:\+?\d[\d\s().-]{7,}\d)(?!\w)")
_LONG_DIGITS = re.compile(r"\b\d{8,}\b")


def redact(text: str | None) -> str:
    """Remove common direct identifiers from optional free-form feedback."""
    if not text:
        return ""
    cleaned = _EMAIL.sub("[email]", text)
    cleaned = _PHONE.sub("[phone]", cleaned)
    cleaned = _LONG_DIGITS.sub("[number]", cleaned)
    return cleaned[:500]


def _clamp(value: int) -> int:
    return max(0, min(100, value))


def _grade(score: int) -> str:
    if score >= 90:
        return "A"
    if score >= 80:
        return "B"
    if score >= 70:
        return "C"
    if score >= 60:
        return "D"
    return "F"


def score_task(*, task: Task, approve: bool, feedback_present: bool = False) -> dict[str, Any]:
    """Score a reviewed result using only structured validation evidence."""
    validation = task.validation or {}
    report = validation.get("report") or {}
    checks = report.get("checks") or []
    warnings = report.get("warnings") or []
    validation_performed = validation.get("validation_performed") or []
    remaining = validation.get("remaining_issues") or []

    criterion_checks = [c for c in checks if c.get("kind") == "acceptance_criterion"]
    criteria_total = len(criterion_checks)
    criteria_ok = sum(1 for c in criterion_checks if c.get("ok"))
    validation_ok = bool(report.get("ok")) if report else False

    score = 100
    if not validation_ok:
        score -= 25
    if criteria_total:
        score -= round((1 - criteria_ok / criteria_total) * 35)
    else:
        score -= 10
    if not validation_performed:
        score -= 15
    if remaining:
        score -= min(20, 8 * len(remaining))
    if warnings:
        score -= min(15, 4 * len(warnings))
    if not approve:
        score -= 30
    score = _clamp(score)

    lessons: list[str] = []
    if not validation_ok:
        lessons.append(
            "Make validation evidence explicit: every acceptance criterion should appear "
            "in what_was_completed or validation_performed."
        )
    if remaining:
        lessons.append("Resolve or clearly classify remaining issues before claiming completion.")
    if not validation_performed:
        lessons.append("Report at least one concrete validation step with every result.")
    if feedback_present and not approve:
        lessons.append(
            "Human review rejected this result; strengthen evidence before requesting approval."
        )
    if approve and score >= 85:
        lessons.append(
            "This packet shape produced an accepted result; keep the same structure and evidence level."
        )
    if not lessons:
        lessons.append("No corrective lesson from this review.")

    return {
        "schema": "task_evaluation.v1",
        "task_id": task.id,
        "project_id": task.project_id,
        "approved": approve,
        "score": score,
        "grade": _grade(score),
        "signals": {
            "validation_ok": validation_ok,
            "acceptance_criteria": f"{criteria_ok}/{criteria_total}",
            "validation_steps": len(validation_performed),
            "remaining_issues": len(remaining),
            "warnings": len(warnings),
            "review_feedback_present": feedback_present,
        },
        "lessons": lessons,
        "reviewed_at": utcnow().isoformat(),
    }


def _markdown(evaluation: dict[str, Any]) -> str:
    signals = evaluation["signals"]
    lines = [
        f"Outcome: {'accepted' if evaluation['approved'] else 'rejected'}",
        f"Score: {evaluation['score']}/100 ({evaluation['grade']})",
        (
            "Evidence: validation_ok={validation_ok}, criteria={acceptance_criteria}, "
            "validation_steps={validation_steps}, remaining_issues={remaining_issues}, "
            "warnings={warnings}"
        ).format(**signals),
        "",
        "Lessons:",
    ]
    lines.extend(f"- {lesson}" for lesson in evaluation["lessons"])
    lines.append("")
    lines.append("Free-form reviewer notes are not retained in memory.")
    return "\n".join(lines)


def record_evaluation(
    session: Session,
    *,
    task: Task,
    approve: bool,
    reviewer: str,
    note: str | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Store an evaluation, emit an audit event, and write a learning memory."""
    evaluation = score_task(task=task, approve=approve, feedback_present=bool(note))
    task.validation = {**(task.validation or {}), "evaluation": evaluation}
    session.flush()

    emit(
        session,
        "TASK_EVALUATED",
        aggregate_type="task",
        aggregate_id=task.id,
        project_id=task.project_id,
        task_id=task.id,
        actor=reviewer,
        payload={
            "approved": approve,
            "score": evaluation["score"],
            "grade": evaluation["grade"],
            "feedback_present": bool(note),
        },
    )

    if settings is not None:
        entry = write_memory(
            session,
            settings,
            scope=MemoryScope.PROJECT.value,
            scope_id=task.project_id,
            key=f"eval-{task.id}",
            text=_markdown(evaluation),
            tags=[
                "evaluation",
                "learning",
                "accepted" if approve else "rejected",
                evaluation["grade"],
            ],
            actor=reviewer,
        )
        evaluation["memory_entry_id"] = entry.id
        task.validation = {**(task.validation or {}), "evaluation": evaluation}
        session.flush()
    return evaluation


def evaluation_for_task(session: Session, task_id: str) -> dict[str, Any] | None:
    task = session.get(Task, task_id)
    if task is None:
        return None
    evaluation = (task.validation or {}).get("evaluation")
    return evaluation if isinstance(evaluation, dict) else None


def project_learning_summary(session: Session, project_id: str) -> dict[str, Any]:
    """Aggregate stored evaluations into a compact, non-sensitive learning report."""
    tasks = list(
        session.scalars(
            select(Task)
            .where(Task.project_id == project_id)
            .order_by(Task.created_at.desc())
        ).all()
    )
    evaluations = [
        (task, (task.validation or {}).get("evaluation"))
        for task in tasks
        if isinstance((task.validation or {}).get("evaluation"), dict)
    ]
    scores = [item["score"] for _, item in evaluations]
    lesson_counts: Counter[str] = Counter()
    for _, item in evaluations:
        lesson_counts.update(item.get("lessons") or [])
    latest = [
        {
            "task_id": task.id,
            "score": item["score"],
            "grade": item["grade"],
            "approved": item["approved"],
            "reviewed_at": item.get("reviewed_at"),
            "lesson": (item.get("lessons") or [""])[0],
        }
        for task, item in evaluations[:8]
    ]
    return {
        "project_id": project_id,
        "evaluations": len(evaluations),
        "average_score": round(sum(scores) / len(scores)) if scores else None,
        "latest": latest,
        "common_lessons": [lesson for lesson, _ in lesson_counts.most_common(5)],
    }


def render_learning_scope(
    session: Session, settings: Settings, *, project_id: str
) -> list[MemoryEntry]:
    """Return evaluation memories used by future task packets for this project."""
    return list(
        session.scalars(
            select(MemoryEntry).where(
                (MemoryEntry.scope == MemoryScope.PROJECT.value)
                & (MemoryEntry.scope_id == project_id)
                & (MemoryEntry.key.like("eval-%"))
            )
        ).all()
    )
