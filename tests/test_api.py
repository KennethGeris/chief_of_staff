from fastapi.testclient import TestClient
from sqlalchemy import select

import cos.main as main
from cos.main import app, get_session
from cos.services.orchestrator import create_task


def test_real_get_session_dependency(tmp_path, monkeypatch) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("COS_ROOT", str(tmp_path))
    monkeypatch.setenv("COS_STATE_DIR", str(state))
    monkeypatch.setenv("COS_DB_PATH", str(state / "cos.db"))
    main._session_factory.cache_clear()

    generator = main.get_session()
    try:
        session = next(generator)
        assert session.execute(select(1)).scalar_one() == 1
    finally:
        generator.close()
        main._session_factory.cache_clear()


def test_health_and_project_listing(session, project):
    def override():
        yield session

    app.dependency_overrides[get_session] = override
    try:
        client = TestClient(app)
        assert client.get("/health").json()["status"] == "ok"
        projects = client.get("/projects").json()
        assert [p["id"] for p in projects] == [project.id]
        created = client.post(
            "/tasks",
            json={
                "project_id": project.id,
                "title": "API task",
                "acceptance_criteria": ["done"],
            },
        )
        assert created.status_code == 201
        assert created.json()["status"] == "ready"
        assert any(t["title"] == "API task" for t in client.get("/tasks").json())
    finally:
        app.dependency_overrides.clear()


def test_api_approval_endpoint(session, project):
    def override():
        yield session

    from cos.services.governance import authorize

    auth = authorize(session, "external.communication", actor="cos")
    session.flush()

    app.dependency_overrides[get_session] = override
    try:
        client = TestClient(app)
        assert any(a["id"] == auth.approval_id for a in client.get("/approvals").json())
        response = client.post(
            f"/approvals/{auth.approval_id}/decide",
            json={"decision": "rejected", "decided_by": "you"},
        )
        assert response.status_code == 200
        assert response.json()["status"] == "rejected"
    finally:
        app.dependency_overrides.clear()
