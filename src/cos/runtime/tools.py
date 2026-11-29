from __future__ import annotations

import difflib
import hashlib
import json
import os
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cos.config import Settings
from cos.db.models import Approval, Artifact, Project, Task, TaskRun
from cos.domain.enums import ApprovalStatus
from cos.services.event_bus import emit
from cos.services.governance import authorize
from cos.services.ids import next_id

_DENY_DIRS = {
    ".git",
    ".venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
}
_DENY_SUFFIXES = {".key", ".pem", ".pfx", ".p12"}
_SHELL_META = set(";&|<>`$")


class ToolDenied(RuntimeError):
    pass


@dataclass(frozen=True)
class ToolOutcome:
    ok: bool
    output: str
    approval_id: str | None = None
    pending: bool = False

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"ok": self.ok, "output": self.output}
        if self.approval_id:
            payload["approval_id"] = self.approval_id
        if self.pending:
            payload["pending"] = True
        return payload


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files inside the registered project. Excluded directories are hidden.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative directory; '.' means project root."},
                    "pattern": {"type": "string", "description": "Glob pattern such as '*' or '*.py'."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a UTF-8 text file inside the registered project. Secrets and .git are denied.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path from the project root."},
                    "offset": {"type": "integer", "description": "Character offset.", "default": 0},
                    "max_chars": {"type": "integer", "description": "Maximum characters to return.", "default": 12000},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or replace a project file. Requires a human approval; a diff is stored as evidence.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path from the project root."},
                    "content": {"type": "string", "description": "Full new file content."},
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "replace_text",
            "description": "Replace one exact text fragment in a project file. Requires human approval.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path from the project root."},
                    "old": {"type": "string", "description": "Exact text to find."},
                    "new": {"type": "string", "description": "Replacement text."},
                },
                "required": ["path", "old", "new"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run an allowlisted project command with a timeout. Requires human approval.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Exact command from COS_MODEL_COMMAND_ALLOWLIST, e.g. 'pytest -q'.",
                    }
                },
                "required": ["command"],
                "additionalProperties": False,
            },
        },
    },
]


def resolve_workspace_root(settings: Settings, project: Any) -> Path:
    """Resolve a registered project in host or container layout."""
    raw = str(project.cwd)
    host = Path(raw).expanduser()
    try:
        if host.is_dir():
            return host.resolve()
    except OSError:
        pass
    # Windows hosts register paths like C:\Users\me\repo. On Linux containers
    # those backslashes are literal characters, so normalize before taking the
    # mounted directory name.
    mounted = Path("/workspaces") / Path(raw.replace("\\", "/")).name
    if mounted.is_dir():
        return mounted.resolve()
    raise ToolDenied(f"project workspace is unavailable: {project.cwd}")


class WorkspaceTools:
    """Project-scoped tools used by the in-app agent runtime."""

    def __init__(
        self,
        session: Session,
        settings: Settings,
        *,
        task: Task,
        run: TaskRun,
        agent_name: str,
        root: Path,
    ) -> None:
        self.session = session
        self.settings = settings
        self.task = task
        self.run = run
        self.agent_name = agent_name
        self.root = root.resolve()
        self.pending_approval_id: str | None = None

    def _emit(self, event_type: str, tool: str, payload: dict[str, Any]) -> None:
        emit(
            self.session,
            event_type,
            aggregate_type="tool",
            aggregate_id=self.run.id,
            project_id=self.task.project_id,
            task_id=self.task.id,
            actor=self.agent_name,
            payload={"tool": tool, **payload},
        )

    def _safe_path(self, value: str) -> Path:
        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            candidate = self.root / candidate
        resolved = candidate.resolve()
        if not resolved.is_relative_to(self.root):
            raise ToolDenied(f"path escapes project workspace: {value}")
        if set(resolved.parts) & _DENY_DIRS:
            raise ToolDenied(f"path is in an excluded directory: {value}")
        if resolved.name.lower().startswith(".env") or resolved.suffix.lower() in _DENY_SUFFIXES:
            raise ToolDenied(f"path looks secret-bearing: {value}")
        return resolved

    def _authorize(self, tool: str, rationale: str) -> Approval | str | None:
        """Return None when allowed, an Approval when pending, or a denial message."""
        rationale = rationale[:300]
        action = f"tool.{tool}"
        existing = self.session.scalar(
            select(Approval)
            .where(
                (Approval.subject_type == "task")
                & (Approval.subject_id == self.task.id)
                & (Approval.action == action)
                & (Approval.requested_by == self.agent_name)
                & (Approval.rationale == rationale)
            )
            .order_by(Approval.requested_at.desc())
        )
        if existing is not None:
            if existing.status == ApprovalStatus.GRANTED.value:
                return None
            if existing.status == ApprovalStatus.PENDING.value:
                self.pending_approval_id = existing.id
                return existing
            if existing.status in {
                ApprovalStatus.REJECTED.value,
                ApprovalStatus.EXPIRED.value,
            }:
                message = f"approval {existing.id} was {existing.status} by a human"
                self._emit("TOOL_DENIED", tool, {"error": message})
                return message

        auth = authorize(
            self.session,
            action,
            actor=self.agent_name,
            project_id=self.task.project_id,
            subject_type="task",
            subject_id=self.task.id,
            rationale=rationale,
        )
        if auth.allowed:
            return None
        approval = self.session.get(Approval, auth.approval_id or "")
        self.pending_approval_id = auth.approval_id
        self._emit(
            "TOOL_APPROVAL_REQUIRED",
            tool,
            {"approval_id": auth.approval_id, "risk": auth.risk.value},
        )
        return approval

    @staticmethod
    def _diff(path: Path, old: str, new: str) -> str:
        label = str(path)
        return "".join(
            difflib.unified_diff(
                old.splitlines(keepends=True),
                new.splitlines(keepends=True),
                fromfile=f"a/{label}",
                tofile=f"b/{label}",
            )
        )[:8000]

    def _proposal(self, approval: Approval | None, tool: str, payload: dict[str, Any]) -> str:
        if approval is None:
            return ""
        self.settings.ensure_dirs()
        safe_id = approval.id.replace("/", "_").replace("\\", "_")
        path = self.settings.proposals_dir / f"{safe_id}-{tool}.json"
        path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        approval.evidence_ref = str(path)
        self.session.flush()
        return str(path)

    def _pending(self, approval: Approval, evidence: str) -> ToolOutcome:
        return ToolOutcome(
            False,
            json.dumps(
                {
                    "status": "approval_required",
                    "approval_id": approval.id,
                    "evidence": evidence,
                },
                ensure_ascii=False,
            ),
            approval_id=approval.id,
            pending=True,
        )

    def _artifact(self, path: Path, kind: str) -> None:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        try:
            relative = str(path.relative_to(self.root))
        except ValueError:
            relative = str(path)
        self.session.add(
            Artifact(
                id=next_id(self.session, "ART"),
                project_id=self.task.project_id,
                task_id=self.task.id,
                path=relative,
                kind=kind,
                checksum=digest,
            )
        )

    def list_files(self, path: str = ".", pattern: str = "*") -> ToolOutcome:
        try:
            root = self._safe_path(path)
            if not root.is_dir():
                raise ToolDenied(f"not a directory: {path}")
            paths: list[str] = []
            for item in sorted(root.rglob(pattern)):
                if set(item.relative_to(self.root).parts) & _DENY_DIRS:
                    continue
                if item.is_file():
                    paths.append(str(item.relative_to(self.root)))
                if len(paths) >= 200:
                    break
        except (OSError, ValueError, ToolDenied) as exc:
            self._emit("TOOL_DENIED", "list_files", {"error": str(exc)})
            return ToolOutcome(False, str(exc))
        self._emit("TOOL_EXECUTED", "list_files", {"count": len(paths)})
        return ToolOutcome(True, json.dumps({"files": paths}, ensure_ascii=False))

    def read_file(
        self, path: str, offset: int = 0, max_chars: int | None = None
    ) -> ToolOutcome:
        try:
            target = self._safe_path(path)
            limit = min(max(max_chars or self.settings.model_max_file_chars, 1), 50_000)
            content = target.read_text(encoding="utf-8", errors="replace")
            start = max(0, offset)
            payload = {
                "path": str(target.relative_to(self.root)),
                "content": content[start : start + limit],
                "offset": start,
                "truncated": len(content) > start + limit,
            }
        except (OSError, ValueError, ToolDenied) as exc:
            self._emit("TOOL_DENIED", "read_file", {"error": str(exc)})
            return ToolOutcome(False, str(exc))
        self._emit("TOOL_EXECUTED", "read_file", {"path": payload["path"]})
        return ToolOutcome(True, json.dumps(payload, ensure_ascii=False))

    def write_file(self, path: str, content: str) -> ToolOutcome:
        try:
            target = self._safe_path(path)
        except (OSError, ValueError, ToolDenied) as exc:
            self._emit("TOOL_DENIED", "write_file", {"error": str(exc)})
            return ToolOutcome(False, str(exc))
        relative = str(target.relative_to(self.root))
        old = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
        digest = hashlib.sha256(f"{old}\0{content}".encode("utf-8")).hexdigest()[:12]
        auth = self._authorize("write_file", f"write {relative} sha256:{digest}")
        if isinstance(auth, str):
            return ToolOutcome(False, auth)
        if auth is not None:
            evidence = self._proposal(
                auth,
                "write_file",
                {
                    "path": relative,
                    "diff": self._diff(target, old, content),
                    "content": content[: self.settings.model_max_file_chars * 2],
                },
            )
            return self._pending(auth, evidence)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            self._artifact(target, "tool-write")
        except OSError as exc:
            return ToolOutcome(False, str(exc))
        self._emit(
            "TOOL_EXECUTED",
            "write_file",
            {"path": relative, "bytes": len(content.encode("utf-8"))},
        )
        return ToolOutcome(True, json.dumps({"written": relative}, ensure_ascii=False))

    def replace_text(self, path: str, old: str, new: str) -> ToolOutcome:
        try:
            target = self._safe_path(path)
        except (OSError, ValueError, ToolDenied) as exc:
            self._emit("TOOL_DENIED", "replace_text", {"error": str(exc)})
            return ToolOutcome(False, str(exc))
        relative = str(target.relative_to(self.root))
        try:
            text = target.read_text(encoding="utf-8")
        except OSError as exc:
            return ToolOutcome(False, str(exc))
        digest = hashlib.sha256(f"{text}\0{old}\0{new}".encode("utf-8")).hexdigest()[:12]
        auth = self._authorize("replace_text", f"patch {relative} sha256:{digest}")
        if isinstance(auth, str):
            return ToolOutcome(False, auth)
        if auth is not None:
            proposal = {
                "path": relative,
                "old": old[:8000],
                "new": new[:8000],
                "diff": self._diff(target, old, new),
            }
            evidence = self._proposal(auth, "replace_text", proposal)
            return self._pending(auth, evidence)
        try:
            if old not in text:
                return ToolOutcome(False, "old text was not found in the file")
            target.write_text(text.replace(old, new, 1), encoding="utf-8")
            self._artifact(target, "tool-patch")
        except OSError as exc:
            return ToolOutcome(False, str(exc))
        self._emit("TOOL_EXECUTED", "replace_text", {"path": relative})
        return ToolOutcome(True, json.dumps({"patched": relative}, ensure_ascii=False))

    def run_command(self, command: str) -> ToolOutcome:
        normalized = " ".join(command.split())
        if any(char in normalized for char in _SHELL_META):
            self._emit("TOOL_DENIED", "run_command", {"command": normalized})
            return ToolOutcome(False, "shell metacharacters are not allowed")
        if normalized not in self.settings.command_allowlist:
            self._emit("TOOL_DENIED", "run_command", {"command": normalized})
            return ToolOutcome(False, f"command is not allowlisted: {normalized}")

        auth = self._authorize("run_command", f"run {normalized}")
        if isinstance(auth, str):
            return ToolOutcome(False, auth)
        if auth is not None:
            evidence = self._proposal(
                auth,
                "run_command",
                {"command": normalized, "cwd": str(self.root), "timeout_ms": self.settings.model_command_timeout_ms},
            )
            return self._pending(auth, evidence)

        env = {
            "PATH": os.environ.get("PATH", ""),
            "PATHEXT": os.environ.get("PATHEXT", ""),
            "SystemRoot": os.environ.get("SystemRoot", ""),
            "APPDATA": os.environ.get("APPDATA", ""),
            "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", ""),
            "USERPROFILE": os.environ.get("USERPROFILE", ""),
            "TEMP": os.environ.get("TEMP", ""),
            "TMP": os.environ.get("TMP", ""),
            "PYTHONUTF8": "1",
            "COS_TASK_ID": self.task.id,
            "COS_PROJECT_ID": self.task.project_id,
        }
        try:
            args = shlex.split(normalized, posix=os.name != "nt")
            completed = subprocess.run(
                args,
                cwd=self.root,
                env=env,
                capture_output=True,
                text=True,
                timeout=max(1, self.settings.model_command_timeout_ms) / 1000,
                check=False,
            )
            output = f"{completed.stdout}\n{completed.stderr}".strip()[:8000]
            payload = {"exit_code": completed.returncode, "output": output}
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            payload = {"exit_code": -1, "output": str(exc)}
        self._emit(
            "TOOL_EXECUTED",
            "run_command",
            {"command": normalized, "exit_code": payload["exit_code"]},
        )
        return ToolOutcome(
            payload["exit_code"] == 0, json.dumps(payload, ensure_ascii=False)
        )

    def dispatch(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        handlers = {
            "list_files": lambda: self.list_files(**arguments),
            "read_file": lambda: self.read_file(**arguments),
            "write_file": lambda: self.write_file(**arguments),
            "replace_text": lambda: self.replace_text(**arguments),
            "run_command": lambda: self.run_command(**arguments),
        }
        handler = handlers.get(name)
        if handler is None:
            self._emit("TOOL_DENIED", name, {"error": "unknown tool"})
            return ToolOutcome(False, f"unknown tool: {name}")
        try:
            return handler()
        except TypeError as exc:
            return ToolOutcome(False, f"invalid arguments for {name}: {exc}")
