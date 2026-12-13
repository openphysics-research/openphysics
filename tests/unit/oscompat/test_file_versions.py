"""Portable checks of Windows change metadata and its content fallback."""

from __future__ import annotations

import errno
import hashlib
import os
from types import SimpleNamespace

import pytest

from openphysics.oscompat import file_versions


def _creation_stat(stat):
    return SimpleNamespace(
        st_dev=stat.st_dev, st_ino=stat.st_ino, st_size=stat.st_size,
        st_mtime_ns=stat.st_mtime_ns, st_ctime_ns=123456789,
    )


@pytest.mark.parametrize("native", [True, False])
def test_windows_version_changes_when_creation_time_and_mtime_do_not(tmp_path, monkeypatch, native):
    monkeypatch.setattr(file_versions, "_WINDOWS_CREATION_TIME", True)
    monkeypatch.setattr(file_versions, "_windows_change_time", lambda fd: os.fstat(fd).st_ctime_ns if native else 0)
    path = tmp_path / "source"
    path.write_bytes(b"alpha")
    before = path.stat()
    first = file_versions.file_change_token(_creation_stat(before), path)
    path.write_bytes(b"bravo")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (after.st_size, after.st_ino, after.st_mtime_ns) == (before.st_size, before.st_ino, before.st_mtime_ns)
    assert file_versions.file_change_token(_creation_stat(after), path) != first
    assert first[0] == ("windows_change_100ns" if native else "sha256")


def test_unsupported_metadata_hashes_the_opened_file_and_preserves_its_offset(tmp_path, monkeypatch):
    monkeypatch.setattr(file_versions, "_WINDOWS_CREATION_TIME", True)

    def unsupported(fd):
        raise OSError(errno.EOPNOTSUPP, "change metadata unavailable")

    monkeypatch.setattr(file_versions, "_windows_change_time", unsupported)
    path = tmp_path / "source"
    path.write_bytes(b"alpha")
    with path.open("rb", buffering=0) as file:
        file.seek(2)
        held = path.stat()
        replacement = tmp_path / "replacement"
        replacement.write_bytes(b"bravo")
        os.replace(replacement, path)
        token = file_versions.file_change_token(held, file.fileno())
        assert token == ("sha256", int.from_bytes(hashlib.sha256(b"alpha").digest(), "big"))
        assert file.tell() == 2 and file.read() == b"pha"
        with pytest.raises(OSError, match="source changed"):
            file_versions.file_change_token(held, path)


def test_fallback_read_failure_cannot_supply_a_reusable_token(tmp_path, monkeypatch):
    monkeypatch.setattr(file_versions, "_WINDOWS_CREATION_TIME", True)
    monkeypatch.setattr(file_versions, "_windows_change_time", lambda fd: 0)
    path = tmp_path / "source"
    path.write_bytes(b"alpha")

    def failed_read(*args):
        raise OSError(errno.EIO, "source read failed")

    with path.open("rb", buffering=0) as file:
        file.seek(2)
        monkeypatch.setattr(file_versions.os, "read", failed_read)
        with pytest.raises(OSError, match="source read failed"):
            file_versions.file_change_token(os.fstat(file.fileno()), file.fileno())
        assert file.tell() == 2
