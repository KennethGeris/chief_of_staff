from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from cos.config import Settings
from cos.db.models import Agent, Approval, Artifact, Event, TaskRun
from cos.domain.enums import AgentRole, TaskStatus
from cos.runtime.model import ModelRuntime
from cos.runtime.tools import WorkspaceTools, resolve_workspace_root
from cos.services.agent_resume import resume_task
from cos.services.errors import OrchestrationError
from cos.services.governance import decide_approval
from cos.services.ids import next_id
from cos.services.orchestrator import create_task, prepare_task


def _settings(base: Settings) -> Settings:
    cfg = Settings(
        root=base.root,
        state_dir=base.state_dir,
        db_path=base.db_path,
        runtime="model",
        model_base_url="https://tools.test/v1",
        model_name="tool-model",
        model_api_key="test-key",
        agent_timeout_ms=5000,
        model_tools_enabled=True,
        model_tool_rounds=4,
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
        "what_was_completed": "Inspected the project with scoped tools",
        "files_changed": [],
        "validation_performed": ["listed project files with list_files"],
        "remaining_issues": [],
        "decision_needed": {"type": "none", "detail": ""},
        "artifact_refs": [],
    }


def _tool_call(call_id: str, name: str, arguments: dict) -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def test_read_only_tool_loop_inspects_project(session, settings: Settings, project):
    cfg = _settings(settings)
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append(body)
        if len(captured) == 1:
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [_tool_call("c1", "list_files", {"path": ".", "pattern": "*"})],
            }
        else:
            message = {"role": "assistant", "content": json.dumps(_result("WRONG"))}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": message}],
                "usage": {"total_tokens": 12},
            },
        )

    runtime = ModelRuntime(cfg, client=httpx.Client(transport=httpx.MockTransport(handler)))
    task = create_task(session, project_id=project.id, title="Inspect project")
    prepare_task(session, task.id)
    from cos.services.orchestrator import assign_task

    run = assign_task(
        session,
        task_id=task.id,
        agent_id=_developer(session, project.id).id,
        runtime=runtime,
        settings=cfg,
    )

    assert task.status == TaskStatus.REVIEW.value
    assert run.status == "review"
    assert captured[0].get("tools")
    tool_events = session.scalars(
        select(Event).where(Event.event_type == "TOOL_EXECUTED")
    ).all()
    assert any((event.payload or {}).get("tool") == "list_files" for event in tool_events)
    stored = json.loads(Path(run.result_ref).read_text(encoding="utf-8"))
    assert stored["task_id"] == task.id
    runtime.close()


def test_write_tool_pauses_for_approval_then_resumes(session, settings: Settings, project):
    cfg = _settings(settings)
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append(body)
        if len(captured) == 1:
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    _tool_call("c1", "write_file", {"path": "notes.txt", "content": "hello"})
                ],
            }
        else:
            result = _result("WRONG")
            result["files_changed"] = ["notes.txt"]
            message = {"role": "assistant", "content": json.dumps(result)}
        return httpx.Response(
            200,
            json={"choices": [{"message": message}], "usage": {"total_tokens": 8}},
        )

    runtime = ModelRuntime(cfg, client=httpx.Client(transport=httpx.MockTransport(handler)))
    task = create_task(session, project_id=project.id, title="Write a note")
    prepare_task(session, task.id)
    from cos.services.orchestrator import assign_task

    run = assign_task(
        session,
        task_id=task.id,
        agent_id=_developer(session, project.id).id,
        runtime=runtime,
        settings=cfg,
    )

    assert task.status == TaskStatus.APPROVAL_REQUIRED.value
    assert run.status == "awaiting_approval"
    assert not (resolve_workspace_root(cfg, project) / "notes.txt").exists()

    approval = session.scalar(
        select(Approval).where(Approval.action == "tool.write_file")
    )
    assert approval is not None
    assert approval.status == "pending"
    assert approval.subject_id == task.id
    assert approval.evidence_ref and Path(approval.evidence_ref).is_file()
    evidence = json.loads(Path(approval.evidence_ref).read_text(encoding="utf-8"))
    assert "+hello" in evidence["diff"]

    with pytest.raises(OrchestrationError, match="still pending"):
        resume_task(
            session,
            task_id=task.id,
            approval_id=approval.id,
            runtime=runtime,
            settings=cfg,
            actor="you",
        )

    decide_approval(session, approval.id, decision="granted", decided_by="you")
    resumed = resume_task(
        session,
        task_id=task.id,
        approval_id=approval.id,
        runtime=runtime,
        settings=cfg,
        actor="you",
    )

    assert (resolve_workspace_root(cfg, project) / "notes.txt").read_text(
        encoding="utf-8"
    ) == "hello"
    assert task.status == TaskStatus.REVIEW.value
    assert resumed.status == "review"
    assert session.scalar(
        select(Artifact).where(
            (Artifact.task_id == task.id) & (Artifact.path == "notes.txt")
        )
    ) is not None
    approvals = session.scalars(
        select(Approval).where(Approval.action == "tool.write_file")
    ).all()
    assert len(approvals) == 1
    runtime.close()


def test_rejected_approval_is_reused_as_denial(session, settings: Settings, project):
    cfg = _settings(settings)
    task = create_task(session, project_id=project.id, title="Rejected write")
    run = TaskRun(
        id=next_id(session, "RUN"),
        task_id=task.id,
        agent_id=_developer(session, project.id).id,
        attempt=1,
        status="running",
    )
    session.add(run)
    session.flush()
    tools = WorkspaceTools(
        session,
        cfg,
        task=task,
        run=run,
        agent_name=_developer(session, project.id).name,
        root=resolve_workspace_root(cfg, project),
    )

    first = tools.write_file("denied.txt", "do not write")
    assert first.pending and first.approval_id
    approval = session.get(Approval, first.approval_id)
    assert approval is not None
    decide_approval(session, approval.id, decision="rejected", decided_by="you")

    second = tools.write_file("denied.txt", "do not write")
    assert not second.ok
    assert not second.pending
    assert "rejected" in second.output
    assert not (resolve_workspace_root(cfg, project) / "denied.txt").exists()
    approvals = session.scalars(
        select(Approval).where(Approval.action == "tool.write_file")
    ).all()
    assert len(approvals) == 1


def test_path_escape_is_denied_without_leaking_file(session, settings: Settings, project, tmp_path):
    cfg = _settings(settings)
    secret = tmp_path / "outside.txt"
    secret.write_text("TOP_SECRET_OUTSIDE", encoding="utf-8")
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append(body)
        if len(captured) == 1:
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    _tool_call("c1", "read_file", {"path": "../outside.txt"})
                ],
            }
        else:
            message = {"role": "assistant", "content": json.dumps(_result("WRONG"))}
        return httpx.Response(
            200, json={"choices": [{"message": message}], "usage": {"total_tokens": 4}}
        )

    runtime = ModelRuntime(cfg, client=httpx.Client(transport=httpx.MockTransport(handler)))
    task = create_task(session, project_id=project.id, title="Reject escape")
    prepare_task(session, task.id)
    from cos.services.orchestrator import assign_task

    assign_task(
        session,
        task_id=task.id,
        agent_id=_developer(session, project.id).id,
        runtime=runtime,
        settings=cfg,
    )

    assert task.status == TaskStatus.REVIEW.value
    second_call = json.dumps(captured[1])
    assert "path escapes project workspace" in second_call
    assert "TOP_SECRET_OUTSIDE" not in second_call
    denied = session.scalars(select(Event).where(Event.event_type == "TOOL_DENIED")).all()
    assert any((event.payload or {}).get("tool") == "read_file" for event in denied)
    runtime.close()


def test_command_tool_requires_approval_and_records_execution(
    session, settings: Settings, project, monkeypatch
):
    cfg = Settings(
        root=settings.root,
        state_dir=settings.state_dir,
        db_path=settings.db_path,
        model_command_allowlist="python -V",
    )
    cfg.ensure_dirs()
    task = create_task(session, project_id=project.id, title="Run test command")
    run = TaskRun(
        id=next_id(session, "RUN"),
        task_id=task.id,
        agent_id=_developer(session, project.id).id,
        attempt=1,
        status="running",
    )
    session.add(run)
    session.flush()

    tools = WorkspaceTools(
        session,
        cfg,
        task=task,
        run=run,
        agent_name=_developer(session, project.id).name,
        root=resolve_workspace_root(cfg, project),
    )
    first = tools.run_command("python -V")
    assert first.pending and first.approval_id
    approval = session.get(Approval, first.approval_id)
    assert approval is not None and approval.status == "pending"
    assert approval.evidence_ref and Path(approval.evidence_ref).is_file()

    decide_approval(session, approval.id, decision="granted", decided_by="you")
    monkeypatch.setattr(
        "cos.runtime.tools.subprocess.run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, "Python 3.12", ""),
    )
    second = tools.run_command("python -V")
    assert second.ok
    assert json.loads(second.output)["exit_code"] == 0
    executed = session.scalars(
        select(Event).where(Event.event_type == "TOOL_EXECUTED")
    ).all()
    assert any((event.payload or {}).get("tool") == "run_command" for event in executed)
