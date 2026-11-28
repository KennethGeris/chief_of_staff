from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from cos.db.models import Agent, Project
from cos.domain.enums import AgentRole, AgentScope, AgentStatus
from cos.services.event_bus import emit
from cos.services.ids import next_id

# role -> short name prefix used in Herdr agent names
SPECIALIST_PREFIXES: tuple[tuple[AgentRole, str], ...] = (
    (AgentRole.DEVELOPER, "dev"),
    (AgentRole.ARCHITECT, "arch"),
    (AgentRole.RESEARCHER, "research"),
    (AgentRole.REVIEWER, "reviewer"),
    (AgentRole.QA, "qa"),
    (AgentRole.ANALYST, "analyst"),
    (AgentRole.WRITER, "writer"),
    (AgentRole.AUTOMATION, "automation"),
)


def slugify(value: str, *, max_len: int = 18) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return (slug[:max_len].rstrip("-") or "project")


def agent_name(prefix: str, project_slug: str) -> str:
    """Herdr agent names match [a-z][a-z0-9_-]{0,31}."""
    name = f"{prefix}-{slugify(project_slug)}"
    return name[:32].rstrip("-")


def _find_or_create(
    session: Session,
    *,
    name: str,
    role: AgentRole,
    kind: str,
    scope: AgentScope,
    project_id: str | None,
    permissions: list[str],
) -> Agent:
    agent = session.scalar(select(Agent).where(Agent.name == name))
    if agent is not None:
        return agent
    agent = Agent(
        id=next_id(session, "AGENT"),
        name=name,
        role=role.value,
        kind=kind,
        scope=scope.value,
        project_id=project_id,
        permissions=permissions,
        status=AgentStatus.UNKNOWN.value,
    )
    session.add(agent)
    session.flush()
    emit(
        session,
        "AGENT_REGISTERED",
        aggregate_type="agent",
        aggregate_id=agent.id,
        project_id=project_id,
        actor="core",
        payload={"name": name, "role": role.value, "kind": kind},
    )
    return agent


def seed_global_agent(session: Session, *, kind: str = "opencode") -> Agent:
    return _find_or_create(
        session,
        name="cos",
        role=AgentRole.COS,
        kind=kind,
        scope=AgentScope.GLOBAL,
        project_id=None,
        permissions=["read:portfolio", "delegate", "approve.request"],
    )


def seed_agents_for_project(
    session: Session, project: Project, *, kind: str = "opencode"
) -> list[Agent]:
    """Create a persistent PM and per-project specialist instances."""
    scope_prefix = f"read:{project.id}"
    write_prefix = f"write:{project.id}"
    project_permissions = [scope_prefix, write_prefix]

    pm = _find_or_create(
        session,
        name=agent_name("pm", project.slug),
        role=AgentRole.PM,
        kind=kind,
        scope=AgentScope.PROJECT,
        project_id=project.id,
        permissions=project_permissions + ["delegate"],
    )
    if project.manager_agent_id is None:
        project.manager_agent_id = pm.id
        session.flush()

    agents = [pm]
    for role, prefix in SPECIALIST_PREFIXES:
        agents.append(
            _find_or_create(
                session,
                name=agent_name(prefix, project.slug),
                role=role,
                kind=kind,
                scope=AgentScope.PROJECT,
                project_id=project.id,
                permissions=project_permissions,
            )
        )
    return agents
