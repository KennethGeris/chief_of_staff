from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from cos.config import Settings
from cos.db.base import utcnow
from cos.db.models import Agent, MemoryEntry, Project
from cos.domain.enums import MemoryScope
from cos.services.event_bus import emit
from cos.services.ids import next_id

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def _sanitize(value: str) -> str:
    return _SAFE.sub("-", value).strip("-") or "unnamed"


def memory_path(settings: Settings, scope: str, scope_id: str, key: str) -> Path:
    base = settings.memory_dir.resolve()
    target = (
        base
        / _sanitize(scope)
        / _sanitize(scope_id)
        / f"{_sanitize(key)}.md"
    ).resolve()
    if not target.is_relative_to(base):
        raise ValueError("memory path escapes the memory directory")
    return target


def _validate_scope(session: Session, scope: str, scope_id: str) -> None:
    if scope not in {s.value for s in MemoryScope}:
        raise ValueError(f"invalid memory scope: {scope}")
    if scope == MemoryScope.PROJECT.value and session.get(Project, scope_id) is None:
        raise ValueError(f"project not found: {scope_id}")
    if scope == MemoryScope.AGENT.value and session.get(Agent, scope_id) is None:
        raise ValueError(f"agent not found: {scope_id}")


def write_memory(
    session: Session,
    settings: Settings,
    *,
    scope: str,
    scope_id: str,
    key: str,
    text: str,
    tags: list[str] | None = None,
    actor: str = "you",
) -> MemoryEntry:
    settings.ensure_dirs()
    _validate_scope(session, scope, scope_id)
    entry = session.scalar(
        select(MemoryEntry).where(
            (MemoryEntry.scope == scope)
            & (MemoryEntry.scope_id == scope_id)
            & (MemoryEntry.key == key)
        )
    )
    if entry is None:
        entry = MemoryEntry(
            id=next_id(session, "MEM"),
            scope=scope,
            scope_id=scope_id,
            key=key,
        )
        session.add(entry)
    entry.content_text = text
    entry.tags = list(tags or [])
    entry.updated_at = utcnow()
    session.flush()

    path = memory_path(settings, scope, scope_id, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"# {key}\n\nScope: {scope} / {scope_id}\n\n{text}\n", encoding="utf-8"
    )
    emit(
        session,
        "MEMORY_WRITTEN",
        aggregate_type="memory",
        aggregate_id=entry.id,
        project_id=scope_id if scope == MemoryScope.PROJECT.value else None,
        actor=actor,
        payload={"scope": scope, "key": key, "path": str(path)},
    )
    return entry


def get_memory(
    session: Session, *, scope: str, scope_id: str, key: str | None = None
) -> list[MemoryEntry]:
    query = select(MemoryEntry).where(
        (MemoryEntry.scope == scope) & (MemoryEntry.scope_id == scope_id)
    )
    if key:
        query = query.where(MemoryEntry.key == key)
    return list(session.scalars(query.order_by(MemoryEntry.key)).all())


def scoped_memory(session: Session, *, project_id: str, agent) -> list[MemoryEntry]:
    """Global + one project + one agent. Other projects can never match."""
    return list(
        session.scalars(
            select(MemoryEntry).where(
                (MemoryEntry.scope == MemoryScope.GLOBAL.value)
                | (
                    (MemoryEntry.scope == MemoryScope.PROJECT.value)
                    & (MemoryEntry.scope_id == project_id)
                )
                | (
                    (MemoryEntry.scope == MemoryScope.AGENT.value)
                    & (MemoryEntry.scope_id == agent.id)
                )
            )
        ).all()
    )


def render_scope(
    session: Session, settings: Settings, *, scope: str, scope_id: str
) -> Path:
    """Rebuild the human-readable Markdown projection for one scope."""
    settings.ensure_dirs()
    entries = get_memory(session, scope=scope, scope_id=scope_id)
    lines = [f"# Memory: {scope} / {scope_id}", ""]
    for entry in entries:
        lines.extend([f"## {entry.key}", "", entry.content_text or "", ""])
    path = (settings.memory_dir / _sanitize(scope) / _sanitize(scope_id) / "README.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
