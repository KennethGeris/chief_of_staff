from __future__ import annotations

from fastapi.testclient import TestClient

from cos.domain.enums import TaskStatus
from cos.main import app, get_session
from cos.services.orchestrator import create_task, transition_task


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
