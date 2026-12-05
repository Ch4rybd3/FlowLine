from __future__ import annotations

from uuid import uuid4

import pytest

from flowline.storage.base import Layout


def test_attempts_get_distinct_prefixes() -> None:
    ids = (uuid4(), uuid4(), uuid4())
    first = Layout.attempt_prefix(*ids, engine_id="plaso", attempt=1)
    second = Layout.attempt_prefix(*ids, engine_id="plaso", attempt=2)
    assert first != second and not second.startswith(first + "/")


def test_layout_rejects_unsafe_engine_id() -> None:
    with pytest.raises(ValueError):
        Layout.attempt_prefix(uuid4(), uuid4(), uuid4(), engine_id="../x", attempt=1)


def test_layout_rejects_attempt_zero() -> None:
    with pytest.raises(ValueError):
        Layout.attempt_prefix(uuid4(), uuid4(), uuid4(), engine_id="plaso", attempt=0)


def test_evidence_and_results_are_separate_top_level_prefixes() -> None:
    case_id, evidence_id = uuid4(), uuid4()
    assert Layout.evidence(case_id, evidence_id) == f"evidence/{case_id}/{evidence_id}/original"
    prefix = Layout.attempt_prefix(case_id, uuid4(), uuid4(), "plaso", 1)
    assert prefix.startswith(f"results/{case_id}/")


@pytest.mark.parametrize("rel", ["../escape", "/abs", "a//b"])
def test_attempt_file_rejects_traversal(rel: str) -> None:
    prefix = Layout.attempt_prefix(uuid4(), uuid4(), uuid4(), "plaso", 1)
    with pytest.raises(ValueError):
        Layout.attempt_file(prefix, rel)
