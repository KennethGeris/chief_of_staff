from __future__ import annotations

import json

from fastapi.testclient import TestClient
from sqlalchemy import select

from cos.db.models import Agent
from cos.domain.enums import AgentRole, TaskStatus
from cos.main import app, get_session
from cos.runtime.fake import FakeRuntime
from cos.services.governance import request_approval
from cos.services.orchestrator import (
    assign_task,
    collect_result,
    create_task,
    prepare_task,
    transition_task,
)


def _client(session):
    def override():
        yield session

    app.dependency_overrides[get_session] = override
    return TestClient(app)


def _clear():
    app.dependency_overrides.clear()


def test_dashboard_and_state(session, project):
    client = _client(session)
    try:
        html = client.get("/ui")
        assert html.status_code == 200
        assert project.slug in html.text
        assert "Task board" in html.text
        state = client.get("/state").json()
        assert [p["id"] for p in state["projects"]] == [project.id]
        assert any(agent["role"] == "pm" for agent in state["agents"])
    finally:
        _clear()


def test_dashboard_hides_resume_while_approval_pending(session, project):
    task = create_task(session, project_id=project.id, title="Needs a decision")
    prepare_task(session, task.id)
    transition_task(session, task.id, TaskStatus.ASSIGNED)
    transition_task(session, task.id, TaskStatus.RUNNING)
    transition_task(session, task.id, TaskStatus.APPROVAL_REQUIRED)
    request_approval(
        session,
        action="tool.write_file",
        rationale="write notes.txt",
        actor="developer",
        project_id=project.id,
        subject_type="task",
        subject_id=task.id,
    )
    client = _client(session)
    try:
        html = client.get("/ui", params={"project": project.id})
        assert html.status_code == 200
        assert "Decide approval below" in html.text
        assert f'/tasks/{task.id}/resume' not in html.text
    finally:
        _clear()


def test_events_endpoint(session, project):
    client = _client(session)
    try:
        events = client.get("/events").json()
        assert any(event["type"] == "PROJECT_REGISTERED" for event in events)
    finally:
        _clear()


def test_pm_cycle_endpoint(session, project):
    create_task(
        session,
        project_id=project.id,
        title="API planned",
        description="Subtasks:\n- Draft\n- Ship",
    )
    client = _client(session)
    try:
        response = client.post(
            "/pm/cycle", json={"project_id": project.id, "schedule": False}
        )
        assert response.status_code == 200, response.text
        assert response.json()["planned"] == 1
        tasks = client.get("/tasks", params={"project_id": project.id}).json()
        assert any(task["title"] == "Draft" for task in tasks)
    finally:
        _clear()


def test_memory_endpoint(session, project):
    client = _client(session)
    try:
        created = client.post(
            "/memory",
            json={
                "scope": "project",
                "scope_id": project.id,
                "key": "api-note",
                "text": "remember me",
            },
        )
        assert created.status_code == 201, created.text
        rows = client.get(
            "/memory", params={"scope": "project", "scope_id": project.id}
        ).json()
        assert any(row["content"] == "remember me" for row in rows)
    finally:
        _clear()


def test_budget_endpoints(session, project):
    client = _client(session)
    try:
        created = client.post(
            "/budgets",
            json={
                "scope_type": "project",
                "scope_id": project.id,
                "max_runs": 2,
            },
        )
        assert created.status_code == 201, created.text
        budgets = client.get("/budgets").json()
        assert any(b["max_runs"] == 2 for b in budgets)
    finally:
        _clear()


def test_approval_request_endpoint(session, project):
    client = _client(session)
    try:
        created = client.post(
            "/approvals/request",
            json={
                "action": "deploy.production",
                "rationale": "release",
                "actor": "dev-platoric",
            },
        )
        assert created.status_code == 201, created.text
        approval_id = created.json()["id"]
        assert any(a["id"] == approval_id for a in client.get("/approvals").json())
        decided = client.post(
            f"/approvals/{approval_id}/decide",
            json={"decision": "granted", "decided_by": "you"},
        )
        assert decided.status_code == 200
        assert decided.json()["status"] == "granted"
    finally:
        _clear()


def test_project_console_navigation(session, project):
    client = _client(session)
    try:
        overview = client.get("/ui")
        assert overview.status_code == 200
        assert f'href="/ui?project={project.id}"' in overview.text
        assert "How orchestration works" in overview.text
        assert "Add project" in overview.text

        detail = client.get("/ui", params={"project": project.id})
        assert detail.status_code == 200
        assert project.name in detail.text
        assert "Orchestrate" in detail.text
        assert "Task board" in detail.text
        assert 'data-url="/tasks"' in detail.text
        assert "Schedule ready" in detail.text
        assert "Run PM cycle" not in detail.text
        assert "Create task → Schedule → Review → Done" in detail.text
        assert "sessionStorage" in detail.text
    finally:
        _clear()


def test_project_registration_endpoint(session, tmp_path):
    target = tmp_path / "new-pilot"
    target.mkdir()
    client = _client(session)
    try:
        created = client.post(
            "/projects",
            json={"name": "New Pilot", "cwd": str(target), "max_runs": 5},
        )
        assert created.status_code == 201, created.text
        assert created.json()["slug"] == "new-pilot"
        duplicate = client.post(
            "/projects", json={"name": "New Pilot", "cwd": str(target)}
        )
        assert duplicate.status_code == 400
    finally:
        _clear()


def test_transition_endpoint_rejects_invalid_transition(session, project):
    create_task(session, project_id=project.id, title="No skip")
    client = _client(session)
    try:
        task = client.get("/tasks").json()[0]
        response = client.post(
            f"/tasks/{task['id']}/transition", json={"status": "running"}
        )
        assert response.status_code == 400
    finally:
        _clear()


def test_task_created_ready_from_dashboard(session, project):
    client = _client(session)
    try:
        created = client.post(
            "/tasks", json={"project_id": project.id, "title": "Console task"}
        )
        assert created.status_code == 201, created.text
        assert created.json()["status"] == "ready"
        tasks = client.get("/tasks", params={"project_id": project.id}).json()
        assert tasks[0]["status"] == "ready"
    finally:
        _clear()


def test_prepare_endpoint_moves_planned_to_ready(session, project):
    task = create_task(session, project_id=project.id, title="Legacy planned")
    transition_task(session, task.id, TaskStatus.PLANNED, actor="tester")
    client = _client(session)
    try:
        response = client.post(f"/tasks/{task.id}/prepare")
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "ready"
    finally:
        _clear()


def test_selfcheck_endpoint(session, settings, monkeypatch):
    monkeypatch.setattr("cos.main.Settings", lambda: settings)
    client = _client(session)
    try:
        response = client.get("/selfcheck")
        assert response.status_code == 200, response.text
        assert response.json()["schema"] == "selfcheck.v1"
        assert response.json()["ok"] is True
    finally:
        _clear()


def test_background_schedule_endpoint_returns_job(
    session, settings, project, monkeypatch
):
    submitted: dict = {}

    def fake_submit(kind, runner, **kwargs):
        submitted.update(kind=kind, runner=runner, **kwargs)
        return {"id": "JOB-TEST", "status": "queued", "kind": kind}

    monkeypatch.setattr("cos.main.Settings", lambda: settings)
    monkeypatch.setattr("cos.main.job_manager.submit", fake_submit)
    client = _client(session)
    try:
        response = client.post(
            "/schedule",
            json={"project_id": project.id, "max_tasks": 2, "background": True},
        )
        assert response.status_code == 200, response.text
        assert response.json()["id"] == "JOB-TEST"
        assert submitted["kind"] == "schedule"
        assert submitted["project_id"] == project.id
        jobs = client.get("/jobs").json()
        assert isinstance(jobs, list)
    finally:
        _clear()


def test_job_status_endpoint(monkeypatch):
    monkeypatch.setattr(
        "cos.main.job_manager.get",
        lambda job_id: (
            {"id": job_id, "status": "succeeded", "result": {}}
            if job_id == "JOB-1"
            else None
        ),
    )
    client = TestClient(app)
    assert client.get("/jobs/JOB-1").json()["status"] == "succeeded"
    assert client.get("/jobs/missing").status_code == 404


def test_review_endpoint_records_evaluation(session, settings, project, monkeypatch):
    monkeypatch.setattr("cos.main.Settings", lambda: settings)
    task = create_task(
        session,
        project_id=project.id,
        title="API review",
        acceptance_criteria=["Result is structured"],
    )
    prepare_task(session, task.id)
    agent = session.scalar(
        select(Agent).where(
            Agent.project_id == project.id, Agent.role == AgentRole.DEVELOPER.value
        )
    )
    run = assign_task(
        session,
        task_id=task.id,
        agent_id=agent.id,
        runtime=FakeRuntime(),
        settings=settings,
    )
    (settings.results_dir / f"{run.id}.json").write_text(
        json.dumps(
            {
                "type": "TASK_COMPLETED",
                "task_id": task.id,
                "what_was_asked": "Result is structured",
                "what_was_completed": "Result is structured",
                "files_changed": [],
                "validation_performed": ["checked schema"],
                "remaining_issues": [],
                "decision_needed": {"type": "none", "detail": ""},
                "artifact_refs": [],
            }
        ),
        encoding="utf-8",
    )
    collect_result(session, task_id=task.id, settings=settings)

    client = _client(session)
    try:
        response = client.post(
            f"/tasks/{task.id}/review",
            json={"approve": True, "note": "private@example.com"},
        )
        assert response.status_code == 200, response.text
        evaluation = response.json()["evaluation"]
        assert evaluation["score"] >= 90
        assert "private@example.com" not in json.dumps(evaluation)
        by_task = client.get("/evaluation", params={"task_id": task.id})
        assert by_task.status_code == 200
        assert by_task.json()["task_id"] == task.id
        summary = client.get("/evaluation", params={"project_id": project.id}).json()
        assert summary["evaluations"] == 1
        page = client.get("/ui", params={"project": project.id})
        assert page.status_code == 200
        assert "Evaluation" in page.text
    finally:
        _clear()
