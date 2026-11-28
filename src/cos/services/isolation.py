from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from cos.config import Settings
from cos.db.models import Project, Task


@dataclass(frozen=True)
class IsolationPlan:
    mode: str
    commands: list[str]
    env: dict[str, str]
    note: str

    def as_dict(self) -> dict:
        return {
            "mode": self.mode,
            "commands": self.commands,
            "env": self.env,
            "note": self.note,
        }


def plan_isolation(session: Session, task: Task, settings: Settings) -> IsolationPlan:
    """Produce a least-privilege execution plan. Herdr is not a sandbox."""
    project = session.get(Project, task.project_id)
    root = str(Path(project.cwd).resolve()) if project else str(settings.root)
    requested = dict(task.isolation or {})
    env = {"COS_TASK_ID": task.id, "COS_PROJECT_ID": task.project_id}

    if requested.get("docker_image"):
        image = requested["docker_image"]
        return IsolationPlan(
            mode="container",
            commands=[f"docker run --rm -v {root}:/work -w /work {image}"],
            env=env,
            note="Container is a best-effort boundary; review mounts and privileges.",
        )

    high_risk = (
        task.priority in {"high", "critical"}
        or task.requires_approval
        or requested.get("worktree") is True
    )
    if high_risk and project is not None:
        return IsolationPlan(
            mode="worktree",
            commands=[
                f"herdr worktree create --cwd {root} --branch cos/{task.id} --no-focus"
            ],
            env=env,
            note="Use an isolated Git worktree; no production credentials in pane env.",
        )

    return IsolationPlan(
        mode="workspace",
        commands=[],
        env=env,
        note="Run in the project workspace with project-scoped permissions only.",
    )
