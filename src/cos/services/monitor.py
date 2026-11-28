"""Event-driven monitor: translates Herdr runtime events into orchestration state.

Herdr events are treated as *signals*, never as deliverables. Task results are
read only from validated JSON files written by agents.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from cos.config import Settings
from cos.db.base import utcnow
from cos.db.models import Agent, Task, TaskRun
from cos.domain.enums import MessageType, TaskStatus
from cos.runtime.base import RuntimePort
from cos.runtime.socket_client import (
    EventsLost,
    HerdrSocketClient,
    HerdrSocketError,
)
from cos.services import orchestrator
from cos.services.event_bus import emit


class EventSourcePort(ABC):
    @abstractmethod
    def drain(
        self,
        on_event: Callable[[dict], None],
        *,
        timeout: float | None = None,
        max_events: int | None = None,
    ) -> int:
        raise NotImplementedError

    def reconcile(self) -> None:
        """Recover from a lost event stream. No-op for sources without history."""


class HerdrEventSource(EventSourcePort):
    def __init__(
        self,
        client: HerdrSocketClient,
        *,
        pane_ids: list[str] | None = None,
        timeout: float = 1.0,
    ) -> None:
        self.client = client
        self.pane_ids = pane_ids or []
        self.timeout = timeout

    def subscriptions(self) -> list[dict]:
        return HerdrSocketClient.default_subscriptions(self.pane_ids)

    def drain(
        self,
        on_event: Callable[[dict], None],
        *,
        timeout: float | None = None,
        max_events: int | None = None,
    ) -> int:
        return self.client.subscribe(
            self.subscriptions(),
            on_event=on_event,
            timeout=self.timeout if timeout is None else timeout,
            max_events=max_events,
        )

    def reconcile(self) -> None:
        # The caller closes and rebuilds the client after events_lost.
        self.client.close()


class FakeEventSource(EventSourcePort):
    """Deterministic source for tests and dry runs."""

    def __init__(
        self,
        events: list[dict] | None = None,
        *,
        raise_events_lost: bool = False,
    ) -> None:
        self.events = list(events or [])
        self.raise_events_lost = raise_events_lost
        self.dispatched: list[dict] = []
        self.reconciled = False

    def drain(
        self,
        on_event: Callable[[dict], None],
        *,
        timeout: float | None = None,
        max_events: int | None = None,
    ) -> int:
        if self.raise_events_lost:
            self.raise_events_lost = False
            raise EventsLost("test event history overrun")
        events = self.events
        if max_events is not None:
            events = events[:max_events]
        for event in events:
            self.dispatched.append(event)
            on_event(event)
        self.events = self.events[len(events) :]
        return len(events)

    def reconcile(self) -> None:
        self.reconciled = True


class MonitorService:
    def __init__(
        self,
        session: Session,
        settings: Settings,
        runtime: RuntimePort,
        source: EventSourcePort,
    ) -> None:
        self.session = session
        self.settings = settings
        self.runtime = runtime
        self.source = source
        self.stats = {"events": 0, "results": 0, "rejected": 0, "reconciles": 0}

    @staticmethod
    def _agent_for_event(session: Session, data: dict) -> Agent | None:
        pane_id = data.get("pane_id")
        name = data.get("agent")
        if pane_id:
            agent = session.scalar(select(Agent).where(Agent.herdr_pane_id == pane_id))
            if agent is not None:
                return agent
        if name:
            return session.scalar(select(Agent).where(Agent.name == name))
        return None

    def handle_event(self, event: dict) -> None:
        kind = event.get("event") or ""
        data = event.get("data") or {}
        if kind == "pane.agent_status_changed":
            self._handle_status(data)
        elif kind == "pane.output_matched":
            # Output matches are only hints that a result file may be ready.
            self.poll_results()
        elif kind == "pane.exited":
            self._handle_exit(data)
        else:
            emit(
                self.session,
                "RUNTIME_EVENT",
                aggregate_type="runtime",
                aggregate_id=str(kind or "unknown"),
                actor="monitor",
                payload=event,
            )
        self.session.commit()

    def _handle_status(self, data: dict) -> None:
        agent = self._agent_for_event(self.session, data)
        if agent is None:
            return
        status = str(data.get("agent_status") or "unknown")
        previous = agent.status
        agent.status = status
        agent.last_heartbeat_at = utcnow()
        self.session.flush()
        emit(
            self.session,
            MessageType.AGENT_HEARTBEAT.value,
            aggregate_type="agent",
            aggregate_id=agent.id,
            project_id=agent.project_id,
            actor="monitor",
            payload={"from": previous, "to": status, "pane_id": data.get("pane_id")},
        )
        if status == "blocked":
            run = orchestrator.latest_run_for_agent(self.session, agent.id)
            if run is not None:
                task = self.session.get(Task, run.task_id)
                if task is not None and task.status == TaskStatus.RUNNING.value:
                    orchestrator.block_task(
                        self.session,
                        task_id=task.id,
                        reason=f"agent {agent.name} reported blocked state",
                        actor="monitor",
                    )
        elif status in {"idle", "done"} and previous == "blocked":
            for task in self.session.scalars(
                select(Task).where(
                    (Task.assigned_agent_id == agent.id)
                    & (Task.status == TaskStatus.BLOCKED.value)
                )
            ).all():
                orchestrator.transition_task(
                    self.session,
                    task.id,
                    TaskStatus.READY,
                    actor="monitor",
                    payload={"reason": "agent is available again"},
                )

    def _handle_exit(self, data: dict) -> None:
        agent = self._agent_for_event(self.session, data)
        if agent is None:
            return
        agent.status = "unknown"
        agent.herdr_pane_id = None
        agent.herdr_agent_name = None
        agent.herdr_session_ref = None
        self.session.flush()
        emit(
            self.session,
            "AGENT_PANE_EXITED",
            aggregate_type="agent",
            aggregate_id=agent.id,
            project_id=agent.project_id,
            actor="monitor",
            payload={"pane_id": data.get("pane_id")},
        )

    def poll_results(self) -> int:
        """Collect any result files that agents have written for running tasks."""
        from cos.agents.result_parser import ResultError

        collected = 0
        running = self.session.scalars(
            select(Task).where(Task.status == TaskStatus.RUNNING.value)
        ).all()
        for task in running:
            run = orchestrator.latest_run(self.session, task.id)
            if run is None:
                continue
            path = Path(run.result_ref or self.settings.results_dir / f"{run.id}.json")
            if not path.exists():
                continue
            try:
                orchestrator.collect_result(
                    self.session, task_id=task.id, settings=self.settings, result_path=path
                )
                collected += 1
            except ResultError as exc:
                self.stats["rejected"] += 1
                emit(
                    self.session,
                    "RESULT_REJECTED",
                    aggregate_type="task",
                    aggregate_id=task.id,
                    project_id=task.project_id,
                    task_id=task.id,
                    actor="monitor",
                    payload={"error": str(exc), "path": str(path)},
                )
                if hasattr(self.runtime, "notification_show"):
                    self.runtime.notification_show(
                        f"Invalid result for {task.id}", str(exc)[:240]
                    )
        self.stats["results"] += collected
        self.session.commit()
        return collected

    def reconcile_agents(self) -> None:
        """Authoritative refresh after events_lost or a cold start."""
        for agent in self.session.scalars(select(Agent)).all():
            if not agent.herdr_agent_name:
                continue
            try:
                info = self.runtime.agent_get(agent.herdr_agent_name)
            except Exception:
                continue
            agent.status = info.status or "unknown"
            agent.last_heartbeat_at = utcnow()
        self.session.flush()
        emit(
            self.session,
            "RUNTIME_RECONCILED",
            aggregate_type="runtime",
            aggregate_id="global",
            actor="monitor",
        )
        self.session.commit()

    def run(
        self,
        *,
        timeout: float | None = None,
        max_events: int | None = None,
        cycles: int = 1,
    ) -> dict:
        for _ in range(cycles):
            try:
                handled = self.source.drain(
                    self.handle_event, timeout=timeout, max_events=max_events
                )
                self.stats["events"] += handled
            except EventsLost:
                self.stats["reconciles"] += 1
                self.source.reconcile()
                self.reconcile_agents()
            except HerdrSocketError:
                # Transient transport failure: poll durable files and continue.
                pass
            self.poll_results()
            if timeout is not None:
                time.sleep(0)  # cooperative yield for long-lived loops
        return dict(self.stats)
