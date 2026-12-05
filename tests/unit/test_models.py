from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import ValidationError

from flowline.core.errors import InvalidStateTransitionError
from flowline.core.models import Artifact, ArtifactKind, Case, Evidence, Task
from flowline.core.states import RunStatus

SHA = "a" * 64


def test_case_reference_is_validated() -> None:
    Case(reference="CASE-001", title="Test")
    for bad in ["../etc", "", "a b", "/abs", "x" * 65]:
        with pytest.raises(ValidationError):
            Case(reference=bad, title="Test")


def test_models_reject_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        Case(reference="C1", title="t", password="secret")  # type: ignore[call-arg]


@pytest.mark.parametrize(
    "key", ["/abs/key", "a/../b", "a//b", "./a", "a/.", " a", "a /b", "a\\b", "", "a/\x00"]
)
def test_storage_keys_reject_traversal_and_odd_characters(key: str) -> None:
    with pytest.raises(ValidationError):
        Evidence(
            case_id=uuid4(), original_filename="x.zip", size_bytes=1, sha256=SHA, storage_key=key
        )


def test_evidence_sha256_must_be_lowercase_hex() -> None:
    with pytest.raises(ValidationError):
        Evidence(
            case_id=uuid4(),
            original_filename="x",
            size_bytes=1,
            sha256="A" * 64,
            storage_key="cases/x/evidence",
        )


def test_native_artifact_requires_provenance() -> None:
    with pytest.raises(ValidationError):
        Artifact(
            case_id=uuid4(),
            kind=ArtifactKind.NATIVE_OUTPUT,
            storage_key="k",
            sha256=SHA,
            size_bytes=1,
        )
    Artifact(
        case_id=uuid4(),
        kind=ArtifactKind.NATIVE_OUTPUT,
        storage_key="k",
        sha256=SHA,
        size_bytes=1,
        task_id=uuid4(),
        attempt_number=1,
        produced_by_engine="plaso",
    )


def test_normalized_artifact_requires_native_source() -> None:
    common = dict(
        case_id=uuid4(),
        kind=ArtifactKind.NORMALIZED,
        storage_key="k",
        sha256=SHA,
        size_bytes=1,
        task_id=uuid4(),
        attempt_number=1,
        produced_by_engine="plaso",
    )
    with pytest.raises(ValidationError):
        Artifact(**common)  # type: ignore[arg-type]
    Artifact(**common, derived_from=[uuid4()])  # type: ignore[arg-type]


def _task(max_attempts: int = 2) -> Task:
    return Task(job_id=uuid4(), engine_id="plaso", max_attempts=max_attempts)


def test_task_lifecycle_records_attempt() -> None:
    task = _task()
    task.transition(RunStatus.QUEUED)
    task.transition(RunStatus.RUNNING)
    task.transition(RunStatus.FAILED)
    attempt = task.current_attempt
    assert attempt is not None
    assert attempt.number == 1
    assert attempt.status is RunStatus.FAILED
    assert attempt.started_at is not None and attempt.finished_at is not None


def test_retry_appends_attempt_without_overwriting() -> None:
    task = _task()
    task.transition(RunStatus.QUEUED)
    task.transition(RunStatus.RUNNING)
    task.transition(RunStatus.TIMED_OUT)
    first = task.attempts[0].model_copy(deep=True)
    task.retry()
    assert task.status is RunStatus.QUEUED
    assert len(task.attempts) == 2
    assert task.attempts[0] == first
    assert task.attempts[1].number == 2


def test_retry_respects_max_attempts_and_status() -> None:
    task = _task(max_attempts=1)
    with pytest.raises(InvalidStateTransitionError):
        task.retry()  # pending: not retryable
    task.transition(RunStatus.QUEUED)
    task.transition(RunStatus.RUNNING)
    task.transition(RunStatus.FAILED)
    with pytest.raises(InvalidStateTransitionError):
        task.retry()


def test_succeeded_task_cannot_be_retried() -> None:
    task = _task()
    task.transition(RunStatus.QUEUED)
    task.transition(RunStatus.RUNNING)
    task.transition(RunStatus.SUCCEEDED)
    with pytest.raises(InvalidStateTransitionError):
        task.retry()
