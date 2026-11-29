from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class WorkspaceInfo:
    workspace_id: str
    tab_id: str
    pane_id: str


@dataclass(frozen=True)
class PaneInfo:
    pane_id: str


@dataclass(frozen=True)
class AgentInfo:
    name: str
    pane_id: str
    status: str = "unknown"
    session_ref: str | None = None


@dataclass(frozen=True)
class PromptResult:
    accepted: bool = True
    status: str | None = None
    # In-app tool runtimes can pause on a human approval before doing more work.
    pending: bool = False
    approval_id: str | None = None
    tokens: int | None = None


class RuntimePort(ABC):
    # Real runtimes return reusable pane/agent refs. Simulated ones do not;
    # persisting their placeholder refs would block later live attachment.
    persistent_refs: bool = True
    # In-process model runtimes complete a result during agent_prompt, so the
    # orchestrator collects it immediately instead of waiting for Herdr events.
    auto_collect: bool = False

    def bind_context(self, **context: object) -> None:
        """Optional: give in-process runtimes the current DB/task/run context."""
        return None

    @abstractmethod
    def workspace_create(self, cwd: Path, label: str) -> WorkspaceInfo:
        raise NotImplementedError

    @abstractmethod
    def pane_split(self, pane_id: str, direction: str = "right") -> PaneInfo:
        raise NotImplementedError

    @abstractmethod
    def agent_start(self, name: str, kind: str, pane_id: str) -> AgentInfo:
        raise NotImplementedError

    @abstractmethod
    def agent_prompt(
        self,
        name: str,
        text: str,
        *,
        wait: bool = True,
        timeout_ms: int = 120_000,
    ) -> PromptResult:
        raise NotImplementedError

    @abstractmethod
    def agent_get(self, name: str) -> AgentInfo:
        raise NotImplementedError

    @abstractmethod
    def agent_wait(
        self,
        name: str,
        *,
        until: tuple[str, ...] = ("idle", "done", "blocked"),
        timeout_ms: int = 120_000,
    ) -> AgentInfo:
        raise NotImplementedError

    @abstractmethod
    def notification_show(self, title: str, body: str = "") -> None:
        raise NotImplementedError

    def worktree_create(self, cwd: Path, branch: str) -> WorkspaceInfo:
        """Optional: open an isolated Git worktree as a new Herdr workspace."""
        raise NotImplementedError
