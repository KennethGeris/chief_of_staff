from __future__ import annotations

from sqlalchemy.orm import Session

from cos.db.models import Event
from cos.services.ids import next_sequence


def emit(
    session: Session,
    event_type: str,
    *,
    aggregate_type: str,
    aggregate_id: str,
    project_id: str | None = None,
    task_id: str | None = None,
    actor: str = "system",
    source: str = "core",
    payload: dict | None = None,
) -> Event:
    """Append an audit/event record in the caller's transaction."""
    sequence = next_sequence(session)
    event = Event(
        id=f"EVT-{sequence:06d}",
        sequence=sequence,
        event_type=event_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        project_id=project_id,
        task_id=task_id,
        actor=actor,
        source=source,
        payload=payload or {},
    )
    session.add(event)
    session.flush()
    return event
