from pathlib import Path

from typer.testing import CliRunner

from cos.cli import app


def test_cli_local_workflow(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("COS_ROOT", str(tmp_path))
    monkeypatch.setenv("COS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("COS_DB_PATH", str(tmp_path / "state" / "cos.db"))

    runner = CliRunner()
    init = runner.invoke(app, ["init"])
    assert init.exit_code == 0, init.output

    cwd = tmp_path / "cli-project"
    cwd.mkdir()
    added = runner.invoke(app, ["project", "add", "Demo", str(cwd)])
    assert added.exit_code == 0, added.output

    listed = runner.invoke(app, ["project", "list"])
    assert listed.exit_code == 0
    assert "demo" in listed.output

    created = runner.invoke(
        app, ["task", "create", "PROJECT-0001", "CLI task", "--criteria", "done"]
    )
    assert created.exit_code == 0, created.output
    tasks = runner.invoke(app, ["task", "list"])
    assert "CLI task" in tasks.output
