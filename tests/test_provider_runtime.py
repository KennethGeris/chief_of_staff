from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from cos.cli import app
from cos.config import Settings
from cos.db.models import Agent
from cos.domain.enums import AgentRole, TaskStatus
from cos.runtime import providers
from cos.runtime.model import ModelRuntime
from cos.runtime.providers import (
    OpenCodeCliClient,
    ProviderError,
    ProviderTransport,
    get_profile,
    list_opencode_models,
)
from cos.services.orchestrator import assign_task, create_task, prepare_task
from cos.services.selfcheck import run_selfcheck


def _settings(base: Settings) -> Settings:
    cfg = Settings(
        root=base.root,
        state_dir=base.state_dir,
        db_path=base.db_path,
        runtime="model",
        model_profile="opencode",
        model_name="opencode/big-pickle",
        agent_timeout_ms=5000,
        model_tool_rounds=3,
    )
    cfg.ensure_dirs()
    return cfg


def _developer(session, project_id: str) -> Agent:
    return session.scalar(
        select(Agent).where(
            Agent.project_id == project_id, Agent.role == AgentRole.DEVELOPER.value
        )
    )


def _result(task_id: str) -> dict:
    return {
        "type": "TASK_COMPLETED",
        "task_id": task_id,
        "what_was_asked": "Inspect the project",
        "what_was_completed": "Inspected via the OpenCode CLI provider",
        "files_changed": [],
        "validation_performed": ["read scoped project files"],
        "remaining_issues": [],
        "decision_needed": {"type": "none", "detail": ""},
        "artifact_refs": [],
    }


def test_profile_lookup_and_transport() -> None:
    profile = get_profile("OPENCODE")
    assert profile.id == "opencode"
    assert profile.transport == ProviderTransport.OPENCODE_CLI
    assert profile.default_model == "opencode/big-pickle"
    with pytest.raises(ProviderError):
        get_profile("does-not-exist")


def test_list_opencode_models_filters_by_profile_prefix(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(providers.shutil, "which", lambda _name: "opencode")

    def runner(*args, **kwargs):
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout="opencode/big-pickle\nanthropic/claude-sonnet-4-5\nopencode/beam-free\n",
            stderr="",
        )

    models = list_opencode_models(
        profile=get_profile("opencode"),
        opencode_bin="opencode",
        runner=runner,
    )
    assert models == ["opencode/beam-free", "opencode/big-pickle"]


def test_opencode_cli_client_parses_text_tool_protocol(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _settings(settings)
    monkeypatch.setattr(providers.shutil, "which", lambda _name: "opencode")
    captured: dict = {}

    lines = [
        {"type": "step_start"},
        {"type": "text", "part": {"text": '{"tool_calls":[{"name":"list_files","arguments":{"path":"."}}]}'}},
        {"type": "step_finish", "part": {"tokens": {"input": 10, "output": 2}}},
    ]
    output = "\n".join(json.dumps(line) for line in lines)

    def runner(command, **kwargs):
        captured["command"] = command
        captured["prompt"] = kwargs["input"]
        captured["cwd"] = kwargs["cwd"]
        return subprocess.CompletedProcess(
            args=command, returncode=0, stdout=output, stderr=""
        )

    client = OpenCodeCliClient(cfg, prefix="opencode/", runner=runner)
    completion = client.complete(
        [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "user"},
        ],
        tools=[{"type": "function", "function": {"name": "list_files", "description": "List files"}}],
        timeout_ms=5000,
    )

    assert captured["command"][0:2] == ["opencode", "run"]
    assert "--model" in captured["command"]
    assert captured["command"][captured["command"].index("--model") + 1] == "opencode/big-pickle"
    assert "TOOL PROTOCOL" in captured["prompt"]
    assert "AVAILABLE SCOPED TOOLS" in captured["prompt"]
    assert Path(captured["cwd"]).name == "opencode"
    assert completion.usage == 12
    assert completion.message["tool_calls"][0]["function"]["name"] == "list_files"
    assert json.loads(completion.message["tool_calls"][0]["function"]["arguments"]) == {
        "path": "."
    }


def test_opencode_client_writes_denied_permission_config(settings: Settings) -> None:
    cfg = _settings(settings)
    path = providers.ensure_opencode_config(cfg)
    body = json.loads(path.read_text(encoding="utf-8"))
    assert body["permissions"] == [{"action": "*", "resource": "*", "effect": "deny"}]
    assert body["agents"]["build"]["permissions"] == body["permissions"]


def test_model_runtime_completes_task_via_opencode_client(
    session, settings: Settings, project, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _settings(settings)
    monkeypatch.setattr(providers.shutil, "which", lambda _name: "opencode")

    def runner(command, **kwargs):
        payload = "\n".join(
            json.dumps(line)
            for line in [
                {"type": "text", "part": {"text": json.dumps(_result("WRONG"))}},
                {"type": "step_finish", "part": {"tokens": {"input": 5}}},
            ]
        )
        return subprocess.CompletedProcess(
            args=command, returncode=0, stdout=payload, stderr=""
        )

    client = OpenCodeCliClient(cfg, prefix="opencode/", runner=runner)
    runtime = ModelRuntime(cfg, client=client)
    task = create_task(session, project_id=project.id, title="Use free model")
    prepare_task(session, task.id)
    run = assign_task(
        session,
        task_id=task.id,
        agent_id=_developer(session, project.id).id,
        runtime=runtime,
        settings=cfg,
    )

    assert task.status == TaskStatus.REVIEW.value
    assert run.status == "review"
    assert Path(run.result_ref).is_file()
    stored = json.loads(Path(run.result_ref).read_text(encoding="utf-8"))
    assert stored["task_id"] == task.id
    runtime.close()


def test_selfcheck_accepts_cli_profile_without_base_url(
    session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _settings(settings)
    cfg.model_base_url = ""
    monkeypatch.setattr(providers.shutil, "which", lambda _name: "opencode")
    report = run_selfcheck(cfg, session)
    model_check = next(c for c in report["checks"] if c["name"] == "model config")
    assert model_check["ok"] is True
    assert "opencode CLI" in model_check["detail"]

    monkeypatch.setattr(providers.shutil, "which", lambda _name: None)
    report = run_selfcheck(cfg, session)
    model_check = next(c for c in report["checks"] if c["name"] == "model config")
    assert model_check["ok"] is False
    assert "not found on PATH" in model_check["detail"]


def test_provider_use_writes_non_secret_env(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COS_ROOT", str(settings.root))
    monkeypatch.setenv("COS_STATE_DIR", str(settings.state_dir))
    monkeypatch.setenv("COS_DB_PATH", str(settings.db_path))
    runner = CliRunner()
    result = runner.invoke(
        app,
        ["provider", "use", "opencode", "--model", "opencode/big-pickle"],
    )
    assert result.exit_code == 0, result.output
    env_path = settings.root / ".env.local"
    contents = env_path.read_text(encoding="utf-8")
    assert "COS_RUNTIME=model" in contents
    assert "COS_MODEL_PROFILE=opencode" in contents
    assert "COS_MODEL_NAME=opencode/big-pickle" in contents
    assert "COS_MODEL_BASE_URL" not in contents
    assert "COS_MODEL_API_KEY" not in contents
    assert (settings.state_dir / "opencode" / "opencode.json").is_file()
