"""Two-stage planning (ADR-0017) and artifact family classification."""

from __future__ import annotations

from uuid import uuid4

import pytest

from flowline.core.config import load_config
from flowline.core.models import PlanEntryStatus
from flowline.orchestration.classify import Classifier, glob_to_regex
from flowline.orchestration.planner import build_analysis_plan, build_pre_plan
from tests.conftest import CONFIG_DIR

EVTX = b"ElfFile\x00"


@pytest.fixture(scope="module")
def config():  # type: ignore[no-untyped-def]
    return load_config(CONFIG_DIR)


def test_pre_tasks_are_chained_per_evidence(config) -> None:  # type: ignore[no-untyped-def]
    a, b = uuid4(), uuid4()
    plan = build_pre_plan(config, "inventory", [a, b])
    assert [(t.engine_id, t.evidence_id) for t in plan.tasks] == [
        ("integrity_check", a),
        ("ingest", a),
        ("integrity_check", b),
        ("ingest", b),
    ]
    assert plan.tasks[0].depends_on == [] and plan.tasks[1].depends_on == [plan.tasks[0].id]
    assert plan.tasks[3].depends_on == [plan.tasks[2].id]
    assert all(e.stage == "pre_task" for e in plan.entries)
    assert [t.accepts_secrets for t in plan.tasks] == [False, True, False, True]


def test_unknown_profile_is_an_error(config) -> None:  # type: ignore[no-untyped-def]
    assert build_pre_plan(config, "ghost", [uuid4()]).error
    assert build_analysis_plan(config, "ghost", uuid4(), set()).error


def test_analysis_without_artifacts_is_not_applicable(config) -> None:  # type: ignore[no-untyped-def]
    plan = build_analysis_plan(config, "standard", uuid4(), set())
    assert plan.tasks == []
    assert {e.status for e in plan.entries} == {PlanEntryStatus.NOT_APPLICABLE}


def test_unavailable_engine_with_matching_artifacts(config) -> None:  # type: ignore[no-untyped-def]
    plan = build_analysis_plan(config, "standard", uuid4(), {"windows_evtx"})
    by_engine = {e.engine_id: e for e in plan.entries}
    assert by_engine["evtxecmd"].status == PlanEntryStatus.UNAVAILABLE
    assert "windows_evtx" in by_engine["evtxecmd"].reason
    assert by_engine["webhistory"].status == PlanEntryStatus.NOT_APPLICABLE
    assert plan.tasks == []  # no forensic engine is integrated yet (ADR-0014)


def test_no_inventory_reason_is_reported(config) -> None:  # type: ignore[no-untyped-def]
    plan = build_analysis_plan(config, "standard", uuid4(), set(), "no inventory (ingest failed)")
    assert all("ingest failed" in e.reason for e in plan.entries)


@pytest.mark.parametrize(
    ("glob", "path", "expected"),
    [
        ("**/*.evtx", "Security.evtx", True),
        ("**/*.evtx", "C/Windows/Logs/Security.EVTX", True),
        ("**/winevt/logs/*.evtx", "C/Windows/System32/winevt/Logs/A.evtx", True),
        ("*.evtx", "dir/A.evtx", False),
        ("**/a?c", "x/abc", True),
        ("**/a?c", "x/a/c", False),
        ("**/[!x]y", "q/zy", True),
        ("**/[!x]y", "q/xy", False),
        ("**/a[", "x/a[", True),
    ],
)
def test_glob(glob: str, path: str, expected: bool) -> None:
    assert bool(glob_to_regex(glob).match(path)) is expected


def test_classifier_requires_signature(config) -> None:  # type: ignore[no-untyped-def]
    classifier = Classifier(config.artifact_mapping)
    ok = classifier.classify_file("Logs/Security.evtx", EVTX + b"\x00")
    assert ok.families == ("windows_evtx",) and ok.note == ""
    fake = classifier.classify_file("Logs/Security.evtx", b"MZ")
    assert fake.families == () and "signature differs" in fake.note
    assert classifier.classify_file("notes.txt", b"hello").families == ()


@pytest.mark.parametrize(
    "path",
    [
        "[root]/var/log/syslog",
        "[root]/var/log/wtmp",
        "[root]/var/log/journal/4afdf5372d5c4d54982e93af7794b34c/system.journal",
        "[root]/var/log/apt/history.log",
    ],
)
def test_linux_logs_include_subdirectories(config, path: str) -> None:  # type: ignore[no-untyped-def]
    """Regression (real UAC collection): logs below var/log/<dir>/ were unrecognized."""
    assert Classifier(config.artifact_mapping).classify_file(path, b"").families == ("linux_logs",)


def test_classifier_evidence_kind(config) -> None:  # type: ignore[no-untyped-def]
    classifier = Classifier(config.artifact_mapping)
    assert classifier.classify_evidence("memory_image") == ("memory_image",)
    assert classifier.classify_evidence("unknown") == ()
