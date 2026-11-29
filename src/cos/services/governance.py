from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from cos.db.base import utcnow
from cos.db.models import Agent, Approval, PermissionRule
from cos.domain.enums import ApprovalStatus, MessageType, RiskLevel
from cos.services.event_bus import emit
from cos.services.ids import next_id


DEFAULT_RULES: list[tuple[str, str, RiskLevel, bool]] = [
    ("agent.task.execute", "Execute an approved development task", RiskLevel.LOW, False),
    ("task.review", "Review and accept a task result", RiskLevel.LOW, False),
    ("deploy.production", "Deploy to production", RiskLevel.CRITICAL, True),
    ("external.communication", "Send an external communication", RiskLevel.HIGH, True),
    ("purchase", "Make a purchase or financial commitment", RiskLevel.HIGH, True),
    ("data.delete", "Delete important data", RiskLevel.CRITICAL, True),
    ("security.infrastructure", "Modify security-sensitive infrastructure", RiskLevel.CRITICAL, True),
    ("irreversible", "Take an irreversible action", RiskLevel.HIGH, True),
    ("scope.expand", "Expand project scope significantly", RiskLevel.MEDIUM, True),
    ("budget.exceed", "Exceed a configured execution budget", RiskLevel.HIGH, True),
    ("tool.read_file", "Read a file inside the registered project", RiskLevel.LOW, False),
    ("tool.list_files", "List files inside the registered project", RiskLevel.LOW, False),
    ("tool.write_file", "Write or replace a file in the project", RiskLevel.MEDIUM, True),
    ("tool.replace_text", "Patch text in a project file", RiskLevel.MEDIUM, True),
    ("tool.run_command", "Run an allowlisted project command", RiskLevel.HIGH, True),
]


class GovernanceError(RuntimeError):
    pass


@dataclass(frozen=True)
class Authorization:
    allowed: bool
    action: str
    approval_id: str | None = None
    risk: RiskLevel = RiskLevel.LOW


def seed_rules(session: Session) -> None:
    existing = {
        row.action_pattern
        for row in session.scalars(select(PermissionRule)).all()
    }
    for pattern, description, risk, requires_approval in DEFAULT_RULES:
        if pattern not in existing:
            session.add(
                PermissionRule(
                    id=next_id(session, "RULE"),
                    action_pattern=pattern,
                    description=description,
                    risk=risk.value,
                    requires_approval=requires_approval,
                    scope="global",
                )
            )
    session.flush()


def _matching_rule(session: Session, action: str) -> PermissionRule | None:
    rules = session.scalars(select(PermissionRule)).all()
    candidates: list[PermissionRule] = []
    for rule in rules:
        pattern = rule.action_pattern
        if pattern == action:
            candidates.append(rule)
        elif pattern.endswith(".*") and action.startswith(pattern[:-1]):
            candidates.append(rule)
    if not candidates:
        return None
    # Exact match wins, then the longest prefix pattern.
    return max(candidates, key=lambda r: (r.action_pattern == action, len(r.action_pattern)))


def authorize(
    session: Session,
    action: str,
    *,
    actor: str,
    project_id: str | None = None,
    subject_type: str = "action",
    subject_id: str = "-",
    rationale: str | None = None,
) -> Authorization:
    """Check policy. High-risk actions create a pending approval and are not allowed."""
    seed_rules(session)
    rule = _matching_rule(session, action)
    if rule is None or not rule.requires_approval:
        return Authorization(allowed=True, action=action)

    approval = Approval(
        id=next_id(session, "APPROVAL"),
        subject_type=subject_type,
        subject_id=subject_id,
        action=action,
        risk=rule.risk,
        rationale=rationale or f"{action} requires human approval",
        status=ApprovalStatus.PENDING.value,
        requested_by=actor,
        requested_at=utcnow(),
    )
    session.add(approval)
    session.flush()
    emit(
        session,
        MessageType.APPROVAL_REQUIRED.value,
        aggregate_type="approval",
        aggregate_id=approval.id,
        project_id=project_id,
        actor=actor,
        payload={"action": action, "risk": rule.risk},
    )
    return Authorization(
        allowed=False,
        action=action,
        approval_id=approval.id,
        risk=RiskLevel(rule.risk),
    )


def decide_approval(
    session: Session,
    approval_id: str,
    *,
    decision: str,
    decided_by: str,
) -> Approval:
    if decision not in {"granted", "rejected"}:
        raise GovernanceError("decision must be 'granted' or 'rejected'")
    agent_names = set(session.scalars(select(Agent.name)).all())
    if not decided_by or decided_by in agent_names:
        raise GovernanceError("an approval must be decided by a human principal")
    approval = session.get(Approval, approval_id)
    if approval is None:
        raise GovernanceError(f"approval {approval_id} not found")
    if approval.status != ApprovalStatus.PENDING.value:
        raise GovernanceError(f"approval {approval_id} is already {approval.status}")
    if decided_by == approval.requested_by:
        raise GovernanceError("the requester cannot decide their own approval")

    approval.decision = decision
    approval.status = decision
    approval.decided_by = decided_by
    approval.decided_at = utcnow()
    session.flush()
    emit(
        session,
        (
            MessageType.APPROVAL_GRANTED.value
            if decision == "granted"
            else MessageType.APPROVAL_REJECTED.value
        ),
        aggregate_type="approval",
        aggregate_id=approval.id,
        project_id=None,
        actor=decided_by,
        payload={"action": approval.action, "decision": decision},
    )
    return approval


def request_approval(
    session: Session,
    *,
    action: str,
    rationale: str,
    actor: str,
    project_id: str | None = None,
    subject_type: str = "action",
    subject_id: str = "-",
    risk: RiskLevel | None = None,
    evidence_ref: str | None = None,
    expires_at: datetime | None = None,
) -> Approval:
    """Explicitly request a human decision for an action the caller wants to take."""
    seed_rules(session)
    rule = _matching_rule(session, action)
    resolved_risk = risk or (RiskLevel(rule.risk) if rule else RiskLevel.HIGH)
    approval = Approval(
        id=next_id(session, "APPROVAL"),
        subject_type=subject_type,
        subject_id=subject_id,
        action=action,
        risk=resolved_risk.value,
        rationale=rationale,
        status=ApprovalStatus.PENDING.value,
        requested_by=actor,
        requested_at=utcnow(),
        expires_at=expires_at,
        evidence_ref=evidence_ref,
    )
    session.add(approval)
    session.flush()
    emit(
        session,
        MessageType.APPROVAL_REQUIRED.value,
        aggregate_type="approval",
        aggregate_id=approval.id,
        project_id=project_id,
        actor=actor,
        payload={"action": action, "risk": resolved_risk.value, "rationale": rationale},
    )
    return approval


def expire_approvals(session: Session) -> list[Approval]:
    """Mark timed-out pending approvals as expired."""
    now = utcnow()
    pending = session.scalars(
        select(Approval).where(Approval.status == ApprovalStatus.PENDING.value)
    ).all()
    expired: list[Approval] = []
    for approval in pending:
        if approval.expires_at is not None and approval.expires_at < now:
            approval.status = ApprovalStatus.EXPIRED.value
            expired.append(approval)
            emit(
                session,
                "APPROVAL_EXPIRED",
                aggregate_type="approval",
                aggregate_id=approval.id,
                actor="core",
                payload={"action": approval.action},
            )
    if expired:
        session.flush()
    return expired
