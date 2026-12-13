"""Unit tests for the daemon's RECORD-based authoring-edit detection.

The dev tree is an editable install with no RECORD hashes for its package
data, so these inject a fake distribution + a package-provenance
``builtin_root`` rather than relying on the real install.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

from openphysics import daemon


def _digest(data: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


class _FakeHash:
    def __init__(self, value: str) -> None:
        self.mode = "sha256"
        self.value = value


class _FakeFile:
    def __init__(self, name: str, value: str) -> None:
        self._name = name
        self.hash = _FakeHash(value)

    def __str__(self) -> str:
        return self._name


class _FakeDist:
    def __init__(self, files: list[_FakeFile]) -> None:
        self.files = files


def _install_fakes(
    monkeypatch, tmp_path: Path, files: dict[str, bytes], *, provenance: str = "package"
) -> Path:
    """Lay out an installed-package shape at ``<tmp>/openphysics/`` from
    ``files`` (keys relative to that package dir, so under ``skill-source/``,
    whose nested ``schemas/`` the same prefix covers) and wire ``builtin_root``
    + ``importlib.metadata.distribution`` to match. Returns the package dir.
    """
    package = tmp_path / "openphysics"
    (package / "skill-source" / "schemas").mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        target = package / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def fake_builtin_root(name: str, *, package_root=None):
        return (package / name, provenance)

    monkeypatch.setattr("openphysics.skills.roots.builtin_root", fake_builtin_root)
    dist_files = [
        _FakeFile(f"openphysics/{rel}", _digest(data)) for rel, data in files.items()
    ]
    monkeypatch.setattr("importlib.metadata.distribution", lambda _name: _FakeDist(dist_files))
    return package


def test_clean_when_on_disk_matches_record(monkeypatch, tmp_path):
    _install_fakes(
        monkeypatch,
        tmp_path,
        {"skill-source/a.md": b"alpha\n", "skill-source/schemas/s.json": b"{}\n"},
    )
    assert daemon._detect_authoring_edits() == {
        "applicable": True,
        "clean": True,
        "modified": [],
        "added": [],
        "removed": [],
    }


def test_modified_file_is_detected(monkeypatch, tmp_path):
    package = _install_fakes(monkeypatch, tmp_path, {"skill-source/a.md": b"alpha\n"})
    (package / "skill-source" / "a.md").write_bytes(b"alpha EDITED\n")
    status = daemon._detect_authoring_edits()
    assert status["clean"] is False
    assert status["modified"] == ["skill-source/a.md"]
    assert status["added"] == [] and status["removed"] == []


def test_added_file_is_detected(monkeypatch, tmp_path):
    package = _install_fakes(monkeypatch, tmp_path, {"skill-source/a.md": b"alpha\n"})
    (package / "skill-source" / "new.md").write_bytes(b"brand new\n")
    status = daemon._detect_authoring_edits()
    assert status["added"] == ["skill-source/new.md"]
    assert status["modified"] == [] and status["removed"] == []


def test_removed_file_is_detected(monkeypatch, tmp_path):
    package = _install_fakes(
        monkeypatch, tmp_path, {"skill-source/a.md": b"alpha\n", "skill-source/b.md": b"beta\n"}
    )
    (package / "skill-source" / "b.md").unlink()
    status = daemon._detect_authoring_edits()
    assert status["removed"] == ["skill-source/b.md"]
    assert status["modified"] == [] and status["added"] == []


def test_checkout_is_not_applicable(monkeypatch, tmp_path):
    _install_fakes(monkeypatch, tmp_path, {"skill-source/a.md": b"x\n"}, provenance="checkout")
    assert daemon._detect_authoring_edits() == {
        "applicable": False,
        "reason": "provenance=checkout",
    }


def test_backup_copies_modified_and_added_files(monkeypatch, tmp_path):
    package = _install_fakes(monkeypatch, tmp_path, {"skill-source/a.md": b"alpha\n"})
    (package / "skill-source" / "a.md").write_bytes(b"alpha EDITED\n")
    (package / "skill-source" / "new.md").write_bytes(b"new\n")
    dest = tmp_path / "backup"
    assert daemon.run_authoring_backup(str(dest)) == 0
    assert (dest / "skill-source" / "a.md").read_bytes() == b"alpha EDITED\n"
    assert (dest / "skill-source" / "new.md").read_bytes() == b"new\n"


def test_restore_copies_the_backup_back_into_the_package(monkeypatch, tmp_path):
    package = _install_fakes(monkeypatch, tmp_path, {"skill-source/a.md": b"alpha\n"})
    backup = tmp_path / "backup" / "skill-source"
    backup.mkdir(parents=True)
    (backup / "a.md").write_bytes(b"alpha EDITED\n")
    (backup / "new.md").write_bytes(b"new\n")

    assert daemon.run_authoring_restore(str(tmp_path / "backup")) == 0

    # The edit is re-applied over the freshly installed file, and the added file
    # reappears at its package-relative path.
    assert (package / "skill-source" / "a.md").read_bytes() == b"alpha EDITED\n"
    assert (package / "skill-source" / "new.md").read_bytes() == b"new\n"


def test_backup_then_restore_round_trips(monkeypatch, tmp_path):
    """The reverse of the backup: edits survive a simulated install swap."""
    package = _install_fakes(monkeypatch, tmp_path, {"skill-source/a.md": b"alpha\n"})
    (package / "skill-source" / "a.md").write_bytes(b"alpha EDITED\n")
    (package / "skill-source" / "schemas" / "s.json").write_bytes(b'{"mine": 1}\n')
    dest = tmp_path / "backup"
    assert daemon.run_authoring_backup(str(dest)) == 0

    # The update replaces the venv: the edited file reverts to the shipped body
    # and the user's added schema is gone.
    (package / "skill-source" / "a.md").write_bytes(b"alpha\n")
    (package / "skill-source" / "schemas" / "s.json").unlink()

    assert daemon.run_authoring_restore(str(dest)) == 0
    assert (package / "skill-source" / "a.md").read_bytes() == b"alpha EDITED\n"
    assert (package / "skill-source" / "schemas" / "s.json").read_bytes() == b'{"mine": 1}\n'


def test_restore_reports_restored_paths_as_json(monkeypatch, tmp_path, capsys):
    _install_fakes(monkeypatch, tmp_path, {"skill-source/a.md": b"alpha\n"})
    backup = tmp_path / "backup" / "skill-source"
    backup.mkdir(parents=True)
    (backup / "a.md").write_bytes(b"edited\n")

    assert daemon.run_authoring_restore(str(tmp_path / "backup")) == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["restored"] == ["skill-source/a.md"]
    assert payload["skipped"] == []


def test_restore_skips_files_outside_the_authored_subtree(monkeypatch, tmp_path, capsys):
    """A backup directory is user-writable between backup and restore, so the
    restore writes only into the tree the backup was taken from."""
    package = _install_fakes(monkeypatch, tmp_path, {"skill-source/a.md": b"alpha\n"})
    backup = tmp_path / "backup"
    (backup / "skill-source").mkdir(parents=True)
    (backup / "skill-source" / "a.md").write_bytes(b"edited\n")
    (backup / "elsewhere.py").write_bytes(b"import os\n")

    assert daemon.run_authoring_restore(str(backup)) == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["restored"] == ["skill-source/a.md"]
    assert payload["skipped"] == [{"path": "elsewhere.py", "reason": "outside skill-source/"}]
    assert not (package / "elsewhere.py").exists()


def test_restore_reports_a_missing_backup_directory(monkeypatch, tmp_path, capsys):
    _install_fakes(monkeypatch, tmp_path, {"skill-source/a.md": b"alpha\n"})
    assert daemon.run_authoring_restore(str(tmp_path / "nope")) == 1
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["restored"] == []
    assert "not found" in payload["error"]


def test_restore_is_not_applicable_in_a_checkout(monkeypatch, tmp_path, capsys):
    """A checkout has no update-swapped package data to restore into, and its
    authoring is git-managed — matching the backup half's provenance gate."""
    package = _install_fakes(
        monkeypatch, tmp_path, {"skill-source/a.md": b"alpha\n"}, provenance="checkout"
    )
    backup = tmp_path / "backup" / "skill-source"
    backup.mkdir(parents=True)
    (backup / "a.md").write_bytes(b"edited\n")

    assert daemon.run_authoring_restore(str(tmp_path / "backup")) == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["applicable"] is False
    assert payload["restored"] == []
    # The checkout's file is untouched.
    assert (package / "skill-source" / "a.md").read_bytes() == b"alpha\n"
