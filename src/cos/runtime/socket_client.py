"""Newline-delimited JSON client for the Herdr local socket API.

Herdr injects ``HERDR_SOCKET_PATH`` into managed pane processes. On Windows the
path is a named pipe; on Unix it is a domain socket. Both are opened with the
normal file API, so no third-party dependency is required.

Protocol reference: herdr 0.9.5 socket API, protocol 22.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from queue import Empty, Queue
from typing import Any


class HerdrSocketError(RuntimeError):
    def __init__(self, code: str, message: str, request_id: str = "") -> None:
        super().__init__(f"herdr socket error [{code}]: {message}")
        self.code = code
        self.message = message
        self.request_id = request_id


class EventsLost(HerdrSocketError):
    """The event history overran before this subscriber could drain it."""

    def __init__(self, message: str, request_id: str = "") -> None:
        super().__init__("events_lost", message, request_id)


class SocketContextError(RuntimeError):
    """Raised when a live socket client is created outside a Herdr pane."""


class _LineTransport:
    """Background line reader so request waits can have real timeouts."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._file = open(path, "r+b", buffering=0)  # type: ignore[assignment]
        self._queue: Queue[dict] = Queue()
        self._buffer = b""
        self._closed = threading.Event()
        self._thread = threading.Thread(
            target=self._read_loop, name="herdr-socket-reader", daemon=True
        )
        self._thread.start()

    def _read_loop(self) -> None:
        try:
            while not self._closed.is_set():
                chunk = self._file.read(4096)
                if not chunk:
                    break
                self._buffer += chunk
                while b"\n" in self._buffer:
                    raw, self._buffer = self._buffer.split(b"\n", 1)
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        message = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        continue
                    if isinstance(message, dict):
                        self._queue.put(message)
        except OSError:
            pass
        finally:
            self._queue.put({"__transport_closed__": True})

    def send(self, payload: dict) -> None:
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n"
        self._file.write(data)
        self._file.flush()

    def recv(self, timeout: float) -> dict:
        try:
            return self._queue.get(timeout=timeout)
        except Empty as exc:
            raise TimeoutError("timed out waiting for a Herdr socket response") from exc

    def close(self) -> None:
        self._closed.set()
        try:
            self._file.close()
        except OSError:
            pass


class HerdrSocketClient:
    def __init__(
        self,
        path: str | None = None,
        *,
        env: dict[str, str] | None = None,
        default_timeout: float = 30.0,
    ) -> None:
        self.env = env if env is not None else dict(os.environ)
        self.path = path or self.env.get("HERDR_SOCKET_PATH") or ""
        self.default_timeout = default_timeout
        self._transport: _LineTransport | None = None
        self.unsolicited: Queue[dict] = Queue()

    def check_context(self) -> None:
        if self.env.get("HERDR_ENV") != "1" or not self.path:
            raise SocketContextError(
                "HERDR_ENV=1 and HERDR_SOCKET_PATH are required for live socket access"
            )

    def connect(self) -> None:
        self.check_context()
        if self._transport is None:
            self._transport = _LineTransport(self.path)

    def close(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    def __enter__(self) -> HerdrSocketClient:
        self.connect()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def request(self, method: str, params: dict | None = None) -> dict:
        self.connect()
        assert self._transport is not None
        request_id = f"cos-{uuid.uuid4().hex}"
        self._transport.send(
            {"id": request_id, "method": method, "params": params or {}}
        )
        while True:
            message = self._transport.recv(self.default_timeout)
            if message.get("__transport_closed__"):
                raise HerdrSocketError("transport_closed", "socket closed by Herdr")
            if message.get("id") != request_id:
                self.unsolicited.put(message)
                continue
            if "error" in message:
                error = message["error"] or {}
                code = str(error.get("code", "unknown"))
                text = str(error.get("message", "unknown error"))
                if code == "events_lost":
                    raise EventsLost(text, request_id)
                raise HerdrSocketError(code, text, request_id)
            return dict(message.get("result") or {})

    def snapshot(self) -> dict:
        return self.request("session.snapshot")

    def subscribe(
        self,
        subscriptions: list[dict],
        *,
        on_event: Callable[[dict], None],
        timeout: float | None = None,
        max_events: int | None = None,
    ) -> int:
        """Subscribe and dispatch pushed events. Returns the number handled.

        Use ``max_events`` for bounded test/live drains; omit it for a long-lived
        monitor. ``timeout`` bounds the whole drain, not each individual read.
        """
        import time

        ack = self.request("events.subscribe", {"subscriptions": subscriptions})
        if ack.get("error"):
            raise HerdrSocketError("subscribe_failed", str(ack["error"]))
        deadline = None if timeout is None else time.monotonic() + timeout
        handled = 0
        assert self._transport is not None
        while max_events is None or handled < max_events:
            remaining = (
                self.default_timeout
                if deadline is None
                else max(0.05, deadline - time.monotonic())
            )
            message = self._transport.recv(remaining)
            if message.get("__transport_closed__"):
                raise HerdrSocketError("transport_closed", "subscription connection closed")
            code = (message.get("error") or {}).get("code") if "error" in message else None
            if code == "events_lost":
                raise EventsLost(str((message.get("error") or {}).get("message", "")))
            if "event" in message:
                on_event(message)
                handled += 1
            elif "id" in message:
                self.unsolicited.put(message)
            if deadline is not None and time.monotonic() >= deadline:
                break
        return handled

    @staticmethod
    def default_subscriptions(pane_ids: list[str] | None = None) -> list[dict]:
        """Events CoS needs: agent state transitions and optional output matches."""
        subscriptions: list[dict] = [{"type": "pane.agent_status_changed"}]
        for pane_id in pane_ids or []:
            subscriptions.append({"type": "pane.output_matched", "pane_id": pane_id})
        return subscriptions


def socket_path_from_env(env: dict[str, str] | None = None) -> Path | None:
    source = env if env is not None else dict(os.environ)
    value = source.get("HERDR_SOCKET_PATH")
    return Path(value) if value else None
