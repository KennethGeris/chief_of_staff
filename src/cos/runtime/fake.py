from __future__ import annotations

from pathlib import Path

from cos.runtime.base import (
    AgentInfo,
    PromptResult,
    PaneInfo,
    RuntimePort,
    WorkspaceInfo,
)


class FakeRuntime(RuntimePort):
    """Deterministic in-memory runtime for tests and dry runs."""

    persistent_refs = False

    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []
        self.agents: dict[str, AgentInfo] = {}
        self.pane_counter = 1

    def workspace_create(self, cwd: Path, label: str) -> WorkspaceInfo:
        self.calls.append(("workspace_create", str(cwd), label))
        return WorkspaceInfo("w-test", "w-test:t1", "w-test:p1")

    def pane_split(self, pane_id: str, direction: str = "right") -> PaneInfo:
        self.calls.append(("pane_split", pane_id, direction))
        self.pane_counter += 1
        return PaneInfo(f"w-test:p{self.pane_counter}")

    def agent_start(self, name: str, kind: str, pane_id: str) -> AgentInfo:
        self.calls.append(("agent_start", name, kind, pane_id))
        info = AgentInfo(name=name, pane_id=pane_id, status="idle")
        self.agents[name] = info
        return info

    def agent_prompt(
        self,
        name: str,
        text: str,
        *,
        wait: bool = True,
        timeout_ms: int = 120_000,
    ) -> PromptResult:
        self.calls.append(("agent_prompt", name, text, wait, timeout_ms))
        info = self.agents.get(name, AgentInfo(name, "w-test:p1", "idle"))
        self.agents[name] = AgentInfo(info.name, info.pane_id, "idle", info.session_ref)
        return PromptResult(accepted=True, status="idle")

    def agent_get(self, name: str) -> AgentInfo:
        self.calls.append(("agent_get", name))
        return self.agents.get(name, AgentInfo(name, "w-test:p1", "idle"))

    def agent_wait(
        self,
        name: str,
        *,
        until: tuple[str, ...] = ("idle", "done", "blocked"),
        timeout_ms: int = 120_000,
    ) -> AgentInfo:
        self.calls.append(("agent_wait", name, until, timeout_ms))
        return self.agent_get(name)

    def notification_show(self, title: str, body: str = "") -> None:
        self.calls.append(("notification_show", title, body))

    def worktree_create(self, cwd: Path, branch: str) -> WorkspaceInfo:
        self.calls.append(("worktree_create", str(cwd), branch))
        return WorkspaceInfo("w-wt", "w-wt:t1", "w-wt:p1")

    def set_status(self, name: str, status: str) -> None:
        info = self.agents.get(name, AgentInfo(name, "w-test:p1", status))
        self.agents[name] = AgentInfo(info.name, info.pane_id, status, info.session_ref)
