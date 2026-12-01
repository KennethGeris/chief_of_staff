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
    PROFILES,
    Completion,
    ModelCatalog,
    OpenCodeCliClient,
    ProviderError,
    ProviderTransport,
    build_completion_client,
    get_model_catalog,
    get_profile,
    is_free_opencode_model,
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
    monkeypatch.setenv("COS_MODEL_PROFILE", "opencode")
    monkeypatch.setenv("COS_MODEL_NAME", "opencode/big-pickle")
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


def _cli_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    profile: str = "opencode",
    model: str = "opencode/big-pickle",
) -> None:
    monkeypatch.setenv("COS_ROOT", str(tmp_path))
    monkeypatch.setenv("COS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("COS_DB_PATH", str(tmp_path / "state" / "cos.db"))
    monkeypatch.setenv("COS_RUNTIME", "model")
    monkeypatch.setenv("COS_MODEL_PROFILE", profile)
    monkeypatch.setenv("COS_MODEL_NAME", model)
    monkeypatch.setenv("COS_MODEL_BASE_URL", "http://127.0.0.1:11434/v1")


def _models_runner(stdout: str):
    def runner(command, **kwargs):
        assert command[1:] == ["models"], command
        return subprocess.CompletedProcess(
            args=command, returncode=0, stdout=stdout, stderr=""
        )

    return runner


def test_profile_registry_marks_optional_profiles_disabled() -> None:
    profiles = {profile.id: profile for profile in PROFILES}
    assert profiles["opencode"].enabled is True
    assert profiles["copilot"].enabled is False
    assert profiles["google"].enabled is False
    assert profiles["claude"].enabled is False
    assert profiles["google"].model_prefixes == ("google/",)
    assert profiles["copilot"].default_model == "github-copilot/gpt-5.3-codex"
    assert profiles["claude"].default_model is None


def test_free_model_derivation_uses_opencode_namespace() -> None:
    assert is_free_opencode_model("opencode/big-pickle") is True
    assert is_free_opencode_model("google/gemini-4-argon") is False
    assert is_free_opencode_model("anthropic/claude-sonnet-4-5") is False


def test_model_catalog_filters_and_can_show_all_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(providers.shutil, "which", lambda _name: "opencode")
    runner = _models_runner(
        "opencode/big-pickle\n"
        "opencode/beam-free\n"
        "anthropic/claude-sonnet-4-5\n"
        "google/gemini-4-argon\n"
    )
    profile = get_profile("opencode")

    filtered = get_model_catalog(
        profile=profile, opencode_bin="opencode", runner=runner
    )
    assert filtered.models == ("opencode/beam-free", "opencode/big-pickle")
    assert filtered.source == "opencode-cli"
    assert filtered.error is None

    everything = get_model_catalog(
        profile=profile, opencode_bin="opencode", runner=runner, all_models=True
    )
    assert "anthropic/claude-sonnet-4-5" in everything.models
    assert "google/gemini-4-argon" in everything.models


def test_model_catalog_reports_missing_binary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(providers.shutil, "which", lambda _name: None)
    catalog = get_model_catalog(
        profile=get_profile("opencode"), opencode_bin="opencode"
    )
    assert catalog.models == ()
    assert catalog.source == "opencode-cli"
    assert catalog.error is not None
    assert "not found on PATH" in catalog.error


def test_model_catalog_for_chat_profile_has_no_discovery() -> None:
    catalog = get_model_catalog(
        profile=get_profile("openai"), opencode_bin="opencode"
    )
    assert catalog.source == "none"
    assert catalog.models == ()
    assert catalog.error is None


def test_build_completion_client_rejects_disabled_profile(
    settings: Settings,
) -> None:
    cfg = _settings(settings)
    cfg.model_profile = "copilot"
    cfg.model_name = "github-copilot/gpt-5.3-codex"
    with pytest.raises(ProviderError, match="disabled"):
        build_completion_client(cfg)


def test_selfcheck_rejects_disabled_profile(
    session, settings: Settings
) -> None:
    cfg = _settings(settings)
    cfg.model_profile = "copilot"
    cfg.model_name = "github-copilot/gpt-5.3-codex"
    report = run_selfcheck(cfg, session)
    model_check = next(c for c in report["checks"] if c["name"] == "model config")
    assert model_check["ok"] is False
    assert "disabled" in model_check["detail"]


def test_provider_list_marks_enabled_and_disabled_profiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_env(tmp_path, monkeypatch)
    result = CliRunner().invoke(app, ["provider", "list"])
    assert result.exit_code == 0, result.output
    assert "opencode\tenabled\topencode-cli" in result.output
    assert "copilot\tdisabled\topencode-cli" in result.output
    assert "google\tdisabled\topencode-cli" in result.output
    assert "claude\tdisabled\topencode-cli" in result.output


def test_provider_use_rejects_disabled_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_env(tmp_path, monkeypatch)
    result = CliRunner().invoke(app, ["provider", "use", "copilot"])
    assert result.exit_code != 0
    assert "disabled" in result.output.lower()
    assert not (tmp_path / ".env.local").exists()


def test_provider_use_normalizes_opencode_model_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_env(tmp_path, monkeypatch)
    monkeypatch.setattr(providers.shutil, "which", lambda _name: "opencode")
    monkeypatch.setattr(
        providers.subprocess,
        "run",
        _models_runner("opencode/big-pickle\nopencode/beam-free\n"),
    )
    result = CliRunner().invoke(
        app, ["provider", "use", "opencode", "--model", "big-pickle"]
    )
    assert result.exit_code == 0, result.output
    contents = (tmp_path / ".env.local").read_text(encoding="utf-8")
    assert "COS_MODEL_NAME=opencode/big-pickle" in contents


def test_provider_models_all_shows_unfiltered_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_env(tmp_path, monkeypatch)
    monkeypatch.setattr(providers.shutil, "which", lambda _name: "opencode")
    monkeypatch.setattr(
        providers.subprocess,
        "run",
        _models_runner(
            "opencode/big-pickle\nanthropic/claude-sonnet-4-5\n"
        ),
    )
    result = CliRunner().invoke(app, ["provider", "models", "opencode", "--all"])
    assert result.exit_code == 0, result.output
    assert "opencode/big-pickle" in result.output
    assert "anthropic/claude-sonnet-4-5" in result.output


def test_provider_models_empty_cli_profile_explains_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_env(tmp_path, monkeypatch)
    monkeypatch.setattr(providers.shutil, "which", lambda _name: "opencode")
    monkeypatch.setattr(
        providers.subprocess,
        "run",
        _models_runner("opencode/big-pickle\n"),
    )
    result = CliRunner().invoke(app, ["provider", "models", "claude"])
    assert result.exit_code == 0, result.output
    assert "No models matched" in result.output
    assert "--all" in result.output


def test_provider_models_disabled_profile_is_inspectable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_env(tmp_path, monkeypatch)
    monkeypatch.setattr(providers.shutil, "which", lambda _name: "opencode")
    monkeypatch.setattr(
        providers.subprocess,
        "run",
        _models_runner("github-copilot/gpt-5.3-codex\n"),
    )
    result = CliRunner().invoke(app, ["provider", "models", "copilot"])
    assert result.exit_code == 0, result.output
    assert "github-copilot/gpt-5.3-codex" in result.output


def test_provider_check_disabled_profile_reports_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_env(tmp_path, monkeypatch)
    monkeypatch.setattr(providers.shutil, "which", lambda _name: "opencode")
    monkeypatch.setattr(
        providers.subprocess,
        "run",
        _models_runner("github-copilot/gpt-5.3-codex\n"),
    )
    result = CliRunner().invoke(app, ["provider", "check", "copilot"])
    assert result.exit_code == 1
    assert "DISABLED" in result.output


def test_provider_check_probe_refuses_disabled_profile_without_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_env(tmp_path, monkeypatch)
    result = CliRunner().invoke(
        app, ["provider", "check", "copilot", "--probe"]
    )
    assert result.exit_code == 1
    assert "--force" in result.output


class _ProbeClient:
    def __init__(self, content: str) -> None:
        self.content = content
        self.closed = False

    def complete(self, messages, *, tools=None, timeout_ms=120_000):
        return Completion(
            message={"role": "assistant", "content": self.content}, usage=7
        )

    def close(self) -> None:
        self.closed = True


def test_provider_check_probe_passes_with_json_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cos.cli as cli_module

    _cli_env(tmp_path, monkeypatch)
    monkeypatch.setattr(providers.shutil, "which", lambda _name: "opencode")
    monkeypatch.setattr(
        cli_module,
        "get_model_catalog",
        lambda **kwargs: ModelCatalog(
            models=("opencode/big-pickle",), source="opencode-cli"
        ),
    )
    client = _ProbeClient('{"ok": true}')
    monkeypatch.setattr(
        cli_module,
        "build_completion_client",
        lambda settings, **kwargs: client,
    )
    result = CliRunner().invoke(
        app, ["provider", "check", "opencode", "--probe"]
    )
    assert result.exit_code == 0, result.output
    assert "PASS" in result.output
    assert "probe via opencode/big-pickle" in result.output
    assert "7 tokens" in result.output
    assert client.closed is True


def test_provider_check_probe_rejects_non_json_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cos.cli as cli_module

    _cli_env(tmp_path, monkeypatch)
    monkeypatch.setattr(providers.shutil, "which", lambda _name: "opencode")
    monkeypatch.setattr(
        cli_module,
        "get_model_catalog",
        lambda **kwargs: ModelCatalog(
            models=("opencode/big-pickle",), source="opencode-cli"
        ),
    )
    monkeypatch.setattr(
        cli_module,
        "build_completion_client",
        lambda settings, **kwargs: _ProbeClient("not json"),
    )
    result = CliRunner().invoke(
        app, ["provider", "check", "opencode", "--probe"]
    )
    assert result.exit_code == 1
    assert "did not return a JSON object" in result.output


def test_provider_check_rejects_model_missing_from_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cos.cli as cli_module

    _cli_env(tmp_path, monkeypatch, model="opencode/not-a-real-model")
    monkeypatch.setattr(providers.shutil, "which", lambda _name: "opencode")
    monkeypatch.setattr(
        cli_module,
        "get_model_catalog",
        lambda **kwargs: ModelCatalog(
            models=("opencode/big-pickle",), source="opencode-cli"
        ),
    )
    result = CliRunner().invoke(app, ["provider", "check", "opencode"])
    assert result.exit_code == 1
    assert "is not in the discovered catalog" in result.output


def test_provider_check_chat_profile_uses_its_default_base_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cli_env(tmp_path, monkeypatch, profile="custom", model="unit-model")
    monkeypatch.setenv("COS_MODEL_API_KEY", "test-key")
    result = CliRunner().invoke(app, ["provider", "check", "openai"])
    assert result.exit_code == 0, result.output
    assert "https://api.openai.com/v1" in result.output
    assert "gpt-4o-mini" in result.output
