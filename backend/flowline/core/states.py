"""Job and task state machine (cahier des charges §6).

Rules:
- Terminal statuses never transition to another status. A retry creates a new
  attempt (see ``RETRYABLE_STATUSES``); it never rewrites the previous attempt.
- ``cancel_requested`` may still end in a non-cancelled terminal status: the
  engine may have finished before the cancellation took effect, and the real
  outcome must be recorded rather than hidden.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum

from flowline.core.errors import InvalidStateTransitionError


class RunStatus(StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCEL_REQUESTED = "cancel_requested"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


TERMINAL_STATUSES: frozenset[RunStatus] = frozenset(
    {
        RunStatus.SUCCEEDED,
        RunStatus.PARTIAL,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
        RunStatus.TIMED_OUT,
    }
)

ACTIVE_STATUSES: frozenset[RunStatus] = frozenset(
    {RunStatus.PENDING, RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.CANCEL_REQUESTED}
)

# Statuses from which an explicit, operator-initiated retry may start a new attempt.
RETRYABLE_STATUSES: frozenset[RunStatus] = frozenset(
    {RunStatus.FAILED, RunStatus.TIMED_OUT, RunStatus.CANCELLED, RunStatus.PARTIAL}
)

_ENGINE_OUTCOMES = frozenset(
    {RunStatus.SUCCEEDED, RunStatus.PARTIAL, RunStatus.FAILED, RunStatus.TIMED_OUT}
)

ALLOWED_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.PENDING: frozenset({RunStatus.QUEUED, RunStatus.CANCELLED, RunStatus.FAILED}),
    RunStatus.QUEUED: frozenset(
        {RunStatus.RUNNING, RunStatus.CANCEL_REQUESTED, RunStatus.CANCELLED, RunStatus.FAILED}
    ),
    RunStatus.RUNNING: _ENGINE_OUTCOMES | {RunStatus.CANCEL_REQUESTED},
    RunStatus.CANCEL_REQUESTED: _ENGINE_OUTCOMES | {RunStatus.CANCELLED},
    **{status: frozenset() for status in TERMINAL_STATUSES},
}


def can_transition(current: RunStatus, target: RunStatus) -> bool:
    return target in ALLOWED_TRANSITIONS[current]


def ensure_transition(current: RunStatus, target: RunStatus) -> RunStatus:
    """Return ``target`` if the transition is allowed, raise otherwise."""
    if not can_transition(current, target):
        raise InvalidStateTransitionError(
            f"transition {current.value!r} -> {target.value!r} is not allowed"
        )
    return target


def aggregate_job_status(task_statuses: Iterable[RunStatus]) -> RunStatus:
    """Derive a job status from the current status of its tasks.

    A failure of one engine never hides the results of the others: any mix of
    successful and unsuccessful terminal tasks yields ``partial``.
    """
    statuses = list(task_statuses)
    if not statuses:
        return RunStatus.PENDING

    if any(s == RunStatus.CANCEL_REQUESTED for s in statuses):
        return RunStatus.CANCEL_REQUESTED
    if any(s == RunStatus.RUNNING for s in statuses):
        return RunStatus.RUNNING
    if any(s in (RunStatus.PENDING, RunStatus.QUEUED) for s in statuses):
        # Some work is done or in flight, the rest waits for dispatch.
        if all(s == RunStatus.PENDING for s in statuses):
            return RunStatus.PENDING
        if any(s in TERMINAL_STATUSES for s in statuses):
            return RunStatus.RUNNING
        return RunStatus.QUEUED

    # All tasks are terminal from here on.
    unique = set(statuses)
    if unique == {RunStatus.SUCCEEDED}:
        return RunStatus.SUCCEEDED
    if unique == {RunStatus.CANCELLED}:
        return RunStatus.CANCELLED
    if unique == {RunStatus.TIMED_OUT}:
        return RunStatus.TIMED_OUT
    if unique <= {RunStatus.FAILED, RunStatus.TIMED_OUT}:
        return RunStatus.FAILED
    if unique <= {RunStatus.FAILED, RunStatus.TIMED_OUT, RunStatus.CANCELLED}:
        # No usable result and the operator cancelled: the job is cancelled. The
        # individual task failures remain visible on the tasks themselves.
        return RunStatus.CANCELLED
    # At least one succeeded or partial task, plus at least one non-success.
    return RunStatus.PARTIAL
