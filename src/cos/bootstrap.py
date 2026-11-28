from __future__ import annotations

import os

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Engine

from cos.config import Settings
from cos.db.base import Base
import cos.db.models  # noqa: F401  register all tables on Base.metadata

# Columns introduced by be530cc1cb77. Older databases created by init_db()
# have no alembic_version table, so they need a forward-only repair before
# being stamped at head.
_UNVERSIONED_COLUMNS: dict[str, dict[str, str]] = {
    "agent": {"max_concurrent": "INTEGER NOT NULL DEFAULT 1"},
    "task": {
        "required_role": "VARCHAR(30)",
        "isolation": "JSON",
    },
}


def _engine_for(settings: Settings) -> Engine:
    return create_engine(f"sqlite:///{settings.db_path.as_posix()}")


def _alembic_config(settings: Settings) -> Config:
    # env.py reads Settings(), so make the passed settings authoritative for
    # programmatic upgrades and stamps too.
    os.environ["COS_ROOT"] = str(settings.root)
    os.environ["COS_STATE_DIR"] = str(settings.state_dir)
    os.environ["COS_DB_PATH"] = str(settings.db_path)
    return Config("alembic.ini")


def _repair_unversioned(engine: Engine) -> None:
    Base.metadata.create_all(engine)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    with engine.begin() as connection:
        for table, columns in _UNVERSIONED_COLUMNS.items():
            if table not in tables:
                continue
            existing = {column["name"] for column in inspect(connection).get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing:
                    connection.exec_driver_sql(
                        f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"
                    )


def prepare_database(settings: Settings | None = None) -> str:
    """Bring the local SQLite database to Alembic head.

    Returns one of ``created``, ``upgraded``, or ``stamped``.
    """
    settings = settings or Settings()
    settings.ensure_dirs()
    config = _alembic_config(settings)
    engine = _engine_for(settings)

    tables = set(inspect(engine).get_table_names())
    if not tables:
        command.upgrade(config, "head")
        return "created"

    if "alembic_version" in tables:
        with engine.connect() as connection:
            row = connection.exec_driver_sql(
                "SELECT version_num FROM alembic_version LIMIT 1"
            ).fetchone()
        if row and row[0]:
            command.upgrade(config, "head")
            return "upgraded"

        # A failed first upgrade can leave an empty version table behind.
        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE alembic_version")

    _repair_unversioned(engine)
    command.stamp(config, "head")
    return "stamped"


if __name__ == "__main__":
    print(prepare_database())
