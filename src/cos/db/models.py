"""SQLAlchemy models. SQLite now; portable enough for a later PostgreSQL migration."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from cos.db.base import Entity


class IdCounter(Entity):
    __tablename__ = "id_counter"

    # Entity.id is the counter key (e.g. "TASK"); value is the last issued number.
    value: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class Portfolio(Entity):
    __tablename__ = "portfolio"

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    owner: Mapped[str | None] = mapped_column(String(100), nullable=True)
    settings: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class Objective(Entity):
    __tablename__ = "objective"

    portfolio_id: Mapped[str] = mapped_column(
        ForeignKey("portfolio.id", ondelete="RESTRICT"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    success_criteria: Mapped[list | None] = mapped_column(JSON, nullable=True)
    priority: Mapped[str] = mapped_column(String(20), default="medium", nullable=False)
    target_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="active", nullable=False)


class Project(Entity):
    __tablename__ = "project"

    portfolio_id: Mapped[str | None] = mapped_column(
        ForeignKey("portfolio.id", ondelete="SET NULL"), nullable=True
    )
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    owner: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="planned", nullable=False)
    cwd: Mapped[str] = mapped_column(String(500), nullable=False)
    workspace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    manager_agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    budget_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    notes: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class ProjectDependency(Entity):
    __tablename__ = "project_dependency"
    __table_args__ = (
        UniqueConstraint("project_id", "depends_on_project_id", name="uq_project_dep"),
    )

    project_id: Mapped[str] = mapped_column(
        ForeignKey("project.id", ondelete="RESTRICT"), nullable=False
    )
    depends_on_project_id: Mapped[str] = mapped_column(
        ForeignKey("project.id", ondelete="RESTRICT"), nullable=False
    )
    type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class Milestone(Entity):
    __tablename__ = "milestone"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("project.id", ondelete="RESTRICT"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    criteria: Mapped[list | None] = mapped_column(JSON, nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="planned", nullable=False)


class Agent(Entity):
    __tablename__ = "agent"

    name: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    role: Mapped[str] = mapped_column(String(30), nullable=False)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    scope: Mapped[str] = mapped_column(String(20), nullable=False)
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("project.id", ondelete="SET NULL"), nullable=True
    )
    herdr_pane_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    herdr_agent_name: Mapped[str | None] = mapped_column(String(32), nullable=True)
    herdr_session_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    permissions: Mapped[list | None] = mapped_column(JSON, nullable=True)
    max_concurrent: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="unknown", nullable=False)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class AgentCapability(Entity):
    __tablename__ = "agent_capability"

    agent_id: Mapped[str] = mapped_column(
        ForeignKey("agent.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    level: Mapped[str | None] = mapped_column(String(30), nullable=True)
    capability_metadata: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class AgentAssignment(Entity):
    __tablename__ = "agent_assignment"

    task_id: Mapped[str] = mapped_column(
        ForeignKey("task.id", ondelete="RESTRICT"), nullable=False
    )
    agent_id: Mapped[str] = mapped_column(
        ForeignKey("agent.id", ondelete="RESTRICT"), nullable=False
    )
    role_in_task: Mapped[str | None] = mapped_column(String(30), nullable=True)
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    released_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    context_snapshot_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)


class Task(Entity):
    __tablename__ = "task"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("project.id", ondelete="RESTRICT"), nullable=False
    )
    parent_task_id: Mapped[str | None] = mapped_column(
        ForeignKey("task.id", ondelete="SET NULL"), nullable=True
    )
    objective_id: Mapped[str | None] = mapped_column(
        ForeignKey("objective.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    expected_outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
    acceptance_criteria: Mapped[list | None] = mapped_column(JSON, nullable=True)
    priority: Mapped[str] = mapped_column(String(20), default="medium", nullable=False)
    required_role: Mapped[str | None] = mapped_column(String(30), nullable=True)
    isolation: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="inbox", nullable=False)
    assigned_agent_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent.id", ondelete="SET NULL"), nullable=True
    )
    requires_approval: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    permissions: Mapped[list | None] = mapped_column(JSON, nullable=True)
    deliverables: Mapped[list | None] = mapped_column(JSON, nullable=True)
    validation: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    budget_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[str] = mapped_column(String(100), default="you", nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class TaskDependency(Entity):
    __tablename__ = "task_dependency"
    __table_args__ = (
        UniqueConstraint("task_id", "depends_on_task_id", name="uq_task_dep"),
    )

    task_id: Mapped[str] = mapped_column(
        ForeignKey("task.id", ondelete="RESTRICT"), nullable=False
    )
    depends_on_task_id: Mapped[str] = mapped_column(
        ForeignKey("task.id", ondelete="RESTRICT"), nullable=False
    )
    type: Mapped[str | None] = mapped_column(String(40), nullable=True)


class TaskRun(Entity):
    __tablename__ = "task_run"

    task_id: Mapped[str] = mapped_column(
        ForeignKey("task.id", ondelete="RESTRICT"), nullable=False
    )
    agent_id: Mapped[str] = mapped_column(
        ForeignKey("agent.id", ondelete="RESTRICT"), nullable=False
    )
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="assigned", nullable=False)
    herdr_pane_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    herdr_agent_name: Mapped[str | None] = mapped_column(String(32), nullable=True)
    herdr_session_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    prompt_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)
    result_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    metrics: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class AgentMessage(Entity):
    __tablename__ = "agent_message"

    task_id: Mapped[str | None] = mapped_column(
        ForeignKey("task.id", ondelete="SET NULL"), nullable=True
    )
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("task_run.id", ondelete="SET NULL"), nullable=True
    )
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("project.id", ondelete="SET NULL"), nullable=True
    )
    type: Mapped[str] = mapped_column(String(40), nullable=False)
    direction: Mapped[str] = mapped_column(String(20), nullable=False)
    sender: Mapped[str] = mapped_column(String(64), nullable=False)
    recipient: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Approval(Entity):
    __tablename__ = "approval"

    subject_type: Mapped[str] = mapped_column(String(40), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    risk: Mapped[str] = mapped_column(String(20), nullable=False)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    requested_by: Mapped[str] = mapped_column(String(100), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    decision: Mapped[str | None] = mapped_column(String(20), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    evidence_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)


class Event(Entity):
    __tablename__ = "event"

    sequence: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    event_type: Mapped[str] = mapped_column(String(50), nullable=False)
    aggregate_type: Mapped[str] = mapped_column(String(40), nullable=False)
    aggregate_id: Mapped[str] = mapped_column(String(64), nullable=False)
    project_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actor: Mapped[str] = mapped_column(String(100), default="system", nullable=False)
    source: Mapped[str] = mapped_column(String(50), default="core", nullable=False)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class Artifact(Entity):
    __tablename__ = "artifact"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("project.id", ondelete="RESTRICT"), nullable=False
    )
    task_id: Mapped[str | None] = mapped_column(
        ForeignKey("task.id", ondelete="SET NULL"), nullable=True
    )
    path: Mapped[str] = mapped_column(String(500), nullable=False)
    kind: Mapped[str | None] = mapped_column(String(40), nullable=True)
    checksum: Mapped[str | None] = mapped_column(String(128), nullable=True)


class MemoryEntry(Entity):
    __tablename__ = "memory_entry"

    scope: Mapped[str] = mapped_column(String(20), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(64), nullable=False)
    key: Mapped[str] = mapped_column(String(200), nullable=False)
    content_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags: Mapped[list | None] = mapped_column(JSON, nullable=True)


class ExecutionBudget(Entity):
    __tablename__ = "execution_budget"

    scope_type: Mapped[str] = mapped_column(String(30), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(64), nullable=False)
    max_runs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    spent_runs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    spent_minutes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    spent_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    period: Mapped[str | None] = mapped_column(String(30), nullable=True)
    reset_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class PermissionRule(Entity):
    __tablename__ = "permission_rule"

    action_pattern: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    risk: Mapped[str] = mapped_column(String(20), default="medium", nullable=False)
    requires_approval: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    scope: Mapped[str] = mapped_column(String(20), default="global", nullable=False)
