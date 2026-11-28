from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path


def test_baseline_migration_creates_schema(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "migrated.db"
    env = os.environ.copy()
    env["COS_DB_PATH"] = str(db_path)

    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=project_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout

    connection = sqlite3.connect(db_path)
    tables = {
        row[0]
        for row in connection.execute(
            "select name from sqlite_master where type = ?", ("table",)
        )
    }
    connection.close()
    assert {"project", "task", "task_run", "approval", "event"}.issubset(tables)
