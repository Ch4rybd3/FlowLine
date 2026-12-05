from __future__ import annotations

from uuid import uuid4

import pytest

from flowline.storage.base import Layout


def test_attempts_get_distinct_prefixes() -> None:
    ids = (uuid4(), uuid4(), uuid4())
    first = Layout.native_output_prefix(*ids, engine_id="plaso", attempt=1)
    second = Layout.native_output_prefix(*ids, engine_id="plaso", attempt=2)
    assert first != second and not second.startswith(first + "/")


def test_layout_rejects_unsafe_engine_id() -> None:
    with pytest.raises(ValueError):
        Layout.native_output_prefix(uuid4(), uuid4(), uuid4(), engine_id="../x", attempt=1)


def test_layout_rejects_attempt_zero() -> None:
    with pytest.raises(ValueError):
        Layout.native_output_prefix(uuid4(), uuid4(), uuid4(), engine_id="plaso", attempt=0)


def test_evidence_key_only_uses_identifiers() -> None:
    case_id, evidence_id = uuid4(), uuid4()
    assert (
        Layout.evidence(case_id, evidence_id) == f"cases/{case_id}/evidence/{evidence_id}/original"
    )
