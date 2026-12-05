"""The UI renders untrusted data (file names, inventory, engine errors): it must
never use an HTML sink, and never persist archive passwords."""

from __future__ import annotations

import re

import pytest

from tests.conftest import REPO_ROOT

pytestmark = pytest.mark.security

SOURCE = (REPO_ROOT / "frontend" / "app.js").read_text()
CODE = "\n".join(line for line in SOURCE.splitlines() if not line.lstrip().startswith("//"))


@pytest.mark.parametrize(
    "sink",
    ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"],
)
def test_no_html_sink(sink: str) -> None:
    assert sink not in CODE


def test_passwords_are_not_persisted() -> None:
    assert not re.search(r"(localStorage|sessionStorage)\.setItem\([^)]*(password|pw)", CODE, re.I)
    assert 'type: "password", autocomplete: "off"' in CODE
