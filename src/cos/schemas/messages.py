from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class TaskAssignmentPayload(BaseModel):
    objective: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    priority: str = "medium"
    context_packet: str
    result_path: str
    result_schema: str = "task_result.v1"
    permissions: list[str] = Field(default_factory=list)
    budget: dict = Field(default_factory=dict)
    requires_approval: bool = False


class MessageEnvelope(BaseModel):
    protocol_version: Literal["1.0"] = "1.0"
    message_id: str
    type: Literal[
        "TASK_ASSIGNMENT",
        "TASK_CREATED",
        "TASK_STARTED",
        "TASK_PROGRESS",
        "TASK_BLOCKED",
        "TASK_COMPLETED",
        "TASK_FAILED",
        "REVIEW_REQUESTED",
        "REVIEW_RESULT",
        "APPROVAL_REQUIRED",
        "APPROVAL_GRANTED",
        "APPROVAL_REJECTED",
        "AGENT_HEARTBEAT",
        "AGENT_CANCELLED",
        "PM_PLAN_REQUEST",
    ]
    correlation_id: str
    task_id: str
    run_id: str
    project_id: str
    sender: dict[str, str]
    recipient: dict[str, str]
    created_at: str
    payload: dict
