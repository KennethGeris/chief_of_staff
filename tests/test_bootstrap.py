from __future__ import annotations

from sqlalchemy import create_engine, inspect

from cos.bootstrap import prepare_database
from cos.config import Settings
from cos.db.base import Base
import cos.db.models  # noqa: F401


def _settings(tmp_path: object, monkeypatch: object) -> Settings:
    root = tmp_path
    state = root / "state"
    db = state / "cos.db"
    monkeypatch.setenv("COS_ROOT", str(root))
    monkeypatch.setenv("COS_STATE_DIR", str(state))
    monkeypatch.setenv("COS_DB_PATH", str(db))
    return Settings(root=root, state_dir=state, db_path=db)


def test_fresh_database_is_migrated(tmp_path, monkeypatch) -> None:
    settings = _settings(tmp_path, monkeypatch)

    assert prepare_database(settings) == "created"

    inspector = inspect(create_engine(f"sqlite:///{settings.db_path.as_posix()}"))
    tables = set(inspector.get_table_names())
    assert "approval" in tables
    assert "alembic_version" in tables


def test_unversioned_database_is_repaired_and_stamped(tmp_path, monkeypatch) -> None:
    settings = _settings(tmp_path, monkeypatch)
    settings.ensure_dirs()
    engine = create_engine(f"sqlite:///{settings.db_path.as_posix()}")
    Base.metadata.create_all(engine)

    # Simulate a pre-Phase-2 DB created by init_db() without version metadata.
    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE agent DROP COLUMN max_concurrent")
        connection.exec_driver_sql("ALTER TABLE task DROP COLUMN required_role")
        connection.exec_driver_sql("ALTER TABLE task DROP COLUMN isolation")

    assert prepare_database(settings) == "stamped"

    inspector = inspect(engine)
    agent_columns = {column["name"] for column in inspector.get_columns("agent")}
    task_columns = {column["name"] for column in inspector.get_columns("task")}
    assert "max_concurrent" in agent_columns
    assert "required_role" in task_columns
    assert "isolation" in task_columns
    assert "alembic_version" in set(inspector.get_table_names())


def test_empty_version_table_is_repaired(tmp_path, monkeypatch) -> None:
    settings = _settings(tmp_path, monkeypatch)
    settings.ensure_dirs()
    engine = create_engine(f"sqlite:///{settings.db_path.as_posix()}")
    Base.metadata.create_all(engine)

    # Simulate an aborted first upgrade that left only the version table.
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"
        )

    assert prepare_database(settings) == "stamped"

    inspector = inspect(engine)
    assert "approval" in set(inspector.get_table_names())
    assert "alembic_version" in set(inspector.get_table_names())
