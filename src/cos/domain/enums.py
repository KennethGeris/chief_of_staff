from enum import StrEnum


class ProjectStatus(StrEnum):
    PLANNED = "planned"
    ACTIVE = "active"
    ON_HOLD = "on_hold"
    AT_RISK = "at_risk"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class TaskStatus(StrEnum):
    INBOX = "inbox"
    PLANNED = "planned"
    READY = "ready"
    ASSIGNED = "assigned"
    RUNNING = "running"
    REVIEW = "review"
    COMPLETED = "completed"
    BLOCKED = "blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"
    APPROVAL_REQUIRED = "approval_required"


class AgentRole(StrEnum):
    COS = "cos"
    PM = "pm"
    DEVELOPER = "developer"
    ARCHITECT = "architect"
    RESEARCHER = "researcher"
    REVIEWER = "reviewer"
    QA = "qa"
    ANALYST = "analyst"
    WRITER = "writer"
    AUTOMATION = "automation"


class AgentScope(StrEnum):
    GLOBAL = "global"
    PROJECT = "project"
    SHARED = "shared"


class AgentStatus(StrEnum):
    UNKNOWN = "unknown"
    IDLE = "idle"
    WORKING = "working"
    BLOCKED = "blocked"
    DONE = "done"


class MessageType(StrEnum):
    TASK_CREATED = "TASK_CREATED"
    TASK_ASSIGNED = "TASK_ASSIGNED"
    TASK_STARTED = "TASK_STARTED"
    TASK_PROGRESS = "TASK_PROGRESS"
    TASK_BLOCKED = "TASK_BLOCKED"
    TASK_COMPLETED = "TASK_COMPLETED"
    TASK_FAILED = "TASK_FAILED"
    REVIEW_REQUESTED = "REVIEW_REQUESTED"
    REVIEW_RESULT = "REVIEW_RESULT"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    APPROVAL_GRANTED = "APPROVAL_GRANTED"
    APPROVAL_REJECTED = "APPROVAL_REJECTED"
    AGENT_HEARTBEAT = "AGENT_HEARTBEAT"
    AGENT_CANCELLED = "AGENT_CANCELLED"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    GRANTED = "granted"
    REJECTED = "rejected"
    EXPIRED = "expired"


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class MemoryScope(StrEnum):
    GLOBAL = "global"
    PROJECT = "project"
    OPERATIONAL = "operational"
    AGENT = "agent"
