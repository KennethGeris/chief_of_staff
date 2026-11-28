from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class DecisionNeeded(BaseModel):
    type: Literal["none", "agent", "human"] = "none"
    detail: str = ""


class TaskResult(BaseModel):
    """The mandatory six-part report an agent must produce for a completed task."""

    type: Literal["TASK_COMPLETED"] = "TASK_COMPLETED"
    task_id: str
    what_was_asked: str = Field(min_length=1)
    what_was_completed: str = Field(min_length=1)
    files_changed: list[str] = Field(default_factory=list)
    validation_performed: list[str] = Field(min_length=1)
    remaining_issues: list[str] = Field(default_factory=list)
    decision_needed: DecisionNeeded = Field(default_factory=DecisionNeeded)
    artifact_refs: list[str] = Field(default_factory=list)


class TaskProgress(BaseModel):
    type: Literal["TASK_PROGRESS"] = "TASK_PROGRESS"
    task_id: str
    current_step: str
    completed_so_far: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    eta_minutes: int | None = None
