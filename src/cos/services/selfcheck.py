from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cos.config import Settings
from cos.db.models import Event, MemoryEntry, PermissionRule, Project, Task
from cos.services.governance import seed_rules
from cos.domain.task_machine import ALLOWED_TRANSITIONS, TaskStatus
from cos.runtime.factory import get_runtime
from cos.runtime.providers import ProviderTransport, get_profile
from cos.schemas.task import TaskResult


def _check(name: str, fn) -> dict[str, Any]:
    try:
        detail = fn()
        if detail is False:
            raise AssertionError("check returned false")
        return {"name": name, "ok": True, "detail": str(detail or "ok")}
    except Exception as exc:  # self-check reports failures instead of raising them
        return {"name": name, "ok": False, "detail": f"{type(exc).__name__}: {exc}"}


def _state_dirs(settings: Settings) -> str:
    settings.ensure_dirs()
    required = [
        settings.state_dir,
        settings.messages_dir,
        settings.results_dir,
        settings.memory_dir,
        settings.evaluation_dir,
        settings.proposals_dir,
        settings.tool_runs_dir,
        settings.db_path.parent,
    ]
    missing = [str(path) for path in required if not path.is_dir()]
    if missing:
        raise AssertionError(f"missing directories: {', '.join(missing)}")
    probe = settings.state_dir / ".selfcheck-write"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink(missing_ok=True)
    return f"{len(required)} directories writable"


def _database(session: Session | None) -> str:
    if session is None:
        return "skipped (no session)"
    counts = {
        name: session.scalar(select(func.count()).select_from(model)) or 0
        for name, model in (
            ("projects", Project),
            ("tasks", Task),
            ("events", Event),
            ("memory", MemoryEntry),
            ("rules", PermissionRule),
        )
    }
    return ", ".join(f"{key}={value}" for key, value in counts.items())


def _result_schema() -> str:
    valid = TaskResult(
        task_id="SELFCHECK",
        what_was_asked="check schema",
        what_was_completed="checked schema",
        validation_performed=["selfcheck"],
    )
    assert valid.type == "TASK_COMPLETED"
    try:
        TaskResult(task_id="SELFCHECK", what_was_asked="missing fields")
    except ValidationError:
        return "valid accepted; invalid rejected"
    raise AssertionError("invalid result was accepted")


def _task_machine() -> str:
    assert TaskStatus.ASSIGNED in ALLOWED_TRANSITIONS[TaskStatus.READY]
    assert TaskStatus.COMPLETED in ALLOWED_TRANSITIONS[TaskStatus.REVIEW]
    assert TaskStatus.READY not in ALLOWED_TRANSITIONS[TaskStatus.COMPLETED]
    return "ready→assigned and review→completed allowed; completed is terminal"


def _runtime(settings: Settings) -> str:
    runtime = get_runtime(settings, allow_fake=True)
    if runtime is None:
        raise AssertionError("no runtime selected")
    name = type(runtime).__name__
    close = getattr(runtime, "close", None)
    if callable(close):
        close()
    return name


def _tool_policy(session: Session | None) -> str:
    if session is None:
        return "skipped (no session)"
    seed_rules(session)
    required = {"tool.write_file", "tool.replace_text", "tool.run_command"}
    rows = {
        row.action_pattern: row.requires_approval
        for row in session.scalars(select(PermissionRule)).all()
    }
    missing = sorted(required - set(rows))
    if missing:
        raise AssertionError(f"missing gated tool rules: {', '.join(missing)}")
    if not all(rows[action] for action in required):
        raise AssertionError("write and command tools must require human approval")
    return "read-only tools open; writes and commands gated"


def _model_config(settings: Settings) -> str:
    if settings.runtime.strip().lower() != "model":
        return "not selected"
    profile = get_profile(settings.model_profile)
    if not profile.enabled:
        raise AssertionError(f"model profile {profile.id} is disabled")
    if not settings.model_name.strip():
        raise AssertionError("COS_MODEL_NAME is empty")
    if profile.transport == ProviderTransport.OPENCODE_CLI:
        if shutil.which(settings.opencode_bin) is None:
            raise AssertionError(f"{settings.opencode_bin} not found on PATH")
        return f"{profile.id} CLI with {settings.model_name}"
    if not settings.model_base_url.strip():
        raise AssertionError("COS_MODEL_BASE_URL is empty")
    if not settings.model_api_key:
        return "configured without a bearer key (valid for local endpoints)"
    return "configured"


def run_selfcheck(settings: Settings, session: Session | None = None) -> dict[str, Any]:
    """Run deterministic, non-network checks over local configuration and state."""
    checks = [
        _check("state directories", lambda: _state_dirs(settings)),
        _check("database", lambda: _database(session)),
        _check("result schema", _result_schema),
        _check("task state machine", _task_machine),
        _check("runtime selection", lambda: _runtime(settings)),
        _check("model config", lambda: _model_config(settings)),
        _check("tool policy", lambda: _tool_policy(session)),
    ]
    passed = sum(1 for check in checks if check["ok"])
    return {
        "schema": "selfcheck.v1",
        "ok": passed == len(checks),
        "summary": f"{passed}/{len(checks)} checks passed",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "checks": checks,
    }


def write_selfcheck_report(settings: Settings, report: dict[str, Any]) -> Path:
    settings.ensure_dirs()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = settings.evaluation_dir / f"selfcheck-{stamp}.json"
    path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return path
