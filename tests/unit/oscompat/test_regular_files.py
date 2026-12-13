"""The opening of a regular file without blocking, and the answer to what a
path is (`oscompat/regular_files.py`).

Nothing but a regular file is opened, for a read or for a write, as the path
itself or as a link's target; nothing waits on a pipe; a write truncates
nothing before its descriptor has been tested; a descriptor the opening
refuses is closed; the handle it returns is blocking; where the platform has
no `O_NONBLOCK`, the test of the path alone keeps a pipe or a device from
being opened; a write empties nothing; and the kind answer neither raises nor
opens.
"""

from __future__ import annotations

import errno
import os
import socket
import stat
import sys
from pathlib import Path

import pytest

from openphysics.oscompat import regular_files
from openphysics.oscompat.regular_files import (
    ABSENT,
    DIRECTORY,
    FILE,
    OTHER,
    UNREADABLE,
    NotRegularFileError,
    open_regular_file,
    path_kind,
)

_SHARING_TESTS = Path(__file__).resolve().parents[1] / "sharing"
if str(_SHARING_TESTS) not in sys.path:
    sys.path.insert(0, str(_SHARING_TESTS))

from read_spies import Reads, count_opens, named_pipe, returns_within  # noqa: E402

_POSIX = os.name == "posix"
_ROOT = _POSIX and os.geteuid() == 0


def _socket_at(path: Path) -> socket.socket:
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(os.fspath(path))
    return server


def _read(path: Path) -> bytes:
    handle, _opened = open_regular_file(path)
    with handle:
        return handle.read()


def _write(path: Path, data: bytes) -> None:
    """Write ``data`` as the open's caller does: over the file from its start,
    then cut to its length."""
    handle, _opened = open_regular_file(path, write=True)
    with handle:
        handle.write(data)
        handle.truncate(len(data))


_FD_DIR = next((Path(d) for d in ("/proc/self/fd", "/dev/fd") if Path(d).is_dir()), None)


def _descriptors() -> set[str]:
    """The process's open descriptors, by number."""
    assert _FD_DIR is not None
    return set(os.listdir(_FD_DIR))


def test_the_handle_is_blocking_for_a_read_and_for_a_write(tmp_path: Path) -> None:
    path = tmp_path / "file"
    path.write_bytes(b"content")
    for write in (False, True):
        handle, _opened = open_regular_file(path, write=write)
        with handle:
            assert os.get_blocking(handle.fileno()) is True


def test_a_regular_file_is_read_with_what_its_descriptor_reported(tmp_path: Path) -> None:
    path = tmp_path / "file"
    path.write_bytes(b"content")
    handle, opened = open_regular_file(path)
    with handle:
        assert handle.read() == b"content"
    assert stat.S_ISREG(opened.st_mode)
    assert opened.st_size == len(b"content")
    assert opened.st_ino == path.stat().st_ino


def test_a_write_opens_a_regular_file_in_place_and_empties_nothing(tmp_path: Path) -> None:
    path = tmp_path / "file"
    path.write_bytes(b"a longer content")
    before = path.stat().st_ino
    handle, _opened = open_regular_file(path, write=True)
    with handle:
        assert path.read_bytes() == b"a longer content"
        handle.write(b"short")
    assert path.read_bytes() == b"shortger content"
    assert path.stat().st_ino == before


def test_an_absent_file_is_not_found_for_a_read_and_created_for_a_write(
    tmp_path: Path,
) -> None:
    path = tmp_path / "absent"
    with pytest.raises(FileNotFoundError):
        open_regular_file(path)
    umask = os.umask(0o022)
    os.umask(umask)
    _write(path, b"new")
    assert path.read_bytes() == b"new"
    if _POSIX:
        assert stat.S_IMODE(path.stat().st_mode) == 0o666 & ~umask


def test_a_path_under_a_file_is_not_a_directory(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x")
    for write in (False, True):
        with pytest.raises(NotADirectoryError):
            open_regular_file(tmp_path / "file" / "child", write=write)


def test_a_directory_is_not_a_regular_file(tmp_path: Path) -> None:
    for write in (False, True):
        with pytest.raises(NotRegularFileError) as raised:
            open_regular_file(tmp_path, write=write)
        assert raised.value.errno == errno.EINVAL
        assert raised.value.strerror == "not a regular file"


@pytest.mark.skipif(not _POSIX, reason="named pipes and links are POSIX here")
@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("write", [False, True])
def test_a_named_pipe_is_refused_unopened_and_nothing_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linked: bool, write: bool
) -> None:
    pipe = named_pipe(tmp_path / "pipe")
    path = pipe
    if linked:
        path = tmp_path / "link"
        path.symlink_to(pipe)
    reads = Reads()
    count_opens(monkeypatch, path, reads)
    with pytest.raises(NotRegularFileError):
        returns_within(5, lambda: open_regular_file(path, write=write))
    assert reads.opens == 0
    assert stat.S_ISFIFO(os.lstat(pipe).st_mode)


@pytest.mark.skipif(not _POSIX, reason="unix sockets are POSIX here")
@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("write", [False, True])
def test_a_socket_is_refused_unopened(
    tmp_path: Path, linked: bool, write: bool
) -> None:
    target = tmp_path / "s"
    server = _socket_at(target)
    try:
        path = target
        if linked:
            path = tmp_path / "link"
            path.symlink_to(target)
        with pytest.raises(NotRegularFileError):
            returns_within(5, lambda: open_regular_file(path, write=write))
        assert stat.S_ISSOCK(os.lstat(target).st_mode)
    finally:
        server.close()


@pytest.mark.skipif(not Path("/dev/zero").exists(), reason="needs /dev/zero")
@pytest.mark.parametrize("write", [False, True])
def test_a_link_to_a_device_is_refused_without_opening_the_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write: bool
) -> None:
    link = tmp_path / "zero"
    link.symlink_to("/dev/zero")
    reads = Reads()
    count_opens(monkeypatch, link, reads)
    with pytest.raises(NotRegularFileError):
        returns_within(5, lambda: open_regular_file(link, write=write))
    assert reads.opens == 0


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_a_link_to_a_regular_file_is_followed_and_kept(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_bytes(b"before")
    inode = target.stat().st_ino
    link = tmp_path / "link"
    link.symlink_to(target)
    assert _read(link) == b"before"
    _write(link, b"after")
    assert link.is_symlink()
    assert target.read_bytes() == b"after"
    assert target.stat().st_ino == inode


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_a_link_loop_is_the_operating_systems_refusal(tmp_path: Path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    first.symlink_to(second)
    second.symlink_to(first)
    for write in (False, True):
        with pytest.raises(OSError) as raised:
            open_regular_file(first, write=write)
        assert raised.value.errno == errno.ELOOP
        assert not isinstance(raised.value, NotRegularFileError)


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_a_dangling_link_is_absent_for_a_read_and_created_through_for_a_write(
    tmp_path: Path,
) -> None:
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "target")
    with pytest.raises(FileNotFoundError):
        open_regular_file(link)
    _write(link, b"through")
    assert link.is_symlink()
    assert (tmp_path / "target").read_bytes() == b"through"


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_a_dangling_link_into_a_missing_directory_is_not_created(tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "missing" / "target")
    with pytest.raises(FileNotFoundError):
        open_regular_file(link, write=True)
    assert not (tmp_path / "missing").exists()


@pytest.mark.skipif(not _POSIX or _ROOT, reason="needs a directory the user cannot search")
def test_a_path_in_a_directory_that_cannot_be_searched_is_refused(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "file").write_text("x")
    link = tmp_path / "link"
    link.symlink_to(locked / "file")
    locked.chmod(0)
    try:
        for path in (locked / "file", link):
            for write in (False, True):
                with pytest.raises(PermissionError):
                    open_regular_file(path, write=write)
    finally:
        locked.chmod(0o755)
    assert (locked / "file").read_text() == "x"


@pytest.mark.skipif(not _POSIX, reason="named pipes are POSIX here")
def test_a_write_truncates_and_writes_nothing_before_the_descriptor_is_tested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pipe swapped in after the path was tested: the open succeeds, since a
    reader holds the pipe, and the descriptor test refuses it with nothing
    written into the pipe."""
    pipe = named_pipe(tmp_path / "pipe")
    reader = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK)
    regular = tmp_path / "regular"
    regular.write_bytes(b"")
    real_stat = os.stat

    def lying(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if os.fspath(path) == os.fspath(pipe):
            return real_stat(regular)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(regular_files.os, "stat", lying)
    try:
        before = _descriptors() if _FD_DIR is not None else None
        with pytest.raises(NotRegularFileError):
            returns_within(5, lambda: open_regular_file(pipe, write=True))
        if before is not None:
            # The descriptor the opening refused is closed.
            assert _descriptors() == before
        monkeypatch.undo()
        try:
            written = os.read(reader, 1)
        except BlockingIOError:
            written = b""
        assert written == b""
    finally:
        os.close(reader)


@pytest.mark.skipif(not Path("/dev/null").exists(), reason="needs /dev/null")
def test_a_device_swapped_in_after_the_path_test_is_let_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the path test is fooled, the descriptor test still refuses a
    device, for a read and for a write."""
    regular = tmp_path / "regular"
    regular.write_bytes(b"")
    real_stat = os.stat

    def lying(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if os.fspath(path) == "/dev/null":
            return real_stat(regular)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(regular_files.os, "stat", lying)
    before = _descriptors() if _FD_DIR is not None else None
    for write in (False, True):
        with pytest.raises(NotRegularFileError):
            returns_within(5, lambda: open_regular_file("/dev/null", write=write))
    if before is not None:
        # Each descriptor the opening refused is closed.
        assert _descriptors() == before


@pytest.mark.skipif(not _POSIX or not Path("/dev/zero").exists(), reason="needs pipes and /dev/zero")
@pytest.mark.parametrize("write", [False, True])
def test_without_o_nonblock_the_path_test_alone_keeps_a_pipe_or_device_unopened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write: bool
) -> None:
    monkeypatch.setattr(regular_files, "_NONBLOCK", 0)
    pipe = named_pipe(tmp_path / "pipe")
    zero = tmp_path / "zero"
    zero.symlink_to("/dev/zero")
    reads = Reads()
    for path in (pipe, zero, tmp_path):
        count_opens(monkeypatch, path, reads)
    for path in (pipe, zero, tmp_path):
        with pytest.raises(NotRegularFileError):
            returns_within(5, lambda: open_regular_file(path, write=write))
    assert reads.opens == 0
    # A regular file is opened, and its handle is blocking.
    regular = tmp_path / "regular"
    regular.write_bytes(b"content")
    handle, _opened = open_regular_file(regular, write=write)
    with handle:
        assert os.get_blocking(handle.fileno()) is True


# --- what a path is ---------------------------------------------------------


def test_the_kind_of_a_file_a_directory_and_an_absent_path(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x")
    assert path_kind(tmp_path / "file").kind == FILE
    assert path_kind(tmp_path / "file").is_file
    assert path_kind(tmp_path).kind == DIRECTORY
    assert path_kind(tmp_path).is_dir
    absent = path_kind(tmp_path / "absent")
    assert absent.kind == ABSENT and absent.error is None and not absent.exists
    # Under a file: nothing can be there.
    assert path_kind(tmp_path / "file" / "child").kind == ABSENT
    assert path_kind("bad\0name").kind == ABSENT


@pytest.mark.skipif(not _POSIX, reason="named pipes and sockets are POSIX here")
def test_the_kind_of_a_pipe_a_socket_and_a_device_is_other_and_nothing_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipe = named_pipe(tmp_path / "pipe")
    server = _socket_at(tmp_path / "s")
    zero = tmp_path / "zero"
    zero.symlink_to("/dev/zero")
    reads = Reads()
    for path in (pipe, zero):
        count_opens(monkeypatch, path, reads)
    try:
        for path in (pipe, tmp_path / "s", zero):
            answer = returns_within(5, lambda: path_kind(path))
            assert answer.kind == OTHER and answer.exists and answer.error is None
    finally:
        server.close()
    assert reads.opens == 0


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_the_kind_of_a_loop_is_absent_as_a_dangling_link_is(tmp_path: Path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    first.symlink_to(second)
    second.symlink_to(first)
    unreadable: set[Path] = set()
    answer = path_kind(first, unreadable=unreadable)
    assert answer.kind == ABSENT
    assert not answer.exists
    assert answer.error is None
    assert unreadable == set()
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "nowhere")
    assert path_kind(dangling).kind == ABSENT


@pytest.mark.skipif(not _POSIX or _ROOT, reason="needs a directory the user cannot search")
def test_the_kind_of_a_path_that_cannot_be_inspected_carries_the_error(
    tmp_path: Path,
) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    link = tmp_path / "link"
    link.symlink_to(locked / "file")
    locked.chmod(0)
    try:
        unreadable: set[Path] = set()
        for path in (locked / "file", link):
            answer = path_kind(path, unreadable=unreadable)
            assert answer.kind == UNREADABLE
            assert isinstance(answer.error, PermissionError)
            assert answer.error.strerror == "Permission denied"
        assert unreadable == {locked / "file", link}
        # Without a set, nothing is recorded and nothing raises.
        assert path_kind(locked / "file").kind == UNREADABLE
    finally:
        locked.chmod(0o755)
