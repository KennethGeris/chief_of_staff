import pytest

from cos.domain.enums import TaskStatus
from cos.domain.task_machine import InvalidTransition, assert_transition


def test_allows_documented_lifecycle():
    for current, target in [
        (TaskStatus.INBOX, TaskStatus.PLANNED),
        (TaskStatus.PLANNED, TaskStatus.READY),
        (TaskStatus.READY, TaskStatus.ASSIGNED),
        (TaskStatus.ASSIGNED, TaskStatus.RUNNING),
        (TaskStatus.RUNNING, TaskStatus.REVIEW),
        (TaskStatus.REVIEW, TaskStatus.COMPLETED),
    ]:
        assert_transition(current, target)


def test_rejects_skipping_states():
    with pytest.raises(InvalidTransition):
        assert_transition(TaskStatus.INBOX, TaskStatus.RUNNING)
    with pytest.raises(InvalidTransition):
        assert_transition(TaskStatus.COMPLETED, TaskStatus.RUNNING)


def test_accepts_string_values():
    assert_transition("inbox", "planned")
