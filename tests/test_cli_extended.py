from pathlib import Path

from typer.testing import CliRunner

from cos.cli import app
from cos.runtime.fake import FakeRuntime


def _env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("COS_ROOT", str(tmp_path))
    monkeypatch.setenv("COS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("COS_DB_PATH", str(tmp_path / "state" / "cos.db"))
    # Ignore a host .env.local provider selection so CLI guard tests stay deterministic.
    monkeypatch.setenv("COS_RUNTIME", "auto")
    monkeypatch.setenv("COS_MODEL_PROFILE", "custom")
    monkeypatch.setenv("COS_MODEL_NAME", "qwen2.5-coder")
    monkeypatch.setenv("COS_MODEL_BASE_URL", "http://127.0.0.1:11434/v1")
    monkeypatch.delenv("HERDR_ENV", raising=False)
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)


def test_extended_cli_workflow(tmp_path: Path, monkeypatch):
    _env(tmp_path, monkeypatch)
    runner = CliRunner()

    assert runner.invoke(app, ["init"]).exit_code == 0
    cwd = tmp_path / "cli-ext"
    cwd.mkdir()
    assert runner.invoke(app, ["project", "add", "Ext", str(cwd)]).exit_code == 0

    created = runner.invoke(
        app,
        [
            "task",
            "create",
            "PROJECT-0001",
            "Plan via CLI",
            "--description",
            "Subtasks:\n- Draft\n- Ship",
        ],
    )
    assert created.exit_code == 0, created.output

    cycle = runner.invoke(
        app, ["pm", "cycle", "--project", "PROJECT-0001", "--no-schedule"]
    )
    assert cycle.exit_code == 0, cycle.output
    assert "1 planned" in cycle.output

    tasks = runner.invoke(app, ["task", "list", "--project", "PROJECT-0001"])
    assert "Draft" in tasks.output and "Ship" in tasks.output

    capacity = runner.invoke(app, ["agent", "capacity", "dev-ext", "--max-concurrent", "3"])
    assert capacity.exit_code == 0, capacity.output
    assert "max_concurrent=3" in capacity.output

    memory = runner.invoke(
        app, ["memory", "write", "project", "PROJECT-0001", "note", "remember"]
    )
    assert memory.exit_code == 0, memory.output
    fetched = runner.invoke(app, ["memory", "get", "project", "PROJECT-0001"])
    assert "remember" in fetched.output

    render = runner.invoke(app, ["memory", "render", "project", "PROJECT-0001"])
    assert render.exit_code == 0, render.output
    assert Path(render.output.strip().split()[-1]).exists()

    budget = runner.invoke(
        app, ["budget", "set", "project", "PROJECT-0001", "--max-runs", "2"]
    )
    assert budget.exit_code == 0, budget.output
    budgets = runner.invoke(app, ["budget", "list"])
    assert "project/PROJECT-0001" in budgets.output

    approval = runner.invoke(
        app, ["approval", "request", "deploy.production", "release", "--actor", "cos"]
    )
    assert approval.exit_code == 0, approval.output
    approval_id = approval.output.strip().split()[1]
    decide = runner.invoke(
        app,
        ["approval", "decide", approval_id, "--decision", "granted", "--by", "you"],
    )
    assert decide.exit_code == 0, decide.output

    events = runner.invoke(app, ["event", "list"])
    assert events.exit_code == 0
    assert "PM_PLAN_APPLIED" in events.output

    monitor = runner.invoke(app, ["monitor", "--once"])
    assert monitor.exit_code == 0, monitor.output
    assert "Monitor stats" in monitor.output


def test_project_attach_requires_herdr_pane(tmp_path: Path, monkeypatch):
    _env(tmp_path, monkeypatch)
    runner = CliRunner()
    runner.invoke(app, ["init"])
    cwd = tmp_path / "attach-ext"
    cwd.mkdir()
    runner.invoke(app, ["project", "add", "Attach", str(cwd)])

    result = runner.invoke(app, ["project", "attach", "PROJECT-0001"])
    assert result.exit_code != 0
    assert "requires a Herdr pane" in result.output


def test_project_attach_with_runtime(tmp_path: Path, monkeypatch):
    _env(tmp_path, monkeypatch)
    monkeypatch.setattr("cos.cli._runtime", lambda _settings: FakeRuntime())
    runner = CliRunner()
    runner.invoke(app, ["init"])
    cwd = tmp_path / "attach-ext"
    cwd.mkdir()
    runner.invoke(app, ["project", "add", "Attach", str(cwd)])

    result = runner.invoke(app, ["project", "attach", "PROJECT-0001"])
    assert result.exit_code == 0, result.output
    assert "workspace w-test" in result.output
    alias = runner.invoke(app, ["agent", "attach", "PROJECT-0001"])
    assert alias.exit_code == 0, alias.output
