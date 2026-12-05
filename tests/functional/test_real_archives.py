"""Opt-in run of the extraction engine on REAL collection archives (UAC, KAPE...).

Real evidence is never stored in the repository. Point FLOWLINE_TEST_ARCHIVES_DIR
at a directory outside the repository (each file in it is ingested with the
default limits) or at a single archive file. Run with ``--basetemp`` on a disk
with room for the extracted files when /tmp is a small tmpfs. Optional: a
``<archive>.password`` file next to an encrypted archive. Skipped when the
variable is not set.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from flowline.core.config import load_config
from flowline.core.inventory import INVENTORY_FILE
from flowline.ingest.run import IngestSpec, ingest
from tests.conftest import CONFIG_DIR, REPO_ROOT

ARCHIVES = os.environ.get("FLOWLINE_TEST_ARCHIVES_DIR")
pytestmark = pytest.mark.skipif(not ARCHIVES, reason="FLOWLINE_TEST_ARCHIVES_DIR not set")


def _archives() -> list[Path]:
    if not ARCHIVES:
        return []
    root = Path(ARCHIVES).resolve()
    if root == REPO_ROOT or REPO_ROOT in root.parents:
        raise RuntimeError("real archives must be kept outside the repository")
    if root.is_file():
        return [root]
    return sorted(p for p in root.iterdir() if p.is_file() and p.suffix != ".password")


@pytest.mark.parametrize("archive", _archives(), ids=lambda p: p.name)
def test_real_archive(archive: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    limits = load_config(CONFIG_DIR).security.archive
    out = tmp_path_factory.mktemp("real")
    secret = None
    password = archive.with_name(archive.name + ".password")
    if password.exists():
        secret = out.parent / f"{out.name}.pw"
        shutil.copyfile(password, secret)
        secret.chmod(0o600)
    report = ingest(
        IngestSpec(
            evidence_path=archive,
            output_dir=out,
            display_name=archive.name,
            secret_file=secret,
            max_entries=limits.max_entries,
            max_total_bytes=limits.max_total_uncompressed_bytes,
            max_entry_bytes=limits.max_entry_uncompressed_bytes,
            max_ratio=limits.max_compression_ratio,
            max_depth=limits.max_nesting_depth,
            max_path_bytes=limits.max_path_bytes,
            max_name_bytes=limits.max_name_bytes,
        )
    )
    lines = (out / INVENTORY_FILE).read_text().count("\n")
    print(  # noqa: T201 - opt-in diagnostic output
        f"\n{archive.name}: {report.status} {report.detection.detected_format} "
        f"{report.stats.model_dump()} inventory={lines}"
    )
    for problem in report.problems[:20]:
        print(f"  {problem.category.value}: {problem.message}")  # noqa: T201
    assert report.status in ("success", "partial")
    shutil.rmtree(out)
