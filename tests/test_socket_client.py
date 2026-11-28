from __future__ import annotations

import json

import pytest

from cos.runtime.socket_client import (
    EventsLost,
    HerdrSocketClient,
    HerdrSocketError,
    SocketContextError,
)

PIPE = r"\\.\pipe\herdr-test"


class ScriptedTransport:
    def __init__(self, responder) -> None:
        self.responder = responder
        self.sent: list[dict] = []
        self.last: dict = {}
        self.closed = False
        self.reads = 0

    def send(self, payload: dict) -> None:
        self.sent.append(payload)
        self.last = payload

    def recv(self, timeout: float) -> dict:
        self.reads += 1
        return self.responder(self.last, self.reads)

    def close(self) -> None:
        self.closed = True


def _client(responder) -> HerdrSocketClient:
    client = HerdrSocketClient(
        env={"HERDR_ENV": "1", "HERDR_SOCKET_PATH": PIPE}
    )
    client._transport = ScriptedTransport(responder)  # type: ignore[assignment]
    return client


def test_context_guard_requires_herdr_env():
    client = HerdrSocketClient(env={"PATH": ""})
    with pytest.raises(SocketContextError):
        client.connect()


def test_request_sends_ndjson_frame_and_returns_result():
    def responder(last, count):
        return {"id": last["id"], "result": {"type": "pong"}}

    client = _client(responder)
    result = client.request("ping")
    assert result == {"type": "pong"}
    frame = client._transport.sent[0]  # type: ignore[union-attr]
    assert frame["method"] == "ping"
    assert frame["params"] == {}
    assert frame["id"].startswith("cos-")


def test_request_raises_typed_socket_errors():
    def responder(last, count):
        return {
            "id": last["id"],
            "error": {"code": "not_found", "message": "pane not found"},
        }

    client = _client(responder)
    with pytest.raises(HerdrSocketError, match="not_found"):
        client.request("agent.get", {"target": "missing"})


def test_subscribe_dispatches_pushed_events():
    events = [
        {"event": "pane.agent_status_changed", "data": {"pane_id": "w1:p1"}},
        {"event": "pane.output_matched", "data": {"pane_id": "w1:p1"}},
    ]

    def responder(last, count):
        if count == 1:
            return {"id": last["id"], "result": {"type": "subscription_started"}}
        return events[min(count - 2, len(events) - 1)]

    client = _client(responder)
    seen: list[dict] = []
    handled = client.subscribe(
        [{"type": "pane.agent_status_changed"}], on_event=seen.append, max_events=2
    )
    assert handled == 2
    assert [event["event"] for event in seen] == [
        "pane.agent_status_changed",
        "pane.output_matched",
    ]
    assert client._transport.sent[0]["method"] == "events.subscribe"  # type: ignore[union-attr]


def test_events_lost_is_distinct_error():
    def responder(last, count):
        if count == 1:
            return {"id": last["id"], "result": {"type": "subscription_started"}}
        return {
            "id": last["id"],
            "error": {"code": "events_lost", "message": "history overrun"},
        }

    client = _client(responder)
    with pytest.raises(EventsLost):
        client.subscribe([{"type": "pane.agent_status_changed"}], on_event=lambda _: None, max_events=2)


def test_default_subscriptions():
    subscriptions = HerdrSocketClient.default_subscriptions(["w1:p2"])
    assert {"type": "pane.agent_status_changed"} in subscriptions
    assert {
        "type": "pane.output_matched",
        "pane_id": "w1:p2",
    } in subscriptions


def test_unsolicited_messages_are_buffered():
    def responder(last, count):
        if count == 1:
            return {"event": "pane.focused", "data": {"pane_id": "w1:p1"}}
        return {"id": last["id"], "result": {"type": "pong"}}

    client = _client(responder)
    assert client.request("ping") == {"type": "pong"}
    buffered = client.unsolicited.get_nowait()
    assert buffered["event"] == "pane.focused"
    assert json.dumps(buffered)
