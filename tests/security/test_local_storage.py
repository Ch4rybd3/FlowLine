from __future__ import annotations

import hashlib
import stat
from pathlib import Path

import pytest

from flowline.core.errors import StorageError
from flowline.storage.local import LocalStorage

pytestmark = pytest.mark.security


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorage:
    root = tmp_path / "store"
    root.mkdir()
    return LocalStorage(root)


def _src(tmp_path: Path, content: bytes = b"payload") -> Path:
    path = tmp_path / "src.bin"
    path.write_bytes(content)
    return path


def test_put_is_write_once_and_read_only(storage: LocalStorage, tmp_path: Path) -> None:
    stored = storage.put_file("results/a/b.txt", _src(tmp_path))
    assert stored.sha256 == hashlib.sha256(b"payload").hexdigest()
    path = storage.local_path("results/a/b.txt")
    assert stat.S_IMODE(path.stat().st_mode) == 0o440
    with pytest.raises(StorageError, match="already exists"):
        storage.put_file("results/a/b.txt", _src(tmp_path, b"other"))
    with storage.open_read("results/a/b.txt") as handle:
        assert handle.read() == b"payload"


def test_move_consumes_source(storage: LocalStorage, tmp_path: Path) -> None:
    src = _src(tmp_path)
    storage.put_file("evidence/x/original", src, move=True)
    assert not src.exists()
    assert storage.exists("evidence/x/original")


@pytest.mark.parametrize("key", ["../escape", "/abs", "a/../../b", "a//b", ""])
def test_invalid_keys_rejected(storage: LocalStorage, tmp_path: Path, key: str) -> None:
    with pytest.raises(StorageError):
        storage.put_file(key, _src(tmp_path))


def test_symlinked_directory_is_never_followed(storage: LocalStorage, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (storage.root / "results").symlink_to(outside)
    with pytest.raises(StorageError, match="symlink"):
        storage.put_file("results/file", _src(tmp_path))
    assert list(outside.iterdir()) == []


def test_symlink_object_not_readable(storage: LocalStorage, tmp_path: Path) -> None:
    (storage.root / "evil").symlink_to("/etc/passwd")
    with pytest.raises(StorageError):
        storage.open_read("evil")


def test_source_must_be_regular_file(storage: LocalStorage, tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to("/etc/passwd")
    with pytest.raises(StorageError, match="regular file"):
        storage.put_file("results/x", link)


def test_list_skips_temporary_files(storage: LocalStorage, tmp_path: Path) -> None:
    storage.put_file("results/a/1", _src(tmp_path))
    (storage.root / "results" / "a" / ".tmp-abc").write_bytes(b"")
    assert list(storage.list("results")) == ["results/a/1"]
