from __future__ import annotations

from cos.domain.enums import TaskStatus

ALLOWED_TRANSITIONS: dict[TaskStatus, set[TaskStatus]] = {
    TaskStatus.INBOX: {TaskStatus.PLANNED, TaskStatus.CANCELLED},
    TaskStatus.PLANNED: {TaskStatus.READY, TaskStatus.CANCELLED},
    TaskStatus.READY: {
        TaskStatus.ASSIGNED,
        TaskStatus.BLOCKED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.ASSIGNED: {
        TaskStatus.RUNNING,
        TaskStatus.BLOCKED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.RUNNING: {
        TaskStatus.REVIEW,
        TaskStatus.BLOCKED,
        TaskStatus.FAILED,
        TaskStatus.APPROVAL_REQUIRED,
        TaskStatus.CANCELLED,
    },
    TaskStatus.REVIEW: {
        TaskStatus.COMPLETED,
        TaskStatus.RUNNING,
        TaskStatus.BLOCKED,
        TaskStatus.FAILED,
    },
    TaskStatus.BLOCKED: {
        TaskStatus.READY,
        TaskStatus.RUNNING,
        TaskStatus.CANCELLED,
    },
    TaskStatus.FAILED: {TaskStatus.READY, TaskStatus.CANCELLED},
    TaskStatus.APPROVAL_REQUIRED: {
        TaskStatus.RUNNING,
        TaskStatus.READY,
        TaskStatus.CANCELLED,
    },
    TaskStatus.COMPLETED: set(),
    TaskStatus.CANCELLED: set(),
}

TERMINAL_STATUSES = {TaskStatus.COMPLETED, TaskStatus.CANCELLED}


class InvalidTransition(ValueError):
    pass


def assert_transition(current: str | TaskStatus, target: str | TaskStatus) -> None:
    current_enum = TaskStatus(current)
    target_enum = TaskStatus(target)
    if target_enum not in ALLOWED_TRANSITIONS.get(current_enum, set()):
        raise InvalidTransition(
            f"task transition {current_enum.value} -> {target_enum.value} is not allowed"
        )
