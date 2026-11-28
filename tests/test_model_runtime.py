from __future__ import annotations

import json
from pathlib import Path

import httpx
from sqlalchemy import select

from cos.config import Settings
from cos.db.models import Agent
from cos.domain.enums import AgentRole, TaskStatus
from cos.runtime.factory import get_runtime
from cos.runtime.model import ModelRuntime
from cos.services.orchestrator import assign_task, create_task, prepare_task


def _settings(base: Settings) -> Settings:
    cfg = Settings(
        root=base.root,
        state_dir=base.state_dir,
        db_path=base.db_path,
        runtime="model",
        model_base_url="https://model.test/v1",
        model_name="unit-model",
        model_api_key="test-key",
        model_temperature=0,
        agent_timeout_ms=5000,
    )
    cfg.ensure_dirs()
    return cfg


def _developer(session, project_id: str) -> Agent:
    return session.scalar(
        select(Agent).where(
            Agent.project_id == project_id, Agent.role == AgentRole.DEVELOPER.value
        )
    )


def test_factory_selects_model_runtime(settings: Settings):
    runtime = get_runtime(_settings(settings), allow_fake=True)
    assert isinstance(runtime, ModelRuntime)
    assert runtime.auto_collect is True
    runtime.close()


def test_model_runtime_executes_and_collects_task(session, settings: Settings, project):
    cfg = _settings(settings)
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content)
        result = {
            "type": "TASK_COMPLETED",
            "task_id": "WRONG-TASK",
            "what_was_asked": "Test the in-app model runtime",
            "what_was_completed": "Analyzed the packet and produced this report",
            "files_changed": [],
            "validation_performed": ["checked acceptance criteria against packet"],
            "remaining_issues": [],
            "decision_needed": {"type": "none", "detail": ""},
            "artifact_refs": [],
        }
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(result)}}]},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    runtime = ModelRuntime(cfg, client=client)
    task = create_task(
        session,
        project_id=project.id,
        title="Model task",
        description="Explain what should be done",
        acceptance_criteria=["Report is structured"],
    )
    prepare_task(session, task.id)

    run = assign_task(
        session,
        task_id=task.id,
        agent_id=_developer(session, project.id).id,
        runtime=runtime,
        settings=cfg,
    )

    assert captured["url"] == "https://model.test/v1/chat/completions"
    assert captured["auth"] == "Bearer test-key"
    assert (captured["body"] or {}).get("model") == "unit-model"
    assert Path(run.result_ref).exists()
    stored = json.loads(Path(run.result_ref).read_text(encoding="utf-8"))
    assert stored["task_id"] == task.id
    assert task.status == TaskStatus.REVIEW.value
    assert run.status == "review"
