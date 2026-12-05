from __future__ import annotations

import json
import logging

import pytest

from flowline.core.logging import JsonFormatter, TextFormatter

pytestmark = pytest.mark.security

TOKEN = "flt_" + "A1b2C3d4" * 5
SECRET_REF = "sec_" + "Z9y8X7w6" * 3


def _record(msg: str, *args: object, **extra: object) -> logging.LogRecord:
    record = logging.makeLogRecord({"name": "t", "levelname": "INFO", "msg": msg, "args": args})
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_json_formatter_scrubs_message_extras_and_nested_values() -> None:
    line = JsonFormatter().format(
        _record("auth with %s", TOKEN, ref=SECRET_REF, nested={"tokens": [TOKEN]})
    )
    assert TOKEN not in line and SECRET_REF not in line
    assert "flt_***" in line
    json.loads(line)  # still valid JSON


def test_json_formatter_scrubs_exceptions() -> None:
    try:
        raise ValueError(f"bad token {TOKEN}")
    except ValueError:
        import sys

        record = _record("failure")
        record.exc_info = sys.exc_info()
    assert TOKEN not in JsonFormatter().format(record)


def test_text_formatter_scrubs() -> None:
    assert TOKEN not in TextFormatter("%(message)s").format(_record("token=%s", TOKEN))
