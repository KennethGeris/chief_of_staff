from cos.services.governance import authorize
from cos.services.orchestrator import block_task, create_task, daily_brief, prepare_task


def test_daily_brief_includes_approvals_blockers_and_counts(session, settings, project):
    task = create_task(session, project_id=project.id, title="Needs a decision")
    prepare_task(session, task.id)
    block_task(session, task_id=task.id, reason="needs input")
    auth = authorize(
        session,
        "deploy.production",
        actor="cos",
        subject_type="task",
        subject_id=task.id,
    )

    path, text = daily_brief(session, settings=settings)
    assert path.exists()
    assert "## Portfolio health" in text
    assert task.id in text
    assert auth.approval_id in text
    assert "## Pending approvals" in text
