from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from cos.runtime.base import (
    AgentInfo,
    PromptResult,
    PaneInfo,
    RuntimePort,
    WorkspaceInfo,
)


class HerdrError(RuntimeError):
    pass


class HerdrContextError(HerdrError):
    """Raised when control is attempted outside a Herdr-managed pane."""


class HerdrAdapter(RuntimePort):
    """Thin CLI wrapper. Control commands require HERDR_ENV=1 and a caller pane."""

    def __init__(
        self,
        bin_path: str = "herdr",
        *,
        env: dict[str, str] | None = None,
        agent_timeout_ms: int = 120_000,
    ) -> None:
        self.bin_path = bin_path or os.environ.get("HERDR_BIN_PATH", "herdr")
        self.env = env if env is not None else dict(os.environ)
        self.agent_timeout_ms = agent_timeout_ms

    def check_context(self) -> None:
        if self.env.get("HERDR_ENV") != "1" or not self.env.get("HERDR_PANE_ID"):
            raise HerdrContextError(
                "not running inside a Herdr pane: HERDR_ENV and HERDR_PANE_ID are required "
                "before issuing control commands"
            )

    def _run(self, args: list[str], *, control: bool = True) -> dict:
        if control:
            self.check_context()
        try:
            completed = subprocess.run(
                [self.bin_path, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=self.env,
                check=False,
            )
        except OSError as exc:
            raise HerdrError(f"could not launch {self.bin_path}: {exc}") from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise HerdrError(
                f"herdr {' '.join(args)} failed (exit {completed.returncode}): {detail}"
            )
        raw = (completed.stdout or "").strip()
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HerdrError(
                f"herdr {' '.join(args)} returned non-JSON output: {raw[:400]}"
            ) from exc

    @staticmethod
    def _result(data: dict) -> dict:
        result = data.get("result", data)
        return result if isinstance(result, dict) else {}

    @staticmethod
    def _agent_info(payload: dict, fallback_name: str, fallback_pane: str) -> AgentInfo:
        agent = payload.get("agent") or payload
        if not isinstance(agent, dict):
            agent = {}
        session = agent.get("agent_session") or {}
        session_ref = None
        if isinstance(session, dict):
            value = session.get("value")
            session_ref = str(value) if value is not None else None
        return AgentInfo(
            name=str(agent.get("name") or fallback_name),
            pane_id=str(agent.get("pane_id") or fallback_pane),
            status=str(agent.get("status") or "unknown"),
            session_ref=session_ref,
        )

    def workspace_create(self, cwd: Path, label: str) -> WorkspaceInfo:
        data = self._run(
            ["workspace", "create", "--cwd", str(cwd), "--label", label, "--no-focus"]
        )
        result = self._result(data)
        workspace = result.get("workspace") or {}
        tab = result.get("tab") or {}
        root_pane = result.get("root_pane") or {}
        return WorkspaceInfo(
            workspace_id=str(workspace.get("workspace_id", "")),
            tab_id=str(tab.get("tab_id", "")),
            pane_id=str(root_pane.get("pane_id", "")),
        )

    def pane_split(self, pane_id: str, direction: str = "right") -> PaneInfo:
        if direction not in {"right", "down"}:
            raise HerdrError(f"invalid split direction: {direction}")
        data = self._run(["pane", "split", pane_id, "--direction", direction, "--no-focus"])
        pane = self._result(data).get("pane") or {}
        return PaneInfo(pane_id=str(pane.get("pane_id", "")))

    def agent_start(self, name: str, kind: str, pane_id: str) -> AgentInfo:
        data = self._run(["agent", "start", name, "--kind", kind, "--pane", pane_id])
        return self._agent_info(self._result(data), name, pane_id)

    def agent_prompt(
        self,
        name: str,
        text: str,
        *,
        wait: bool = True,
        timeout_ms: int | None = None,
    ) -> PromptResult:
        args = ["agent", "prompt", name, text]
        if wait:
            args.append("--wait")
        args.extend(["--timeout", str(timeout_ms or self.agent_timeout_ms)])
        data = self._run(args)
        result = self._result(data)
        status = None
        if isinstance(result.get("agent"), dict):
            status = result["agent"].get("status")
        return PromptResult(accepted=True, status=status)

    def agent_get(self, name: str) -> AgentInfo:
        data = self._run(["agent", "get", name])
        return self._agent_info(self._result(data), name, "")

    def agent_wait(
        self,
        name: str,
        *,
        until: tuple[str, ...] = ("idle", "done", "blocked"),
        timeout_ms: int | None = None,
    ) -> AgentInfo:
        args = ["agent", "wait", name]
        for state in until:
            args.extend(["--until", state])
        args.extend(["--timeout", str(timeout_ms or self.agent_timeout_ms)])
        data = self._run(args)
        return self._agent_info(self._result(data), name, "")

    def notification_show(self, title: str, body: str = "") -> None:
        args = ["notification", "show", title]
        if body:
            args.extend(["--body", body])
        self._run(args)

    def worktree_create(self, cwd: Path, branch: str) -> WorkspaceInfo:
        data = self._run(
            [
                "worktree",
                "create",
                "--cwd",
                str(Path(cwd).resolve()),
                "--branch",
                branch,
                "--no-focus",
            ]
        )
        result = self._result(data)
        workspace = result.get("workspace") or {}
        tab = result.get("tab") or {}
        root_pane = result.get("root_pane") or {}
        return WorkspaceInfo(
            workspace_id=str(workspace.get("workspace_id", "")),
            tab_id=str(tab.get("tab_id", "")),
            pane_id=str(root_pane.get("pane_id", "")),
        )
