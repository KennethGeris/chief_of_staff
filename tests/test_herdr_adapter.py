from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from cos.runtime.herdr import HerdrAdapter, HerdrContextError


def test_control_requires_herdr_pane_context():
    adapter = HerdrAdapter(env={"PATH": ""})
    with pytest.raises(HerdrContextError):
        adapter.workspace_create(Path("."), "demo")


def test_workspace_create_builds_expected_command(monkeypatch, tmp_path):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout=json.dumps(
                {
                    "result": {
                        "workspace": {"workspace_id": "w1"},
                        "tab": {"tab_id": "w1:t1"},
                        "root_pane": {"pane_id": "w1:p1"},
                    }
                }
            ),
            stderr="",
        )

    monkeypatch.setattr("cos.runtime.herdr.subprocess.run", fake_run)
    adapter = HerdrAdapter(env={"HERDR_ENV": "1", "HERDR_PANE_ID": "w1:p0"})
    info = adapter.workspace_create(tmp_path, "api")
    assert info.workspace_id == "w1"
    assert calls[0] == [
        "herdr",
        "workspace",
        "create",
        "--cwd",
        str(tmp_path),
        "--label",
        "api",
        "--no-focus",
    ]


def test_agent_prompt_uses_wait_and_timeout(monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout=json.dumps({"result": {"agent": {"name": "dev", "status": "idle"}}}),
            stderr="",
        )

    monkeypatch.setattr("cos.runtime.herdr.subprocess.run", fake_run)
    adapter = HerdrAdapter(env={"HERDR_ENV": "1", "HERDR_PANE_ID": "w1:p1"})
    result = adapter.agent_prompt("dev", "do work", timeout_ms=9000)
    assert result.accepted is True
    assert "--wait" in calls[0]
    assert calls[0][-2:] == ["--timeout", "9000"]
