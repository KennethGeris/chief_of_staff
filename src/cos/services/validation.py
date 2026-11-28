from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from cos.config import Settings
from cos.db.models import Project, Task
from cos.schemas.task import TaskResult
from cos.services.errors import ValidationError


def validate_result(
    session: Session,
    result: TaskResult,
    task: Task,
    settings: Settings,
    *,
    strict: bool = False,
) -> dict:
    """Validate agent claims against the task and project workspace.

    Schema validation happens before this function. Strict mode additionally
    checks that claimed files exist inside the project directory and that
    acceptance criteria are represented in the report.
    """
    project = session.get(Project, task.project_id)
    checks: list[dict] = []
    warnings: list[str] = []

    if not result.validation_performed:
        warnings.append("agent reported no validation commands")

    text = f"{result.what_was_completed}\n{' '.join(result.validation_performed)}".lower()
    for criterion in task.acceptance_criteria or []:
        covered = criterion.lower() in text
        checks.append({"kind": "acceptance_criterion", "criterion": criterion, "ok": covered})
        if not covered:
            warnings.append(f"acceptance criterion not explicitly evidenced: {criterion}")

    if project is not None and result.files_changed:
        root = Path(project.cwd).resolve()
        for relative in result.files_changed:
            candidate = (root / relative).resolve()
            inside = candidate.is_relative_to(root)
            exists = candidate.exists()
            # Path containment is always enforced; existence is strict-mode only.
            ok = inside and (exists or not strict)
            checks.append(
                {
                    "kind": "file",
                    "path": relative,
                    "ok": ok,
                    "inside_project": inside,
                    "exists": exists,
                }
            )
            if not inside:
                warnings.append(f"claimed file escapes project directory: {relative}")
            elif strict and not exists:
                warnings.append(f"claimed file does not exist: {relative}")

    ok = all(check["ok"] for check in checks) and bool(result.validation_performed)
    if strict and not ok:
        raise ValidationError("; ".join(warnings) or "result failed validation")
    return {
        "ok": ok,
        "strict": strict,
        "checks": checks,
        "warnings": warnings,
        "schema": "task_result.v1",
    }
