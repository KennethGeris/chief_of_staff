from __future__ import annotations

from sqlalchemy.orm import Session

from cos.db.models import IdCounter


def _bump(session: Session, prefix: str) -> int:
    row = session.get(IdCounter, prefix)
    if row is None:
        row = IdCounter(id=prefix, value=1)
        session.add(row)
    else:
        row.value += 1
    session.flush()
    return row.value


def next_id(session: Session, prefix: str) -> str:
    """Issue a friendly sequential id such as TASK-0007."""
    return f"{prefix}-{_bump(session, prefix):04d}"


def next_sequence(session: Session) -> int:
    """Issue a monotonically increasing event sequence number."""
    return _bump(session, "EVT")
