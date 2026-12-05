from __future__ import annotations

import pytest

from flowline.core.errors import InvalidStateTransitionError
from flowline.core.states import (
    ALLOWED_TRANSITIONS,
    TERMINAL_STATUSES,
    RunStatus,
    aggregate_job_status,
    can_transition,
    ensure_transition,
)

S = RunStatus


def test_every_status_has_transition_rules() -> None:
    assert set(ALLOWED_TRANSITIONS) == set(RunStatus)


@pytest.mark.parametrize("status", sorted(TERMINAL_STATUSES))
def test_terminal_statuses_are_final(status: RunStatus) -> None:
    assert ALLOWED_TRANSITIONS[status] == frozenset()


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (S.PENDING, S.QUEUED),
        (S.QUEUED, S.RUNNING),
        (S.RUNNING, S.SUCCEEDED),
        (S.RUNNING, S.PARTIAL),
        (S.RUNNING, S.TIMED_OUT),
        (S.RUNNING, S.CANCEL_REQUESTED),
        (S.CANCEL_REQUESTED, S.CANCELLED),
        # The engine finished before the cancellation took effect: keep the real outcome.
        (S.CANCEL_REQUESTED, S.SUCCEEDED),
        (S.PENDING, S.CANCELLED),
    ],
)
def test_allowed_transitions(current: RunStatus, target: RunStatus) -> None:
    assert ensure_transition(current, target) is target


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (S.SUCCEEDED, S.RUNNING),
        (S.FAILED, S.QUEUED),  # retries go through Task.retry, not a transition
        (S.PENDING, S.RUNNING),
        (S.PENDING, S.SUCCEEDED),
        (S.CANCELLED, S.RUNNING),
    ],
)
def test_forbidden_transitions(current: RunStatus, target: RunStatus) -> None:
    assert not can_transition(current, target)
    with pytest.raises(InvalidStateTransitionError):
        ensure_transition(current, target)


@pytest.mark.parametrize(
    ("tasks", "expected"),
    [
        ([], S.PENDING),
        ([S.PENDING, S.PENDING], S.PENDING),
        ([S.QUEUED, S.PENDING], S.QUEUED),
        ([S.SUCCEEDED, S.QUEUED], S.RUNNING),
        ([S.RUNNING, S.FAILED], S.RUNNING),
        ([S.SUCCEEDED, S.SUCCEEDED], S.SUCCEEDED),
        ([S.SUCCEEDED, S.FAILED], S.PARTIAL),
        ([S.SUCCEEDED, S.TIMED_OUT], S.PARTIAL),
        ([S.PARTIAL], S.PARTIAL),
        ([S.FAILED, S.FAILED], S.FAILED),
        ([S.FAILED, S.TIMED_OUT], S.FAILED),
        ([S.TIMED_OUT], S.TIMED_OUT),
        ([S.CANCELLED, S.CANCELLED], S.CANCELLED),
        ([S.CANCELLED, S.FAILED], S.CANCELLED),
        ([S.CANCELLED, S.SUCCEEDED], S.PARTIAL),
        ([S.RUNNING, S.CANCEL_REQUESTED], S.CANCEL_REQUESTED),
    ],
)
def test_job_aggregation(tasks: list[RunStatus], expected: RunStatus) -> None:
    assert aggregate_job_status(tasks) is expected
