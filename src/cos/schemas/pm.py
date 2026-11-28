from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class PlanItem(BaseModel):
    title: str = Field(min_length=1)
    description: str | None = None
    expected_outcome: str | None = None
    acceptance_criteria: list[str] = Field(default_factory=list)
    priority: str = "medium"
    required_role: str | None = None


class PlanDependency(BaseModel):
    child_title: str
    depends_on_title: str


class PMPlan(BaseModel):
    """A PM agent's structured decomposition of one parent task."""

    type: Literal["PM_PLAN"] = "PM_PLAN"
    task_id: str
    subtasks: list[PlanItem] = Field(default_factory=list)
    dependencies: list[PlanDependency] = Field(default_factory=list)
    notes: str = ""


class PMPlanRequest(BaseModel):
    type: Literal["PM_PLAN_REQUEST"] = "PM_PLAN_REQUEST"
    task_id: str
    project_id: str
    title: str
    description: str
    expected_outcome: str
    acceptance_criteria: list[str]
    context_packet: str
    plan_path: str
    memory: list[dict] = Field(default_factory=list)
