"""A ``.gitignore`` the git setup cannot inspect, read, decode or write.

Such a file ends the setup with ``failed``: the file is as it was, nothing is
raised, one warning row says so, and no repository is made, no identity is
written and no initial commit follows. The next setup, once the cause is gone,
sets the workspace up and commits.
"""

from __future__ import annotations

import errno
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from openphysics.capabilities import git as git_module
from openphysics.capabilities.git import ensure_git_workspace_and_initial_commit
from openphysics.project import ProjectPaths
from tests.unit.render.hostile_files import (
    POSIX,
    failing_stat,
    fifo,
    loop,
    needs_enforced_modes,
    needs_posix,
    returns_within,
)

_TEXT_54 = (
    "The project's .gitignore could not be read or written; the git setup is "
    "left unfinished."
)

_USERS_LINES = "mine/\nanother/\n"


class _Log:
    """A logger that keeps what it is told."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str, dict[str, Any]]] = []

    def _keep(self, level: str, event: str, message: str, context: dict[str, Any] | None) -> None:
        self.rows.append((level, event, message, dict(context or {})))

    def warning(self, process: str, event: str, message: str, *, context: Any = None) -> None:
        self._keep("warning", event, message, context)

    def info(self, process: str, event: str, message: str, *, context: Any = None) -> None:
        self._keep("info", event, message, context)

    def warnings(self) -> list[tuple[str, str, str, dict[str, Any]]]:
        return [row for row in self.rows if row[0] == "warning"]


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)


def _project(root: Path) -> ProjectPaths:
    (root / ".openphysics").mkdir(parents=True, exist_ok=True)
    (root / ".openphysics" / "config.json").write_text("{}")
    return ProjectPaths(root)


def _existing_repo(root: Path) -> None:
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=s@s", "-c", "user.name=s",
         "commit", "-q", "--allow-empty", "-m", "base"],
        check=True,
    )


@pytest.fixture()
def hostless(monkeypatch: pytest.MonkeyPatch) -> None:
    """No global or system git config, and no identity in the environment."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(var, raising=False)


def _assert_failed(result: dict[str, Any], log: _Log, reason: str) -> None:
    assert result == {
        "status": "failed",
        "error": f".gitignore could not be read or written ({reason})",
    }
    warnings = log.warnings()
    assert len(warnings) == 1
    _level, event, message, context = warnings[0]
    assert event == "git_workspace_init_failed"
    assert message == _TEXT_54
    assert context["error"] == reason


def test_a_gitignore_whose_stat_fails_fails_the_setup_and_makes_no_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _project(tmp_path)
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text(_USERS_LINES, encoding="utf-8")
    failing_stat(monkeypatch, gitignore)
    log = _Log()

    result = ensure_git_workspace_and_initial_commit(paths, logger=log)

    _assert_failed(result, log, "Input/output error")
    monkeypatch.undo()
    assert gitignore.read_text(encoding="utf-8") == _USERS_LINES
    assert not (tmp_path / ".git").exists()


def test_a_gitignore_that_is_no_utf8_fails_the_setup_with_the_decoders_own_text(
    tmp_path: Path,
) -> None:
    paths = _project(tmp_path)
    gitignore = tmp_path / ".gitignore"
    gitignore.write_bytes(b"\xffmine/\n")
    log = _Log()

    result = ensure_git_workspace_and_initial_commit(paths, logger=log)

    try:
        b"\xffmine/\n".decode("utf-8")
    except UnicodeDecodeError as exc:
        reason = str(exc)
    _assert_failed(result, log, reason)
    assert gitignore.read_bytes() == b"\xffmine/\n"
    assert not (tmp_path / ".git").exists()


@needs_enforced_modes
def test_a_gitignore_that_may_not_be_read_fails_the_setup(tmp_path: Path) -> None:
    paths = _project(tmp_path)
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text(_USERS_LINES, encoding="utf-8")
    gitignore.chmod(0)
    log = _Log()
    try:
        result = ensure_git_workspace_and_initial_commit(paths, logger=log)
    finally:
        gitignore.chmod(0o644)

    _assert_failed(result, log, "Permission denied")
    assert gitignore.read_text(encoding="utf-8") == _USERS_LINES
    assert not (tmp_path / ".git").exists()


@needs_enforced_modes
def test_a_gitignore_that_lacks_a_pattern_and_may_not_be_written_fails_the_setup(
    tmp_path: Path,
) -> None:
    paths = _project(tmp_path)
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text(_USERS_LINES, encoding="utf-8")
    gitignore.chmod(0o444)
    log = _Log()
    try:
        result = ensure_git_workspace_and_initial_commit(paths, logger=log)
    finally:
        gitignore.chmod(0o644)

    _assert_failed(result, log, "Permission denied")
    assert gitignore.read_text(encoding="utf-8") == _USERS_LINES
    assert not (tmp_path / ".git").exists()


def test_a_write_that_fails_after_the_open_leaves_the_lines_that_were_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _project(tmp_path)
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text(_USERS_LINES, encoding="utf-8")
    real_open = open

    class _FullDisk:
        def __init__(self, handle: Any) -> None:
            self._handle = handle

        def __enter__(self) -> "_FullDisk":
            return self

        def __exit__(self, *exc: Any) -> None:
            self._handle.close()

        def write(self, text: str) -> int:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(gitignore))

    def opening(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        handle = real_open(file, mode, *args, **kwargs)
        if os.fspath(file) == str(gitignore) and "a" in mode:
            return _FullDisk(handle)
        return handle

    monkeypatch.setattr(git_module, "open", opening, raising=False)
    log = _Log()

    result = ensure_git_workspace_and_initial_commit(paths, logger=log)

    _assert_failed(result, log, "No space left on device")
    assert gitignore.read_text(encoding="utf-8") == _USERS_LINES
    assert not (tmp_path / ".git").exists()


def test_a_write_that_fails_after_half_is_cut_back_to_the_lines_that_were_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _project(tmp_path)
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text(_USERS_LINES, encoding="utf-8")
    real_open = open
    written: list[str] = []

    class _FullDiskAfterHalf:
        def __init__(self, handle: Any) -> None:
            self._handle = handle

        def __enter__(self) -> "_FullDiskAfterHalf":
            return self

        def __exit__(self, *exc: Any) -> None:
            self._handle.close()

        def write(self, text: str) -> int:
            half = text[: len(text) // 2]
            self._handle.write(half)
            self._handle.flush()
            written.append(half)
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(gitignore))

    def opening(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        handle = real_open(file, mode, *args, **kwargs)
        if os.fspath(file) == str(gitignore) and "a" in mode:
            return _FullDiskAfterHalf(handle)
        return handle

    monkeypatch.setattr(git_module, "open", opening, raising=False)
    log = _Log()

    result = ensure_git_workspace_and_initial_commit(paths, logger=log)

    _assert_failed(result, log, "No space left on device")
    assert written and written[0]
    assert gitignore.read_text(encoding="utf-8") == _USERS_LINES
    assert not (tmp_path / ".git").exists()


@pytest.mark.skipif(not POSIX, reason="named pipes are POSIX here")
@pytest.mark.parametrize("kind", ["fifo", "directory"])
def test_something_that_is_no_regular_file_fails_the_setup_and_is_not_opened(
    tmp_path: Path, kind: str
) -> None:
    paths = _project(tmp_path)
    gitignore = tmp_path / ".gitignore"
    if kind == "fifo":
        fifo(gitignore)
    else:
        gitignore.mkdir()
    log = _Log()

    result = returns_within(
        10, lambda: ensure_git_workspace_and_initial_commit(paths, logger=log)
    )

    _assert_failed(result, log, "not a regular file")
    assert not (tmp_path / ".git").exists()


def test_in_a_repository_that_was_there_a_failure_writes_no_identity_and_makes_no_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hostless: None
) -> None:
    _existing_repo(tmp_path)
    paths = _project(tmp_path)
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text(_USERS_LINES, encoding="utf-8")
    failing_stat(monkeypatch, gitignore)
    log = _Log()

    result = ensure_git_workspace_and_initial_commit(paths, logger=log)

    _assert_failed(result, log, "Input/output error")
    monkeypatch.undo()
    assert gitignore.read_text(encoding="utf-8") == _USERS_LINES
    assert _git(tmp_path, "config", "--local", "--get", "user.name").stdout == ""
    assert _git(tmp_path, "rev-list", "--count", "HEAD").stdout.strip() == "1"


def test_after_the_cause_is_gone_the_next_setup_sets_up_and_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _project(tmp_path)
    gitignore = tmp_path / ".gitignore"
    gitignore.write_text(_USERS_LINES, encoding="utf-8")
    with monkeypatch.context() as patched:
        failing_stat(patched, gitignore)
        failed = ensure_git_workspace_and_initial_commit(paths, logger=_Log())
    assert failed["status"] == "failed"

    result = ensure_git_workspace_and_initial_commit(paths, logger=_Log())

    assert result["status"] == "initialized"
    assert result["initial_commit"]["status"] == "committed"
    written = gitignore.read_text(encoding="utf-8")
    assert written.startswith(_USERS_LINES)
    assert ".venv/" in written


def _unwritable_root(root: Path) -> tuple[Path, Callable[[], None]]:
    """A root that may not be written: no ``.gitignore`` can be made in it."""
    root.chmod(0o555)
    return root / ".gitignore", lambda: root.chmod(0o755)


def _loop_at_gitignore(root: Path) -> tuple[Path, Callable[[], None]]:
    return loop(root / ".gitignore"), lambda: None


def _dangling_into_a_missing_folder(root: Path) -> tuple[Path, Callable[[], None]]:
    gitignore = root / ".gitignore"
    gitignore.symlink_to(root / "gone" / ".gitignore")
    return gitignore, lambda: None


_NOT_THERE_AND_NOT_WRITABLE = [
    pytest.param(_unwritable_root, errno.EACCES, marks=needs_enforced_modes, id="unwritable-root"),
    pytest.param(_loop_at_gitignore, errno.ELOOP, marks=needs_posix, id="loop"),
    pytest.param(_dangling_into_a_missing_folder, errno.ENOENT, marks=needs_posix, id="dangling"),
]


@pytest.mark.parametrize(("make", "error"), _NOT_THERE_AND_NOT_WRITABLE)
@pytest.mark.parametrize("in_repository", [False, True], ids=["no-repository", "repository"])
def test_a_gitignore_that_is_not_there_and_cannot_be_written_fails_the_setup(
    tmp_path: Path, hostless: None, make, error: int, in_repository: bool
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    if in_repository:
        _existing_repo(root)
    paths = _project(root)
    log = _Log()
    gitignore, restore = make(root)
    try:
        result = ensure_git_workspace_and_initial_commit(paths, logger=log)
    finally:
        restore()

    _assert_failed(result, log, os.strerror(error))
    assert not os.path.isfile(gitignore)
    if in_repository:
        assert _git(root, "rev-list", "--count", "HEAD").stdout.strip() == "1"
        assert _git(root, "config", "--local", "--get", "user.name").stdout == ""
    else:
        assert not (root / ".git").exists()


def test_a_gitignore_with_nothing_at_the_path_is_written_as_today(tmp_path: Path) -> None:
    paths = _project(tmp_path)

    result = ensure_git_workspace_and_initial_commit(paths, logger=_Log())

    assert result["status"] == "initialized"
    assert result["initial_commit"]["status"] == "committed"
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == git_module._GITIGNORE_TEMPLATE
