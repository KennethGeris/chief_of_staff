from __future__ import annotations

import json
from pathlib import Path

from cos.schemas.task import TaskResult


class ResultError(ValueError):
    pass


def load_result(path: Path, *, expected_task_id: str | None = None) -> TaskResult:
    if not path.exists():
        raise ResultError(f"result file does not exist: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ResultError(f"result file is not valid JSON: {path}") from exc
    try:
        result = TaskResult.model_validate(raw)
    except Exception as exc:  # pydantic ValidationError
        raise ResultError(f"result file does not match task_result.v1: {exc}") from exc
    if expected_task_id and result.task_id != expected_task_id:
        raise ResultError(
            f"result file is for {result.task_id}, expected {expected_task_id}"
        )
    return result
