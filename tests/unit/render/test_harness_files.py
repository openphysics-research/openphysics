"""The harness-file module (`providers/_harness_files.py`) on its own.

Nothing raises; nothing but a regular file is read or written; nothing waits
on a pipe; no read holds more than the bound, whatever size the descriptor
reports; a write goes on until every byte is taken; a "cannot" carries its
kind and the exception behind it; line endings, a byte-order mark and an empty
file are read and written as `read_text` and `write_text` treat them; a write
through a link keeps the link and the target's identity; a path no file can
have is an absent one for a read.

The replacement (`replace_bytes`) leaves the file whole when it fails, keeps a
link a link, a mode its mode and two hard links one file, replaces only a file
that still holds the bytes it was planned from, and is made in place where the
directory or the system refuses the replacement; its dry run
(`replace_refusal`) refuses what it refuses.
"""

from __future__ import annotations

import builtins
import errno
import os
import socket
import stat
import sys
from shutil import which as shutil_which
from pathlib import Path

import pytest

from openphysics.oscompat import regular_files
from openphysics.providers import _harness_files as hf

_SHARING_TESTS = Path(__file__).resolve().parents[1] / "sharing"
if str(_SHARING_TESTS) not in sys.path:
    sys.path.insert(0, str(_SHARING_TESTS))

from read_spies import counting_reads, named_pipe, returns_within  # noqa: E402

from hostile_files import full_after, temporaries  # noqa: E402

_POSIX = os.name == "posix"
_ROOT = _POSIX and os.geteuid() == 0


def _sparse(path: Path, size: int) -> Path:
    with open(path, "wb") as handle:
        handle.truncate(size)
    return path


def _all_calls(path: Path) -> dict[str, object]:
    return {
        "read_bytes": hf.read_bytes(path),
        "read_text": hf.read_text(path),
        "file_hash": hf.file_hash(path),
        "write_bytes": hf.write_bytes(path, b"x"),
        "write_text": hf.write_text(path, "x"),
    }


def test_a_regular_file_is_read_written_and_hashed(tmp_path: Path) -> None:
    import hashlib

    path = tmp_path / "file"
    assert hf.write_text(path, "hello\n") is None
    assert hf.read_text(path) == "hello\n"
    assert hf.read_bytes(path) == b"hello\n"
    assert hf.file_hash(path) == hashlib.sha256(b"hello\n").hexdigest()
    assert hf.write_bytes(path, b"bye") is None
    assert path.read_bytes() == b"bye"


def test_an_absent_file_is_absent_for_a_read_and_created_by_a_write(tmp_path: Path) -> None:
    path = tmp_path / "absent"
    for read in (hf.read_bytes, hf.read_text, hf.file_hash):
        answer = read(path)
        assert isinstance(answer, hf.Cannot) and answer.kind == hf.ABSENT
        assert isinstance(answer.error, FileNotFoundError)
    assert hf.read_bytes(path / "under").kind == hf.ABSENT  # type: ignore[union-attr]
    assert hf.write_text(path, "new") is None
    assert path.read_text() == "new"
    # A write into a directory that is not there is the system's refusal.
    refused = hf.write_text(tmp_path / "missing" / "file", "x")
    assert refused is not None and refused.kind == hf.REFUSED
    assert isinstance(refused.error, FileNotFoundError)


def test_a_directory_is_not_a_regular_file(tmp_path: Path) -> None:
    for name, answer in _all_calls(tmp_path).items():
        assert isinstance(answer, hf.Cannot), name
        assert answer.kind == hf.NOT_REGULAR, name
        assert answer.reason == "not a regular file"
        assert answer.detail == "not a regular file"
        assert isinstance(answer.error, OSError) and answer.error.errno == errno.EINVAL


@pytest.mark.skipif(not _POSIX, reason="named pipes, sockets and links are POSIX here")
@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("what", ["pipe", "socket", "device"])
def test_a_pipe_a_socket_and_a_device_are_not_regular_files_and_nothing_waits(
    tmp_path: Path, linked: bool, what: str
) -> None:
    server = None
    if what == "pipe":
        target = named_pipe(tmp_path / "pipe")
    elif what == "socket":
        target = tmp_path / "s"
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(os.fspath(target))
    else:
        # A device node cannot be made without privilege: a link to one is.
        target = Path("/dev/zero")
        linked = True
    path = target
    if linked:
        path = tmp_path / "link"
        path.symlink_to(target)
    try:
        answers = returns_within(5, lambda: _all_calls(path))
    finally:
        if server is not None:
            server.close()
    for name, answer in answers.items():
        assert isinstance(answer, hf.Cannot), name
        assert answer.kind == hf.NOT_REGULAR, name
    if linked:
        assert path.is_symlink()


def test_a_sparse_file_over_the_bound_is_refused_without_being_read_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _sparse(tmp_path / "big", hf.MAX_BYTES + 1)
    reads = counting_reads(monkeypatch, path)
    for read in (hf.read_bytes, hf.read_text, hf.file_hash):
        answer = read(path)
        assert isinstance(answer, hf.Cannot) and answer.kind == hf.TOO_LARGE
        assert answer.reason == "larger than 16 MiB"
        assert answer.detail == "larger than 16 MiB"
    assert reads.total == 0
    # A file of exactly the bound is read.
    exact = _sparse(tmp_path / "exact", hf.MAX_BYTES)
    assert hf.read_bytes(exact) == b"\0" * hf.MAX_BYTES
    assert isinstance(hf.file_hash(exact), str)


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_a_link_to_a_sparse_file_over_the_bound_is_refused(tmp_path: Path) -> None:
    target = _sparse(tmp_path / "big", 4 * hf.MAX_BYTES)
    link = tmp_path / "link"
    link.symlink_to(target)
    for read in (hf.read_bytes, hf.read_text, hf.file_hash):
        answer = read(link)
        assert isinstance(answer, hf.Cannot) and answer.kind == hf.TOO_LARGE


@pytest.mark.skipif(not Path("/proc/self/maps").is_file(), reason="needs procfs")
def test_a_kernel_file_that_reports_size_0_is_read_up_to_the_bound() -> None:
    # Size 0 by its descriptor, and not empty: the bound is read from the
    # stream, not trusted from the size.
    data = hf.read_bytes(Path("/proc/self/maps"))
    assert isinstance(data, bytes) and data


def test_a_file_that_is_not_utf8_is_not_utf8_with_the_codecs_message(tmp_path: Path) -> None:
    path = tmp_path / "latin"
    path.write_bytes(b"caf\xe9\n")
    answer = hf.read_text(path)
    assert isinstance(answer, hf.Cannot) and answer.kind == hf.NOT_UTF8
    assert isinstance(answer.error, UnicodeDecodeError)
    try:
        path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        assert answer.reason == answer.detail == str(exc)
    assert "'utf-8' codec can't decode" in answer.reason
    assert hf.read_bytes(path) == b"caf\xe9\n"


def test_a_text_that_cannot_be_encoded_is_refused_unwritten(tmp_path: Path) -> None:
    path = tmp_path / "file"
    path.write_text("kept")
    answer = hf.write_text(path, "\ud800")
    assert answer is not None and answer.kind == hf.NOT_UTF8
    assert path.read_text() == "kept"


@pytest.mark.parametrize(
    "raw",
    [
        b"one\r\ntwo\r\n",
        b"one\rtwo\r",
        b"mixed\r\nlone\rplain\n",
        b"\xef\xbb\xbfmarked\r\nfile\n",
        b"",
    ],
    ids=["crlf", "lone_cr", "mixed", "bom", "empty"],
)
def test_line_endings_are_read_and_written_as_read_text_and_write_text_treat_them(
    tmp_path: Path, raw: bytes
) -> None:
    path = tmp_path / "file"
    path.write_bytes(raw)
    assert hf.read_text(path) == path.read_text(encoding="utf-8")
    assert hf.read_bytes(path) == raw
    text = "first\nsecond\r\nthird\r"
    expected = tmp_path / "expected"
    expected.write_text(text, encoding="utf-8")
    assert hf.write_text(path, text) is None
    assert path.read_bytes() == expected.read_bytes()


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_a_write_through_a_link_keeps_the_link_and_the_targets_identity(
    tmp_path: Path,
) -> None:
    target = tmp_path / "target"
    target.write_text("a much longer original content")
    target.chmod(0o640)
    before = target.stat()
    link = tmp_path / "link"
    link.symlink_to(target)
    assert hf.write_text(link, "new") is None
    after = target.stat()
    assert link.is_symlink()
    assert target.read_text() == "new"
    assert (after.st_ino, after.st_dev, after.st_mode) == (
        before.st_ino,
        before.st_dev,
        before.st_mode,
    )
    # A dangling link whose directory exists is created through.
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "made")
    assert hf.read_bytes(dangling).kind == hf.ABSENT  # type: ignore[union-attr]
    assert hf.write_text(dangling, "made") is None
    assert dangling.is_symlink() and (tmp_path / "made").read_text() == "made"


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_a_link_loop_is_absent_for_a_read_and_refused_for_a_write(tmp_path: Path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    first.symlink_to(second)
    second.symlink_to(first)
    answers = _all_calls(first)
    for name in ("read_bytes", "read_text", "file_hash"):
        answer = answers[name]
        assert isinstance(answer, hf.Cannot) and answer.kind == hf.ABSENT, name
        assert isinstance(answer.error, OSError) and answer.error.errno == errno.ELOOP
    for name in ("write_bytes", "write_text"):
        answer = answers[name]
        assert isinstance(answer, hf.Cannot) and answer.kind == hf.REFUSED, name
        assert isinstance(answer.error, OSError) and answer.error.errno == errno.ELOOP
        assert answer.reason == os.strerror(errno.ELOOP)
    assert hf.kind(first).kind == hf.ABSENT
    assert first.is_symlink() and second.is_symlink()


@pytest.mark.skipif(not _POSIX or _ROOT, reason="needs a directory the user cannot search")
def test_a_path_in_a_directory_that_cannot_be_searched_carries_the_error(
    tmp_path: Path,
) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "file").write_text("x")
    link = tmp_path / "link"
    link.symlink_to(locked / "file")
    locked.chmod(0)
    try:
        for path in (locked / "file", link):
            for name, answer in _all_calls(path).items():
                assert isinstance(answer, hf.Cannot) and answer.kind == hf.REFUSED, name
                assert isinstance(answer.error, PermissionError)
                assert answer.reason == "Permission denied"
                assert answer.detail == str(answer.error)
            probe = hf.kind(path)
            assert probe.kind == hf.UNREADABLE
            assert isinstance(probe.error, PermissionError)
    finally:
        locked.chmod(0o755)
    assert (locked / "file").read_text() == "x"


@pytest.mark.skipif(not _POSIX or _ROOT, reason="needs a file the user cannot write")
def test_a_file_that_cannot_be_written_raises_its_error_from_the_raising_write(
    tmp_path: Path,
) -> None:
    path = tmp_path / "file"
    path.write_text("kept")
    path.chmod(0o444)
    with pytest.raises(PermissionError):
        hf.write_text_or_raise(path, "new")
    with pytest.raises(OSError) as raised:
        hf.write_text_or_raise(tmp_path, "new")
    assert raised.value.strerror == "not a regular file"
    assert path.read_text() == "kept"


def test_the_kind_answer_is_the_oscompat_one(tmp_path: Path) -> None:
    assert hf.kind(tmp_path).kind == hf.DIRECTORY
    assert hf.kind(tmp_path / "absent").kind == "absent"
    (tmp_path / "f").write_text("")
    assert hf.kind(tmp_path / "f").is_file


def test_a_cannot_gives_an_oserror_for_a_caller_that_raises(tmp_path: Path) -> None:
    path = tmp_path / "latin"
    path.write_bytes(b"\xff")
    not_utf8 = hf.read_text(path)
    assert isinstance(not_utf8, hf.Cannot)
    error = not_utf8.as_oserror()
    assert isinstance(error, OSError) and error.strerror == str(not_utf8.error)
    absent = hf.read_bytes(tmp_path / "absent")
    assert isinstance(absent, hf.Cannot) and absent.as_oserror() is absent.error


class _Endless:
    """A handle that never ends, counting what it is asked for."""

    def __init__(self) -> None:
        self.asked = 0

    def __enter__(self) -> "_Endless":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        assert size is not None and size > 0, "an unbounded read"
        self.asked += size
        return b"\0" * size


@pytest.mark.parametrize("reported", [0, hf.MAX_BYTES], ids=["size_0", "size_at_the_bound"])
@pytest.mark.parametrize("read", ["read_bytes", "read_text", "file_hash"])
def test_the_bound_is_held_in_the_stream_whatever_size_the_descriptor_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reported: int, read: str
) -> None:
    handle = _Endless()
    opened = os.stat_result((0o100644, 0, 0, 1, 0, 0, reported, 0, 0, 0))
    monkeypatch.setattr(hf, "open_regular_file", lambda path, write=False: (handle, opened))
    answer = returns_within(30, lambda: getattr(hf, read)(tmp_path / "endless"))
    assert isinstance(answer, hf.Cannot) and answer.kind == hf.TOO_LARGE
    assert handle.asked == hf.MAX_BYTES + 1


class _Partial:
    """A write handle that takes at most ``step`` bytes of what it is given."""

    def __init__(self, step: int) -> None:
        self.step = step
        self.taken = bytearray()
        self.cut: int | None = None

    def __enter__(self) -> "_Partial":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def write(self, data: memoryview) -> int:
        piece = bytes(data[: self.step])
        self.taken += piece
        return len(piece)

    def truncate(self, size: int) -> int:
        self.cut = size
        return size


@pytest.mark.parametrize("write", ["write_bytes", "write_text"])
def test_a_write_goes_on_until_a_handle_that_takes_part_has_taken_every_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write: str
) -> None:
    handle = _Partial(3)
    opened = os.stat_result((0o100644, 0, 0, 1, 0, 0, 0, 0, 0, 0))
    monkeypatch.setattr(hf, "open_regular_file", lambda path, write=False: (handle, opened))
    data = "ten bytes!" * 7
    payload = data.encode("utf-8") if write == "write_bytes" else data
    assert getattr(hf, write)(tmp_path / "file", payload) is None
    assert bytes(handle.taken) == data.encode("utf-8")
    assert handle.cut == len(data)


def test_a_path_with_a_nul_is_absent_for_a_read_and_refused_for_a_write() -> None:
    for read in (hf.read_bytes, hf.read_text, hf.file_hash):
        answer = read("a\0b")
        assert isinstance(answer, hf.Cannot) and answer.kind == hf.ABSENT, read
        assert isinstance(answer.error, OSError) and answer.error.errno == errno.EINVAL
    for write in (hf.write_bytes, hf.write_text):
        refused = write("a\0b", "x" if write is hf.write_text else b"x")  # type: ignore[operator]
        assert isinstance(refused, hf.Cannot) and refused.kind == hf.REFUSED, write
    assert hf.kind("a\0b").kind == hf.ABSENT


# --- the link itself: is it one, are two paths one, removing one -------------


def _links(tmp_path: Path) -> dict[str, Path]:
    """A link of each shape beside a file and a directory that are none."""
    directory = tmp_path / "directory"
    directory.mkdir()
    (directory / "inside.txt").write_text("kept")
    file = tmp_path / "file"
    file.write_text("kept")
    links = {
        "to_a_directory": tmp_path / "to_a_directory",
        "to_a_file": tmp_path / "to_a_file",
        "dangling": tmp_path / "dangling",
        "loop": tmp_path / "loop",
    }
    links["to_a_directory"].symlink_to(directory)
    links["to_a_file"].symlink_to(file)
    links["dangling"].symlink_to(tmp_path / "nothing")
    links["loop"].symlink_to(tmp_path / "loop.partner")
    (tmp_path / "loop.partner").symlink_to(links["loop"])
    return links


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_a_link_of_every_shape_is_a_link_and_nothing_else_is(tmp_path: Path) -> None:
    for name, link in _links(tmp_path).items():
        assert hf.is_link(link), name
    for path in (tmp_path / "file", tmp_path / "directory", tmp_path / "absent"):
        assert not hf.is_link(path), path
    assert not hf.is_link("a\0b")


def test_a_junction_is_a_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    junction = tmp_path / "junction"
    junction.mkdir()
    monkeypatch.setattr(os.path, "isjunction", lambda path: Path(path) == junction)
    assert hf.is_link(junction)
    assert not hf.is_link(tmp_path)


@pytest.mark.skipif(not _POSIX or _ROOT, reason="needs a directory the user cannot search")
def test_the_two_questions_and_the_removal_raise_nothing_in_a_directory_that_cannot_be_searched(
    tmp_path: Path,
) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    links = _links(locked)
    paths = [*links.values(), locked / "file", locked / "directory", locked / "absent"]
    locked.chmod(0)
    try:
        for path in paths:
            assert hf.is_link(path) is False, path
            assert hf.same_file(path, path.parent) is False, path
            assert hf.same_file(path, tmp_path) is False, path
            assert hf.identity(path) is None, path
            assert isinstance(hf.remove_link(path), PermissionError), path
    finally:
        locked.chmod(0o755)
    for link in links.values():
        assert link.is_symlink()


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_two_names_of_one_file_or_directory_are_one(tmp_path: Path) -> None:
    file = tmp_path / "file"
    file.write_text("x")
    directory = tmp_path / "directory"
    directory.mkdir()
    forward = tmp_path / "forward"
    forward.symlink_to(file)
    chain = tmp_path / "chain"
    chain.symlink_to(forward)
    to_directory = tmp_path / "to_directory"
    to_directory.symlink_to(directory)
    hard = tmp_path / "hard"
    os.link(file, hard)
    for first, second in (
        (forward, file),
        (file, forward),
        (chain, file),
        (file, chain),
        (hard, file),
        (hard, chain),
        (to_directory, directory),
        (directory, to_directory),
        (file, file),
    ):
        assert hf.same_file(first, second), (first, second)
        assert hf.identity(first) == hf.identity(second) is not None, (first, second)
    other = tmp_path / "other"
    other.write_text("x")
    assert not hf.same_file(file, other)
    assert hf.identity(file) != hf.identity(other)
    assert not hf.same_file(file, directory)
    assert not hf.same_file(file, tmp_path / "absent")
    assert not hf.same_file(tmp_path / "absent", tmp_path / "also-absent")
    assert hf.identity(tmp_path / "absent") is None
    # A link to a file that is not there yet leads where that file will be.
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "later")
    assert hf.same_file(dangling, tmp_path / "later")
    assert not hf.same_file("a\0b", file)
    assert hf.identity("a\0b") is None


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_removing_a_link_removes_the_link_and_leaves_its_target(tmp_path: Path) -> None:
    links = _links(tmp_path)
    for name, link in links.items():
        assert hf.remove_link(link) is None, name
        assert not os.path.lexists(link), name
    assert (tmp_path / "directory" / "inside.txt").read_text() == "kept"
    assert (tmp_path / "file").read_text() == "kept"
    assert (tmp_path / "loop.partner").is_symlink()


def test_a_junction_is_removed_as_an_empty_directory_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A real directory stands in for the junction: unlinking it would fail, so
    # its removal is the directory removal's.
    junction = tmp_path / "junction"
    junction.mkdir()
    monkeypatch.setattr(os.path, "isjunction", lambda path: Path(path) == junction)
    assert hf.remove_link(junction) is None
    assert not junction.exists()
    monkeypatch.setattr(os.path, "isjunction", lambda path: False)
    junction.mkdir()
    assert isinstance(hf.remove_link(junction), OSError)
    assert junction.is_dir()


@pytest.mark.skipif(not _POSIX or _ROOT, reason="needs a directory the user cannot write")
def test_a_link_that_cannot_be_removed_answers_the_error_and_stays(tmp_path: Path) -> None:
    held = tmp_path / "held"
    held.mkdir()
    link = held / "link"
    link.symlink_to(tmp_path)
    held.chmod(0o555)
    try:
        error = hf.remove_link(link)
    finally:
        held.chmod(0o755)
    assert isinstance(error, PermissionError)
    assert link.is_symlink()
    nul = hf.remove_link("a\0b")
    assert isinstance(nul, OSError) and nul.errno == errno.EINVAL


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_on_a_file_system_that_reports_no_inode_the_questions_go_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "file"
    file.write_text("x")
    link = tmp_path / "link"
    link.symlink_to(file)
    hard = tmp_path / "hard"
    os.link(file, hard)
    real_stat = os.stat

    def no_inode(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        found = real_stat(path, *args, **kwargs)
        fields = list(found)
        fields[1] = 0
        return os.stat_result(fields)

    monkeypatch.setattr(os, "stat", no_inode)
    assert hf.identity(file) is None
    assert hf.identities([file, link, hard]) == set()
    # Two names of one file are then one only where they resolve to one path.
    assert hf.same_file(link, file)
    assert not hf.same_file(hard, file)
    assert not hf.same_file(file, tmp_path)


# --- the replacement --------------------------------------------------------

_ORIGINAL = b"# the person's file\r\nwith their own line endings\r\n" * 2


def _original(path: Path, mode: int = 0o640) -> Path:
    path.write_bytes(_ORIGINAL)
    path.chmod(mode)
    return path


def _now(path: Path) -> bytes | None:
    """The bytes a replacement of ``path`` is planned from: the regular
    file's, and ``None`` where there is none to read."""
    data = hf.read_bytes(path)
    return None if isinstance(data, hf.Cannot) else data


def test_a_replacement_lands_whole_through_a_new_file(tmp_path: Path) -> None:
    path = _original(tmp_path / "file")
    before = path.stat()
    assert hf.replace_bytes(path, b"new\r\n", expected=_ORIGINAL) is None
    after = path.stat()
    assert path.read_bytes() == b"new\r\n"
    assert after.st_ino != before.st_ino
    assert temporaries(tmp_path) == []


def test_a_write_that_fails_partway_leaves_the_file_and_no_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _original(tmp_path / "file")
    full_after(monkeypatch, 12)
    answer = hf.replace_bytes(path, b"x" * 81, expected=_ORIGINAL)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.kind == hf.REFUSED
    assert isinstance(answer.error, OSError) and answer.error.errno == errno.ENOSPC
    assert path.read_bytes() == _ORIGINAL
    assert temporaries(tmp_path) == []


def test_a_full_disk_at_the_temporary_files_creation_is_the_answer_with_nothing_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _original(tmp_path / "file")
    real_open = os.open

    def full(file, flags, *args, **kwargs):  # type: ignore[no-untyped-def]
        if flags & os.O_EXCL:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), file)
        return real_open(file, flags, *args, **kwargs)

    in_place: list[object] = []
    monkeypatch.setattr(os, "open", full)
    monkeypatch.setattr(hf, "write_bytes", lambda *args: in_place.append(args))
    answer = hf.replace_bytes(path, b"new", expected=_ORIGINAL)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.kind == hf.REFUSED
    assert answer.error.errno == errno.ENOSPC  # type: ignore[union-attr]
    assert in_place == []
    assert path.read_bytes() == _ORIGINAL
    assert temporaries(tmp_path) == []


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_a_link_stays_a_link_and_its_target_is_replaced(tmp_path: Path) -> None:
    target = _original(tmp_path / "target")
    link = tmp_path / "link"
    link.symlink_to("target")
    before = target.stat()
    assert hf.replace_bytes(link, b"new", expected=_ORIGINAL) is None
    assert link.is_symlink() and os.readlink(link) == "target"
    assert target.read_bytes() == b"new"
    assert target.stat().st_ino != before.st_ino
    assert temporaries(tmp_path) == []


@pytest.mark.skipif(not _POSIX, reason="links are POSIX here")
def test_a_link_that_leads_nowhere_has_its_target_created(tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "made")
    assert hf.replace_refusal(link) is None
    assert hf.replace_bytes(link, b"made", expected=None) is None
    assert link.is_symlink()
    assert (tmp_path / "made").read_bytes() == b"made"


def _hostile(tmp_path: Path, what: str) -> Path:
    path = tmp_path / what
    if what == "loop":
        path.symlink_to("loop.partner")
        (tmp_path / "loop.partner").symlink_to("loop")
    elif what == "fifo":
        named_pipe(path)
    elif what == "directory":
        path.mkdir()
    return path


@pytest.mark.skipif(not _POSIX, reason="named pipes and links are POSIX here")
@pytest.mark.parametrize(
    ("what", "kind", "code"),
    [
        ("loop", hf.REFUSED, errno.ELOOP),
        ("fifo", hf.NOT_REGULAR, errno.EINVAL),
        ("directory", hf.NOT_REGULAR, errno.EINVAL),
    ],
)
def test_a_loop_a_fifo_and_a_directory_are_refused_and_left(
    tmp_path: Path, what: str, kind: str, code: int
) -> None:
    path = _hostile(tmp_path, what)
    before = os.lstat(path)
    answer = returns_within(30, lambda: hf.replace_bytes(path, b"x", expected=None))
    refusal = hf.replace_refusal(path)
    for each in (answer, refusal):
        assert isinstance(each, hf.Cannot) and each.kind == kind, each
        assert isinstance(each.error, OSError) and each.error.errno == code
    after = os.lstat(path)
    assert (after.st_ino, after.st_mode) == (before.st_ino, before.st_mode)
    assert temporaries(tmp_path) == []


@pytest.mark.skipif(not _POSIX or _ROOT, reason="needs a file the user cannot write")
def test_a_read_only_file_is_refused_and_left(tmp_path: Path) -> None:
    path = _original(tmp_path / "file", mode=0o444)
    before = path.stat()
    for answer in (hf.replace_refusal(path), hf.replace_bytes(path, b"new", expected=_ORIGINAL)):
        assert isinstance(answer, hf.Cannot) and answer.kind == hf.REFUSED
        assert isinstance(answer.error, PermissionError)
    after = path.stat()
    assert path.read_bytes() == _ORIGINAL
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert temporaries(tmp_path) == []


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
def test_a_file_with_two_hard_links_stays_one_file_under_both_names(tmp_path: Path) -> None:
    path = _original(tmp_path / "file")
    other = tmp_path / "other"
    os.link(path, other)
    assert hf.replace_refusal(other) is None
    assert hf.replace_bytes(other, b"new", expected=_ORIGINAL) is None
    assert path.read_bytes() == other.read_bytes() == b"new"
    assert os.path.samefile(path, other) and path.stat().st_nlink == 2
    assert temporaries(tmp_path) == []


@pytest.mark.skipif(not _POSIX, reason="file modes are POSIX here")
@pytest.mark.parametrize("mode", [0o600, 0o640, 0o664, 0o755])
def test_the_mode_is_kept(tmp_path: Path, mode: int) -> None:
    path = _original(tmp_path / "file", mode=mode)
    assert hf.replace_bytes(path, b"new", expected=_ORIGINAL) is None
    assert stat.S_IMODE(path.stat().st_mode) == mode


@pytest.mark.skipif(not _POSIX, reason="file modes are POSIX here")
def test_a_new_file_is_made_under_the_umask(tmp_path: Path) -> None:
    path = tmp_path / "new"
    previous = os.umask(0o027)
    try:
        assert hf.replace_bytes(path, b"new", expected=None) is None
    finally:
        os.umask(previous)
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_a_file_changed_between_the_read_and_the_replace_is_left_and_answers_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _original(tmp_path / "file")
    real_fsync = os.fsync

    def meanwhile(descriptor: int) -> None:
        real_fsync(descriptor)
        path.write_bytes(b"a person's edit\n")

    monkeypatch.setattr(os, "fsync", meanwhile)
    answer = hf.replace_bytes(path, b"new", expected=_ORIGINAL)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.kind == hf.CHANGED
    assert answer.reason == "the file changed after OpenPhysics read it"
    assert answer.detail == answer.reason
    assert isinstance(answer.as_oserror(), hf.ChangedError)
    assert path.read_bytes() == b"a person's edit\n"
    assert temporaries(tmp_path) == []


def test_a_file_that_appeared_where_none_was_expected_answers_changed(tmp_path: Path) -> None:
    path = _original(tmp_path / "file")
    answer = hf.replace_bytes(path, b"new", expected=None)
    assert isinstance(answer, hf.Cannot) and answer.kind == hf.CHANGED
    assert path.read_bytes() == _ORIGINAL
    vanished = hf.replace_bytes(tmp_path / "gone", b"new", expected=_ORIGINAL)
    assert isinstance(vanished, hf.Cannot) and vanished.kind == hf.CHANGED
    assert not (tmp_path / "gone").exists()


@pytest.mark.skipif(not _POSIX or _ROOT, reason="needs a directory the user cannot write")
def test_a_directory_that_takes_no_new_file_is_written_in_place(tmp_path: Path) -> None:
    directory = tmp_path / "held"
    directory.mkdir()
    path = _original(directory / "file")
    before = path.stat()
    directory.chmod(0o555)
    try:
        assert hf.replace_refusal(path) is None
        assert hf.replace_bytes(path, b"new", expected=_ORIGINAL) is None
        missing = hf.replace_refusal(directory / "missing")
        assert isinstance(missing, hf.Cannot) and missing.kind == hf.REFUSED
        assert isinstance(missing.error, PermissionError)
        refused = hf.replace_bytes(directory / "missing", b"new", expected=None)
        assert isinstance(refused, hf.Cannot) and refused.kind == hf.REFUSED
    finally:
        directory.chmod(0o755)
    assert path.read_bytes() == b"new"
    assert path.stat().st_ino == before.st_ino
    assert temporaries(directory) == []
    assert not (directory / "missing").exists()


@pytest.mark.skipif(not _POSIX, reason="needs a missing directory and a file in the way")
def test_a_missing_file_in_a_directory_that_is_not_there_is_refused(tmp_path: Path) -> None:
    (tmp_path / "plain").write_text("x")
    for path, code in (
        (tmp_path / "missing" / "file", errno.ENOENT),
        (tmp_path / "plain" / "file", errno.ENOTDIR),
    ):
        for answer in (hf.replace_refusal(path), hf.replace_bytes(path, b"x", expected=None)):
            assert isinstance(answer, hf.Cannot) and answer.kind == hf.REFUSED
            assert answer.error.errno == code  # type: ignore[union-attr]


def _replace_raising(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    def refused(source, destination):  # type: ignore[no-untyped-def]
        raise OSError(code, os.strerror(code), source)

    monkeypatch.setattr(os, "replace", refused)


@pytest.mark.parametrize("code", [errno.EBUSY, errno.EACCES, errno.EPERM, errno.EROFS, errno.EXDEV])
def test_a_replacement_refused_for_a_reason_of_permission_or_place_is_written_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    path = _original(tmp_path / "file")
    before = path.stat()
    _replace_raising(monkeypatch, code)
    answer = hf.replace_bytes(path, b"new", expected=_ORIGINAL)
    monkeypatch.undo()
    assert answer is None
    assert path.read_bytes() == b"new"
    assert path.stat().st_ino == before.st_ino
    assert temporaries(tmp_path) == []


def test_a_replacement_that_fails_for_a_full_disk_leaves_the_file_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _original(tmp_path / "file")
    _replace_raising(monkeypatch, errno.ENOSPC)
    answer = hf.replace_bytes(path, b"new", expected=_ORIGINAL)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.kind == hf.REFUSED
    assert answer.error.errno == errno.ENOSPC  # type: ignore[union-attr]
    assert path.read_bytes() == _ORIGINAL
    assert temporaries(tmp_path) == []


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
def test_a_mismatch_on_the_hard_link_path_answers_changed(tmp_path: Path) -> None:
    path = _original(tmp_path / "file")
    os.link(path, tmp_path / "other")
    answer = hf.replace_bytes(path, b"new", expected=b"what was read before\n")
    assert isinstance(answer, hf.Cannot) and answer.kind == hf.CHANGED
    assert path.read_bytes() == _ORIGINAL


def test_a_mismatch_on_the_in_place_path_answers_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _original(tmp_path / "file")
    real_fsync = os.fsync

    def meanwhile(descriptor: int) -> None:
        real_fsync(descriptor)
        path.write_bytes(b"a person's edit\n")

    monkeypatch.setattr(os, "fsync", meanwhile)
    _replace_raising(monkeypatch, errno.EBUSY)
    real_changed = hf._changed
    asked: list[object] = []

    def changed(*args):  # type: ignore[no-untyped-def]
        asked.append(args)
        # The second compare, after the temporary file is written, is let
        # through so the refused replacement reaches the write in place.
        return None if len(asked) == 2 else real_changed(*args)

    monkeypatch.setattr(hf, "_changed", changed)
    answer = hf.replace_bytes(path, b"new", expected=_ORIGINAL)
    monkeypatch.undo()
    assert len(asked) == 3
    assert isinstance(answer, hf.Cannot) and answer.kind == hf.CHANGED
    assert path.read_bytes() == b"a person's edit\n"
    assert temporaries(tmp_path) == []


@pytest.mark.skipif(not _POSIX or _ROOT, reason="needs modes and links that bind")
def test_the_dry_run_agrees_with_the_write(tmp_path: Path) -> None:
    """For each case the write meets before it writes, the dry run answers what
    the write answers: nothing, or the same kind and error."""
    cases: dict[str, Path] = {}
    cases["file"] = _original(tmp_path / "file")
    cases["absent"] = tmp_path / "absent"
    link = tmp_path / "link"
    link.symlink_to("file")
    cases["link"] = link
    dangling = tmp_path / "dangling"
    dangling.symlink_to("made")
    cases["dangling"] = dangling
    for what in ("loop", "fifo", "directory"):
        cases[what] = _hostile(tmp_path, what)
    cases["read_only"] = _original(tmp_path / "read_only", mode=0o444)
    hard = _original(tmp_path / "hard")
    os.link(hard, tmp_path / "hard.other")
    cases["hard"] = hard
    cases["no_directory"] = tmp_path / "missing" / "file"
    held = tmp_path / "held"
    held.mkdir()
    cases["held_file"] = _original(held / "file")
    cases["held_missing"] = held / "missing"
    held.chmod(0o555)
    try:
        for name, path in cases.items():
            refusal = hf.replace_refusal(path)
            answer = returns_within(30, lambda: hf.replace_bytes(path, b"new", expected=_now(path)))
            if refusal is None:
                assert answer is None, name
            else:
                assert isinstance(answer, hf.Cannot), name
                assert (answer.kind, type(answer.error), answer.error.errno) == (  # type: ignore[union-attr]
                    refusal.kind,
                    type(refusal.error),
                    refusal.error.errno,  # type: ignore[union-attr]
                ), name
    finally:
        held.chmod(0o755)
    assert temporaries(tmp_path) == [] and temporaries(held) == []


def test_read_text_exact_keeps_every_line_ending(tmp_path: Path) -> None:
    path = tmp_path / "file"
    raw = b"one\r\ntwo\rthree\n\xef\xbb\xbfbom"
    path.write_bytes(raw)
    text = hf.read_text_exact(path)
    assert isinstance(text, str) and text.encode("utf-8") == raw
    path.write_bytes(b"\xff")
    assert hf.read_text_exact(path).kind == hf.NOT_UTF8  # type: ignore[union-attr]
    assert hf.read_text_exact(tmp_path / "absent").kind == hf.ABSENT  # type: ignore[union-attr]


# --- a write in place that fails; what the replacement carries --------------

_LONG = b"# a file of the person's that is longer than twelve bytes\r\n" * 2


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
def test_a_hard_linked_write_in_place_that_fails_puts_the_earlier_bytes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "file"
    path.write_bytes(_LONG)
    os.link(path, tmp_path / "other")
    full_after(monkeypatch, 12, streams=1)
    answer = hf.replace_bytes(path, b"x" * 116, expected=_LONG)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.kind == hf.REFUSED
    assert answer.error.errno == errno.ENOSPC  # type: ignore[union-attr]
    assert path.read_bytes() == (tmp_path / "other").read_bytes() == _LONG


@pytest.mark.skipif(not _POSIX or _ROOT, reason="needs a directory the user cannot write")
def test_a_write_in_place_in_a_read_only_directory_that_fails_puts_the_bytes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = tmp_path / "held"
    held.mkdir()
    path = held / "file"
    path.write_bytes(_LONG)
    held.chmod(0o555)
    try:
        full_after(monkeypatch, 12, streams=1)
        answer = hf.replace_bytes(path, b"x" * 116, expected=_LONG)
        monkeypatch.undo()
    finally:
        held.chmod(0o755)
    assert isinstance(answer, hf.Cannot) and answer.error.errno == errno.ENOSPC  # type: ignore[union-attr]
    assert path.read_bytes() == _LONG


def test_a_file_a_failed_write_in_place_created_is_removed_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "new"
    _replace_raising(monkeypatch, errno.EBUSY)
    # The temporary file is written whole; the write in place meets the full disk.
    full_after(monkeypatch, 12, skip=1, streams=1)
    answer = hf.replace_bytes(path, b"x" * 116, expected=None)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.error.errno == errno.ENOSPC  # type: ignore[union-attr]
    assert not path.exists()
    assert temporaries(tmp_path) == []


@pytest.mark.parametrize("code", [errno.ENOTSUP, errno.ENOSYS, errno.EINVAL, errno.EPERM])
def test_a_mode_the_temporary_file_cannot_take_is_written_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    path = _original(tmp_path / "file")
    before = path.stat()

    def refused(*args):  # type: ignore[no-untyped-def]
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(os, "fchmod", refused, raising=False)
    monkeypatch.setattr(os, "chmod", refused)
    answer = hf.replace_bytes(path, b"new", expected=_ORIGINAL)
    monkeypatch.undo()
    assert answer is None
    assert path.read_bytes() == b"new"
    assert path.stat().st_ino == before.st_ino
    assert temporaries(tmp_path) == []


def test_a_mode_that_cannot_be_set_for_another_reason_is_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _original(tmp_path / "file")

    def refused(*args):  # type: ignore[no-untyped-def]
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    monkeypatch.setattr(os, "fchmod", refused, raising=False)
    monkeypatch.setattr(os, "chmod", refused)
    answer = hf.replace_bytes(path, b"new", expected=_ORIGINAL)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.error.errno == errno.EIO  # type: ignore[union-attr]
    assert path.read_bytes() == _ORIGINAL
    assert temporaries(tmp_path) == []


def test_a_name_too_long_for_a_temporary_file_is_written_in_place(tmp_path: Path) -> None:
    path = tmp_path / ("n" * 250)
    path.write_bytes(_ORIGINAL)
    before = path.stat()
    assert hf.replace_bytes(path, b"new", expected=_ORIGINAL) is None
    assert path.read_bytes() == b"new"
    assert path.stat().st_ino == before.st_ino


def _xattrs_work(directory: Path) -> bool:
    probe = directory / ".probe"
    probe.write_bytes(b"")
    try:
        os.setxattr(probe, "user.probe", b"1")
        return True
    except (AttributeError, OSError):
        return False
    finally:
        probe.unlink()


def test_the_replacement_carries_the_files_extended_attributes(tmp_path: Path) -> None:
    if not _xattrs_work(tmp_path):
        pytest.skip("no user extended attributes here")
    path = _original(tmp_path / "file")
    os.setxattr(path, "user.note", b"the person's tag")
    before = path.stat()
    assert hf.replace_bytes(path, b"new", expected=_ORIGINAL) is None
    assert path.stat().st_ino != before.st_ino
    assert os.getxattr(path, "user.note") == b"the person's tag"


@pytest.mark.skipif(shutil_which("setfacl") is None, reason="needs setfacl")
def test_the_replacement_carries_an_acl_and_drops_one_the_file_had_not(tmp_path: Path) -> None:
    import subprocess

    path = _original(tmp_path / "file")
    if subprocess.run(["setfacl", "-m", "u:nobody:r", str(path)]).returncode != 0:
        pytest.skip("no ACLs here")
    acl = os.getxattr(path, "system.posix_acl_access")
    assert hf.replace_bytes(path, b"new", expected=_ORIGINAL) is None
    assert os.getxattr(path, "system.posix_acl_access") == acl
    # A default ACL of the directory gives the temporary file one the file
    # has not: it is not carried over.
    plain = _original(tmp_path / "plain")
    subprocess.run(["setfacl", "-d", "-m", "u:nobody:r", str(tmp_path)], check=True)
    assert hf.replace_bytes(plain, b"new", expected=_ORIGINAL) is None
    assert "system.posix_acl_access" not in os.listxattr(plain)
    assert stat.S_IMODE(plain.stat().st_mode) == 0o640


def test_an_attribute_that_cannot_be_carried_is_written_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not _xattrs_work(tmp_path):
        pytest.skip("no user extended attributes here")
    path = _original(tmp_path / "file")
    os.setxattr(path, "user.note", b"kept")
    before = path.stat()

    def refused(*args):  # type: ignore[no-untyped-def]
        raise OSError(errno.EPERM, os.strerror(errno.EPERM))

    monkeypatch.setattr(os, "setxattr", refused)
    answer = hf.replace_bytes(path, b"new", expected=_ORIGINAL)
    monkeypatch.undo()
    assert answer is None
    assert path.stat().st_ino == before.st_ino
    assert os.getxattr(path, "user.note") == b"kept"
    assert temporaries(tmp_path) == []


def _another_group(monkeypatch: pytest.MonkeyPatch, path: Path) -> int:
    """``os.stat`` of ``path`` reports a group other than the account's, as a
    file a person gave to a group reads."""
    real = os.stat
    target = os.path.realpath(path)

    def stat_(candidate, *args, **kwargs):  # type: ignore[no-untyped-def]
        found = real(candidate, *args, **kwargs)
        if not isinstance(candidate, int) and os.fspath(candidate) == target:
            fields = list(found)
            fields[5] = found.st_gid + 1
            return os.stat_result(fields)
        return found

    monkeypatch.setattr(os, "stat", stat_)
    return real(path).st_gid + 1


@pytest.mark.skipif(not hasattr(os, "fchown"), reason="needs fchown")
def test_the_replacement_carries_the_files_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _original(tmp_path / "file")
    group = _another_group(monkeypatch, path)
    asked: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "fchown", lambda handle, uid, gid: asked.append((uid, gid)))
    before_ino = os.lstat(path).st_ino
    answer = hf.replace_bytes(path, b"new", expected=_ORIGINAL)
    monkeypatch.undo()
    assert answer is None
    assert asked == [(-1, group)]
    assert path.stat().st_ino != before_ino


@pytest.mark.skipif(not hasattr(os, "fchown"), reason="needs fchown")
def test_a_group_that_cannot_be_carried_is_written_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _original(tmp_path / "file")
    _another_group(monkeypatch, path)

    def refused(*args):  # type: ignore[no-untyped-def]
        raise OSError(errno.EPERM, os.strerror(errno.EPERM))

    monkeypatch.setattr(os, "fchown", refused)
    before_ino = os.lstat(path).st_ino
    answer = hf.replace_bytes(path, b"new", expected=_ORIGINAL)
    monkeypatch.undo()
    assert answer is None
    assert path.read_bytes() == b"new"
    assert path.stat().st_ino == before_ino
    assert temporaries(tmp_path) == []


def test_the_dry_run_leaves_a_writable_files_times(tmp_path: Path) -> None:
    path = _original(tmp_path / "file")
    os.utime(path, ns=(1_000_000_000, 2_000_000_000))
    before = path.stat()
    assert hf.replace_refusal(path) is None
    after = path.stat()
    assert (after.st_atime_ns, after.st_mtime_ns, after.st_ctime_ns) == (
        before.st_atime_ns,
        before.st_mtime_ns,
        before.st_ctime_ns,
    )


# --- the put-back, and a full disk while the file's attributes are carried ---


def _hard_linked(tmp_path: Path) -> Path:
    """A file of the person's with a second name, so a replacement is made in
    place."""
    path = tmp_path / "file"
    path.write_bytes(_LONG)
    os.link(path, tmp_path / "other")
    return path


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
def test_a_write_in_place_that_could_not_open_the_file_puts_nothing_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The open failed, so nothing was emptied: the file keeps its bytes and
    its times, though a second open would have been let through."""
    path = _hard_linked(tmp_path)
    os.utime(path, ns=(1_000_000_000, 2_000_000_000))
    before = path.stat()
    real = hf.open_regular_file
    refused = [0]

    def first_write_refused(candidate, write=False):  # type: ignore[no-untyped-def]
        if write and not refused[0]:
            refused[0] += 1
            raise OSError(errno.EIO, os.strerror(errno.EIO), os.fspath(candidate))
        return real(candidate, write=write)

    monkeypatch.setattr(hf, "open_regular_file", first_write_refused)
    answer = hf.replace_bytes(path, b"x" * 116, expected=_LONG)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.error.errno == errno.EIO  # type: ignore[union-attr]
    assert answer.reason == os.strerror(errno.EIO)
    after = path.stat()
    assert path.read_bytes() == _LONG
    assert (after.st_mtime_ns, after.st_ctime_ns) == (before.st_mtime_ns, before.st_ctime_ns)


def _open_fails_once_it_has_opened(monkeypatch: pytest.MonkeyPatch) -> None:
    """The shared open meets an error after it has opened the file for
    writing, creating it where it was missing, and before it hands the file
    back."""
    real = builtins.open

    def failing(file, mode="r", *args, **kwargs):  # type: ignore[no-untyped-def]
        if isinstance(file, int) and "w" in mode:
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        return real(file, mode, *args, **kwargs)

    monkeypatch.setattr(regular_files, "open", failing, raising=False)


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
def test_a_file_the_shared_open_opened_and_then_failed_on_is_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _hard_linked(tmp_path)
    _open_fails_once_it_has_opened(monkeypatch)
    answer = hf.replace_bytes(path, b"x" * 116, expected=_LONG)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.error.errno == errno.EIO  # type: ignore[union-attr]
    assert answer.reason == os.strerror(errno.EIO)
    assert path.read_bytes() == (tmp_path / "other").read_bytes() == _LONG


def test_a_file_the_shared_open_created_and_then_failed_on_is_removed_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "new"
    _replace_raising(monkeypatch, errno.EBUSY)
    _open_fails_once_it_has_opened(monkeypatch)
    answer = hf.replace_bytes(path, b"x" * 116, expected=None)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.error.errno == errno.EIO  # type: ignore[union-attr]
    assert answer.reason == os.strerror(errno.EIO)
    assert not path.exists()
    assert temporaries(tmp_path) == []


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
def test_a_save_that_lands_before_the_put_back_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _hard_linked(tmp_path)
    saved = b"the person's own save, made while the write was failing\n"
    real = hf._put_back

    def save_first(*args, **kwargs):  # type: ignore[no-untyped-def]
        with open(path, "r+b") as handle:
            handle.write(saved)
            handle.truncate()
        return real(*args, **kwargs)

    full_after(monkeypatch, 12, streams=1)
    monkeypatch.setattr(hf, "_put_back", save_first)
    answer = hf.replace_bytes(path, b"x" * 116, expected=_LONG)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.error.errno == errno.ENOSPC  # type: ignore[union-attr]
    assert answer.reason == os.strerror(errno.ENOSPC)
    assert path.read_bytes() == saved


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
@pytest.mark.parametrize("earlier", [_LONG, b"short\n"], ids=["longer", "shorter"])
def test_the_put_back_writes_the_earlier_bytes_over_the_file_and_cuts_it_to_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, earlier: bytes
) -> None:
    path = tmp_path / "file"
    path.write_bytes(earlier)
    os.link(path, tmp_path / "other")
    full_after(monkeypatch, 40, streams=1)
    answer = hf.replace_bytes(path, b"x" * 116, expected=earlier)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.reason == os.strerror(errno.ENOSPC)
    assert path.read_bytes() == earlier


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
def test_a_put_back_that_fails_says_the_file_was_not_put_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _hard_linked(tmp_path)
    # Every write meets the full disk, the put-back's among them.
    full_after(monkeypatch, 12)
    answer = hf.replace_bytes(path, b"x" * 116, expected=_LONG)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.kind == hf.REFUSED
    assert answer.error.errno == errno.ENOSPC  # type: ignore[union-attr]
    assert answer.reason == (
        f"{os.strerror(errno.ENOSPC)}; the file could not be put back as it was"
    )
    # An error of its own kind, which carries the write's reason alone too.
    assert isinstance(answer.error, hf.NotPutBackError)
    assert answer.error.write_reason == os.strerror(errno.ENOSPC)
    # The write went over the file from its start and emptied nothing: the
    # earlier bytes after what it wrote are still the file's.
    assert path.read_bytes() == b"x" * 12 + _LONG[12:]


# --- a write in place writes over the file and then cuts it -----------------


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
def test_a_write_in_place_that_meets_a_full_disk_at_once_leaves_the_file_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is emptied before the first byte is written, so a disk with no
    room leaves the file as it was, and there is nothing to put back."""
    path = _hard_linked(tmp_path)
    full_after(monkeypatch, 0)
    answer = hf.replace_bytes(path, b"x" * 116, expected=_LONG)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.error.errno == errno.ENOSPC  # type: ignore[union-attr]
    assert answer.reason == os.strerror(errno.ENOSPC)
    assert path.read_bytes() == (tmp_path / "other").read_bytes() == _LONG


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
def test_a_shorter_write_in_place_is_cut_to_its_length(tmp_path: Path) -> None:
    path = _hard_linked(tmp_path)
    assert hf.write_bytes(path, b"short\n") is None
    assert path.read_bytes() == (tmp_path / "other").read_bytes() == b"short\n"


class _CutFails:
    """A write stream whose cut to a length fails with ``EIO``."""

    def __init__(self, stream: object) -> None:
        self._stream = stream

    def truncate(self, *args: object) -> int:
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    def __enter__(self) -> "_CutFails":
        return self

    def __exit__(self, *exc: object) -> None:
        self._stream.close()  # type: ignore[attr-defined]

    def __getattr__(self, name: str) -> object:
        return getattr(self._stream, name)


def _cut_fails(monkeypatch: pytest.MonkeyPatch, *, stream: int) -> None:
    """The ``stream``-th file opened for writing by its descriptor fails to be
    cut to its length; the others are opened as they were."""
    real = builtins.open
    seen = [0]

    def opened(file, mode="r", *args, **kwargs):  # type: ignore[no-untyped-def]
        handle = real(file, mode, *args, **kwargs)
        if isinstance(file, int) and "w" in mode:
            seen[0] += 1
            if seen[0] == stream:
                return _CutFails(handle)
        return handle

    monkeypatch.setattr(builtins, "open", opened)


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
def test_a_write_in_place_whose_cut_fails_puts_the_earlier_bytes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new bytes are written whole over the start of a longer file and the
    cut fails: the file holds the new bytes followed by the rest of the
    earlier ones, which the put-back takes for what the write left."""
    path = _hard_linked(tmp_path)
    _cut_fails(monkeypatch, stream=1)
    answer = hf.replace_bytes(path, b"new\n", expected=_LONG)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.error.errno == errno.EIO  # type: ignore[union-attr]
    assert answer.reason == os.strerror(errno.EIO)
    assert path.read_bytes() == _LONG


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
def test_a_put_back_whose_cut_fails_says_the_file_was_not_put_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The put-back writes the shorter earlier bytes over the file and then
    fails to cut it: the file is not as it was, and the answer says so."""
    path = tmp_path / "file"
    path.write_bytes(b"short\n")
    os.link(path, tmp_path / "other")
    full_after(monkeypatch, 40, streams=1)
    _cut_fails(monkeypatch, stream=2)
    answer = hf.replace_bytes(path, b"x" * 116, expected=b"short\n")
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot)
    assert answer.reason == (
        f"{os.strerror(errno.ENOSPC)}; the file could not be put back as it was"
    )
    assert path.read_bytes() == b"short\n" + b"x" * 34


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
def test_a_file_the_put_back_cannot_read_is_not_counted_as_put_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _hard_linked(tmp_path)
    full_after(monkeypatch, 12, streams=1)
    real_write = hf.write_bytes
    real_read = hf.read_bytes
    failed = [False]

    def write(*args):  # type: ignore[no-untyped-def]
        answer = real_write(*args)
        failed[0] = answer is not None
        return answer

    def read(candidate):  # type: ignore[no-untyped-def]
        if failed[0]:
            return hf.Cannot(hf.REFUSED, Path(candidate), OSError(errno.EIO, os.strerror(errno.EIO)))
        return real_read(candidate)

    monkeypatch.setattr(hf, "write_bytes", write)
    monkeypatch.setattr(hf, "read_bytes", read)
    answer = hf.replace_bytes(path, b"x" * 116, expected=_LONG)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot)
    assert answer.reason == (
        f"{os.strerror(errno.ENOSPC)}; the file could not be put back as it was"
    )


def test_a_file_the_failed_write_created_that_cannot_be_removed_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "new"
    _replace_raising(monkeypatch, errno.EBUSY)
    full_after(monkeypatch, 12, skip=1, streams=1)
    real_unlink = os.unlink

    def refused(candidate, *args, **kwargs):  # type: ignore[no-untyped-def]
        if os.fspath(candidate) == os.fspath(path):
            raise OSError(errno.EBUSY, os.strerror(errno.EBUSY), os.fspath(candidate))
        return real_unlink(candidate, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", refused)
    answer = hf.replace_bytes(path, b"x" * 116, expected=None)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot)
    assert answer.reason.endswith("; the file could not be put back as it was")
    assert path.read_bytes() == b"x" * 12


def _full_while_carrying(monkeypatch: pytest.MonkeyPatch, path: Path, what: str) -> None:
    """The owner and group (``fchown``) or an attribute (``setxattr``) meet a
    full disk or quota as the temporary file is given them."""
    if what == "attribute":
        os.setxattr(path, "user.note", b"the person's tag")
        code = errno.ENOSPC

        def full(*args):  # type: ignore[no-untyped-def]
            raise OSError(code, os.strerror(code))

        monkeypatch.setattr(os, "setxattr", full)
    else:
        _another_group(monkeypatch, path)
        code = errno.EDQUOT

        def over_quota(*args):  # type: ignore[no-untyped-def]
            raise OSError(code, os.strerror(code))

        monkeypatch.setattr(os, "fchown", over_quota)


@pytest.mark.parametrize("what", ["attribute", "group"])
def test_a_full_disk_while_the_files_attributes_are_carried_is_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    if what == "attribute" and not _xattrs_work(tmp_path):
        pytest.skip("no user extended attributes here")
    if what == "group" and not hasattr(os, "fchown"):
        pytest.skip("needs fchown")
    path = _original(tmp_path / "file")
    before_ino = os.lstat(path).st_ino
    _full_while_carrying(monkeypatch, path, what)
    answer = hf.replace_bytes(path, b"new", expected=_ORIGINAL)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.kind == hf.REFUSED
    assert answer.error.errno in (errno.ENOSPC, errno.EDQUOT)  # type: ignore[union-attr]
    # Nothing was written in place: the bytes and the inode are the file's.
    assert path.read_bytes() == _ORIGINAL
    assert os.lstat(path).st_ino == before_ino
    assert temporaries(tmp_path) == []


# --- what cannot be carried, and every other failure of the carry -----------

_CANNOT_CARRY = [
    errno.EPERM,
    errno.EACCES,
    errno.ENOTSUP,
    errno.ENOSYS,
    errno.EINVAL,
    errno.E2BIG,
    errno.ERANGE,
]


def _carry_fails(monkeypatch: pytest.MonkeyPatch, path: Path, what: str, code: int) -> None:
    """The owner and group (``fchown``) or an attribute (``setxattr``) cannot
    be given to the temporary file, for ``code``."""
    if what == "attribute":
        os.setxattr(path, "user.note", b"the person's tag")
    else:
        _another_group(monkeypatch, path)

    def refused(*args):  # type: ignore[no-untyped-def]
        raise OSError(code, os.strerror(code))

    monkeypatch.setattr(os, "setxattr" if what == "attribute" else "fchown", refused)


def _skip_without(tmp_path: Path, what: str) -> None:
    if what == "attribute" and not _xattrs_work(tmp_path):
        pytest.skip("no user extended attributes here")
    if what == "group" and not hasattr(os, "fchown"):
        pytest.skip("needs fchown")


@pytest.mark.parametrize("code", _CANNOT_CARRY, ids=errno.errorcode.get)
@pytest.mark.parametrize("what", ["attribute", "group"])
def test_what_cannot_be_carried_is_written_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str, code: int
) -> None:
    _skip_without(tmp_path, what)
    path = _original(tmp_path / "file")
    before_ino = os.lstat(path).st_ino
    _carry_fails(monkeypatch, path, what, code)
    answer = hf.replace_bytes(path, b"new", expected=_ORIGINAL)
    monkeypatch.undo()
    assert answer is None
    assert path.read_bytes() == b"new"
    assert os.lstat(path).st_ino == before_ino
    assert temporaries(tmp_path) == []


@pytest.mark.parametrize("code", [errno.EIO, errno.ENOSPC], ids=errno.errorcode.get)
@pytest.mark.parametrize("what", ["attribute", "group"])
def test_any_other_failure_of_the_carry_is_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str, code: int
) -> None:
    _skip_without(tmp_path, what)
    path = _original(tmp_path / "file")
    before_ino = os.lstat(path).st_ino
    _carry_fails(monkeypatch, path, what, code)
    answer = hf.replace_bytes(path, b"new", expected=_ORIGINAL)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.kind == hf.REFUSED
    assert answer.error.errno == code  # type: ignore[union-attr]
    assert path.read_bytes() == _ORIGINAL
    assert os.lstat(path).st_ino == before_ino
    assert temporaries(tmp_path) == []


# --- what the put-back answers ------------------------------------------------


class _CloseFails:
    """A write stream that closes and then reports ``EIO``, as a file system
    that reports a failed write at the close does."""

    def __init__(self, stream: object) -> None:
        self._stream = stream

    def close(self) -> None:
        self._stream.close()  # type: ignore[attr-defined]
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    def __enter__(self) -> "_CloseFails":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __getattr__(self, name: str) -> object:
        return getattr(self._stream, name)


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
def test_guard_a_write_in_place_whose_close_fails_after_the_cut_puts_the_earlier_bytes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard, which the put-back held before its answer was read again: the
    new bytes are written whole and cut to their length, and the close
    reports the failure: the file holds what the write left, which the
    put-back takes, and the answer is the close's error alone."""
    path = _hard_linked(tmp_path)
    real = builtins.open
    seen = [0]

    def opened(file, mode="r", *args, **kwargs):  # type: ignore[no-untyped-def]
        handle = real(file, mode, *args, **kwargs)
        if isinstance(file, int) and "w" in mode:
            seen[0] += 1
            if seen[0] == 1:
                return _CloseFails(handle)
        return handle

    monkeypatch.setattr(builtins, "open", opened)
    answer = hf.replace_bytes(path, b"new\n", expected=_LONG)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.kind == hf.REFUSED
    assert answer.error.errno == errno.EIO  # type: ignore[union-attr]
    assert answer.reason == os.strerror(errno.EIO)
    assert path.read_bytes() == (tmp_path / "other").read_bytes() == _LONG


def _before_the_put_back(monkeypatch: pytest.MonkeyPatch, step) -> None:  # type: ignore[no-untyped-def]
    """Run ``step`` on the target after the write in place failed and before
    the put-back reads it."""
    real = hf._put_back

    def first(path, target, data, earlier):  # type: ignore[no-untyped-def]
        step(target)
        return real(path, target, data, earlier)

    monkeypatch.setattr(hf, "_put_back", first)


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
@pytest.mark.parametrize("swap", ["directory", "fifo", "removed"])
def test_a_path_that_holds_no_regular_file_at_the_put_back_is_not_said_to_be_left_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swap: str
) -> None:
    """Another writer took the path while the write was failing: what stands
    there is theirs, nothing of the write's is left, and the answer is the
    write's own error."""
    path = _hard_linked(tmp_path)

    def swapped(target: Path) -> None:
        target.unlink()
        if swap == "directory":
            target.mkdir()
        elif swap == "fifo":
            named_pipe(target)

    full_after(monkeypatch, 12, streams=1)
    _before_the_put_back(monkeypatch, swapped)
    answer = returns_within(30, lambda: hf.replace_bytes(path, b"x" * 116, expected=_LONG))
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.error.errno == errno.ENOSPC  # type: ignore[union-attr]
    assert answer.reason == os.strerror(errno.ENOSPC)
    assert not isinstance(answer.error, hf.NotPutBackError)
    if swap == "directory":
        assert path.is_dir()
    elif swap == "fifo":
        assert stat.S_ISFIFO(os.lstat(path).st_mode)
    else:
        assert not os.path.lexists(path)
    assert (tmp_path / "other").read_bytes() == b"x" * 12 + _LONG[12:]


@pytest.mark.skipif(not _POSIX, reason="hard links are POSIX here")
def test_a_put_back_that_fails_after_the_file_holds_its_earlier_bytes_is_counted_as_put_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The write of shorter bytes stops partway; the put-back writes the
    earlier bytes whole and its cut, to the length the file already has,
    fails. The file is as it was, which a second read tells."""
    path = _hard_linked(tmp_path)
    full_after(monkeypatch, 2, streams=1)
    _cut_fails(monkeypatch, stream=2)
    answer = hf.replace_bytes(path, b"new\n", expected=_LONG)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.error.errno == errno.ENOSPC  # type: ignore[union-attr]
    assert answer.reason == os.strerror(errno.ENOSPC)
    assert path.read_bytes() == _LONG


def test_a_file_the_failed_write_created_whose_removal_fails_once_it_is_gone_is_counted_as_put_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The removal of a file the failed write created reports a failure
    after the name is gone: nothing is there, as before the write."""
    path = tmp_path / "new"
    _replace_raising(monkeypatch, errno.EBUSY)
    full_after(monkeypatch, 12, skip=1, streams=1)
    real_unlink = os.unlink

    def removed_then_refused(candidate, *args, **kwargs):  # type: ignore[no-untyped-def]
        real_unlink(candidate, *args, **kwargs)
        if os.fspath(candidate) == os.fspath(path):
            raise OSError(errno.EIO, os.strerror(errno.EIO), os.fspath(candidate))

    monkeypatch.setattr(os, "unlink", removed_then_refused)
    answer = hf.replace_bytes(path, b"x" * 116, expected=None)
    monkeypatch.undo()
    assert isinstance(answer, hf.Cannot) and answer.reason == os.strerror(errno.ENOSPC)
    assert not os.path.lexists(path)


def test_every_replacement_names_the_bytes_it_was_planned_from() -> None:
    """No caller replaces a file without the bytes it read, so the put-back
    always knows the earlier bytes."""
    import inspect

    expected = inspect.signature(hf.replace_bytes).parameters["expected"]
    assert expected.kind is inspect.Parameter.KEYWORD_ONLY
    assert expected.default is inspect.Parameter.empty
    assert not hasattr(hf, "NOT_GIVEN")


@pytest.mark.skipif(not _POSIX, reason="modes are POSIX here")
@pytest.mark.parametrize("mode", [0o600, 0o755, 0o640])
def test_a_file_the_replacement_creates_takes_the_mode_named(tmp_path: Path, mode: int) -> None:
    path = tmp_path / "new"
    assert hf.replace_bytes(path, b"x\n", expected=None, mode=mode) is None
    assert path.read_bytes() == b"x\n"
    assert stat.S_IMODE(os.stat(path).st_mode) == mode


@pytest.mark.skipif(not _POSIX, reason="modes are POSIX here")
def test_a_file_that_is_there_keeps_its_mode_whatever_mode_is_named(tmp_path: Path) -> None:
    path = tmp_path / "there"
    path.write_bytes(b"old\n")
    path.chmod(0o640)
    assert hf.replace_bytes(path, b"new\n", expected=b"old\n", mode=0o600) is None
    assert path.read_bytes() == b"new\n"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o640
