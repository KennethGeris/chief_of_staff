from pathlib import Path

import pytest
from sqlalchemy import select

from cos.db.models import Agent
from cos.services.memory import (
    get_memory,
    memory_path,
    render_scope,
    scoped_memory,
    write_memory,
)


def test_write_memory_upserts_and_writes_markdown(session, settings, project):
    first = write_memory(
        session,
        settings,
        scope="project",
        scope_id=project.id,
        key="decisions",
        text="Use SQLite",
        tags=["architecture"],
    )
    second = write_memory(
        session,
        settings,
        scope="project",
        scope_id=project.id,
        key="decisions",
        text="Use SQLite + WAL",
    )
    assert first.id == second.id
    entries = get_memory(session, scope="project", scope_id=project.id, key="decisions")
    assert len(entries) == 1
    assert entries[0].content_text == "Use SQLite + WAL"

    path = memory_path(settings, "project", project.id, "decisions")
    assert path.exists()
    assert "Use SQLite + WAL" in path.read_text(encoding="utf-8")


def test_memory_path_cannot_escape_base(settings):
    path = memory_path(settings, "global", "system", "../../escape")
    assert path.is_relative_to(settings.memory_dir.resolve())


@pytest.mark.parametrize("scope,scope_id", [("project", "MISSING"), ("bogus", "x")])
def test_invalid_scope_is_rejected(session, settings, scope, scope_id):
    with pytest.raises(ValueError):
        write_memory(
            session,
            settings,
            scope=scope,
            scope_id=scope_id,
            key="k",
            text="v",
        )


def test_scoped_memory_excludes_other_project(session, settings, project, tmp_path: Path):
    from cos.services.orchestrator import register_project

    other_dir = tmp_path / "other"
    other_dir.mkdir()
    other = register_project(
        session,
        name="Other Project",
        cwd=other_dir,
        settings=settings,
    )
    write_memory(
        session, settings, scope="project", scope_id=project.id, key="p1", text="ONLY_ONE"
    )
    write_memory(
        session, settings, scope="project", scope_id=other.id, key="p2", text="ONLY_TWO"
    )
    write_memory(
        session, settings, scope="global", scope_id="system", key="g", text="GLOBAL"
    )
    agent = session.scalar(select(Agent))
    entries = scoped_memory(session, project_id=project.id, agent=agent)
    text = "\n".join(entry.content_text or "" for entry in entries)
    assert "ONLY_ONE" in text and "GLOBAL" in text
    assert "ONLY_TWO" not in text


def test_render_scope_builds_readme(session, settings, project):
    write_memory(
        session, settings, scope="project", scope_id=project.id, key="a", text="alpha"
    )
    path = render_scope(session, settings, scope="project", scope_id=project.id)
    assert path.name == "README.md"
    assert "alpha" in path.read_text(encoding="utf-8")
