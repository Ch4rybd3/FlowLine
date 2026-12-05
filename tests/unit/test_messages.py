from __future__ import annotations

import json
from uuid import uuid4

import pytest

from flowline.core.errors import InvalidInputError
from flowline.core.messages import (
    MAX_MESSAGE_BYTES,
    TaskDispatchV1,
    decode_message,
    encode_message,
)


def _dispatch(**overrides: object) -> TaskDispatchV1:
    data: dict[str, object] = dict(
        case_id=uuid4(),
        job_id=uuid4(),
        task_id=uuid4(),
        attempt=1,
        engine_id="plaso",
        inputs=[{"storage_key": "evidence/c/e/original", "sha256": "a" * 64, "size_bytes": 1}],
        timeout_seconds=600,
    )
    data.update(overrides)
    return TaskDispatchV1.model_validate(data)


def test_roundtrip() -> None:
    message = _dispatch(parameters={"export": "jsonl"})
    assert decode_message(encode_message(message), TaskDispatchV1) == message


def test_unknown_version_rejected() -> None:
    raw = json.loads(encode_message(_dispatch()))
    raw["schema_version"] = 2
    with pytest.raises(InvalidInputError):
        decode_message(json.dumps(raw).encode(), TaskDispatchV1)


def test_extra_fields_rejected() -> None:
    raw = json.loads(encode_message(_dispatch()))
    raw["password"] = "hunter2"
    with pytest.raises(InvalidInputError):
        decode_message(json.dumps(raw).encode(), TaskDispatchV1)


def test_secret_ref_must_be_opaque_handle() -> None:
    _dispatch(secret_ref="sec_" + "A" * 40)
    with pytest.raises(ValueError):
        _dispatch(secret_ref="my-archive-password")


def test_traversal_in_input_key_rejected() -> None:
    with pytest.raises(ValueError):
        _dispatch(
            inputs=[
                {"storage_key": "evidence/../../etc/passwd", "sha256": "a" * 64, "size_bytes": 1}
            ]
        )


@pytest.mark.parametrize("path", ["../x", "/abs", "a//b", "a/./b", "", "a\\b", "a\x00b"])
def test_output_paths_are_validated(path: str) -> None:
    from flowline.core.messages import OutputDescriptor

    with pytest.raises(ValueError):
        OutputDescriptor(relative_path=path, size_bytes=1, sha256="a" * 64)


def test_worker_messages_decode_by_type() -> None:
    from flowline.core.messages import TaskStartedV1, WorkerHeartbeatV1, decode_worker_message

    started = TaskStartedV1(
        task_id=uuid4(), attempt=1, engine_id="x", engine_version=None, worker_id="w"
    )
    assert decode_worker_message(encode_message(started)) == started
    hb = WorkerHeartbeatV1(worker_id="w", engines=[])
    assert decode_worker_message(encode_message(hb)) == hb
    with pytest.raises(InvalidInputError):
        decode_worker_message(encode_message(_dispatch()))


def test_oversized_message_rejected() -> None:
    with pytest.raises(InvalidInputError, match="too large"):
        decode_message(b" " * (MAX_MESSAGE_BYTES + 1), TaskDispatchV1)


def test_non_json_rejected() -> None:
    with pytest.raises(InvalidInputError):
        decode_message(b"\x80\x04\x95 pickle-like", TaskDispatchV1)
