"""The Wolfram capture stream: what the kernel writes, how it is read back,
and the collector that holds it while the call runs."""

from __future__ import annotations

import asyncio
import base64
from contextlib import suppress

import pytest

from openphysics.capabilities.base import StreamCollector, StreamLimitExceeded


class _Stream:
    """Reader half of a stand-in child pipe: its chunks in order, then EOF, or,
    when ``hang``, a read that never returns. A hanging read that is cancelled
    says so, which is how a test sees that nothing is left reading it.

    ``delivered`` is set once every chunk has been read. An ``eager`` stream
    hands its chunks out without yielding to the event loop, so a reader
    takes them all in its first step, before any timer can fire."""

    def __init__(self, chunks: list[bytes], *, hang: bool = False, eager: bool = False) -> None:
        self._chunks = [chunk for chunk in chunks if chunk]
        self._hang = hang
        self._eager = eager
        self.cancelled = False
        self.delivered = asyncio.Event()

    async def read(self, _size: int = -1) -> bytes:
        if not (self._eager and self._chunks):
            await asyncio.sleep(0)
        if self._chunks:
            return self._chunks.pop(0)
        self.delivered.set()
        if self._hang:
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        return b""


class _Process:
    def __init__(self, stdout: _Stream, stderr: _Stream, *, returncode: int | None = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.stdin = None
        self.returncode = returncode
        self.pid = 4321

    async def wait(self) -> int | None:
        await asyncio.sleep(0)
        return self.returncode


def _other_tasks() -> list[asyncio.Task]:
    current = asyncio.current_task()
    return [task for task in asyncio.all_tasks() if task is not current and not task.done()]


# --------------------------------------------------------------------------- #
# The collector                                                               #
# --------------------------------------------------------------------------- #


#: Long enough for any stand-in collection to end.
_COLLECT_BOUND_S = 10


async def _within(awaitable, bound: float):
    """What ``awaitable`` returns or raises, failing the test where it has not
    ended after ``bound`` seconds: a collector that leaves a read running
    never ends by itself."""
    task = asyncio.ensure_future(awaitable)
    done, _ = await asyncio.wait({task}, timeout=bound)
    if not done:
        task.cancel()
        with suppress(BaseException):
            await task
        pytest.fail(f"still running after {bound} s")
    return task.result()


@pytest.mark.asyncio
async def test_the_limit_on_stdout_raises_and_leaves_no_read_of_stderr_running() -> None:
    stderr = _Stream([], hang=True)
    process = _Process(_Stream([b"x" * 600, b"y" * 600], hang=True), stderr, returncode=None)
    collector = StreamCollector(process, limit_bytes=1000)

    # The test's own bound: a collector that leaves a read running never
    # returns, and fails here.
    with pytest.raises(StreamLimitExceeded) as caught:
        await _within(collector.collect(timeout=None), _COLLECT_BOUND_S)

    assert caught.value.stream == "stdout"
    assert caught.value.limit_bytes == 1000
    assert stderr.cancelled is True
    assert _other_tasks() == []
    # What had arrived is kept.
    assert collector.partial_stdout_unstripped() == "x" * 600 + "y" * 600


@pytest.mark.asyncio
async def test_the_limit_on_stderr_raises_and_leaves_no_read_of_stdout_running() -> None:
    stdout = _Stream([b"printed\n"], hang=True)
    process = _Process(stdout, _Stream([b"e" * 2000], hang=True), returncode=None)
    collector = StreamCollector(process, limit_bytes=1000)

    with pytest.raises(StreamLimitExceeded) as caught:
        await _within(collector.collect(timeout=None), _COLLECT_BOUND_S)

    assert caught.value.stream == "stderr"
    assert stdout.cancelled is True
    assert _other_tasks() == []
    assert collector.partial_stdout_unstripped() == "printed\n"


@pytest.mark.asyncio
async def test_a_stream_at_the_limit_is_not_past_it() -> None:
    process = _Process(_Stream([b"x" * 1000]), _Stream([b"e" * 1000]))
    collector = StreamCollector(process, limit_bytes=1000)

    stdout, stderr = await collector.collect(timeout=5)

    assert len(stdout) == 1000
    assert len(stderr) == 1000


@pytest.mark.asyncio
async def test_the_unstripped_accessor_keeps_the_trailing_line_end() -> None:
    stdout = _Stream([b"  first\n", b"second\n"], hang=True)
    process = _Process(stdout, _Stream([], hang=True), returncode=None)
    collector = StreamCollector(process)

    # The collection is stopped once the stand-in has delivered its chunks.
    collecting = asyncio.ensure_future(collector.collect(timeout=None))
    await asyncio.wait_for(stdout.delivered.wait(), timeout=_COLLECT_BOUND_S)
    collecting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await collecting

    assert collector.partial_stdout_unstripped() == "  first\nsecond\n"
    assert collector.partial_stdout() == "first\nsecond"
    assert _other_tasks() == []


@pytest.mark.asyncio
async def test_a_collector_without_a_limit_reads_everything() -> None:
    chunk = b"z" * 65536
    process = _Process(_Stream([chunk] * 300), _Stream([chunk] * 300))
    collector = StreamCollector(process)

    stdout, stderr = await collector.collect(timeout=30)

    assert len(stdout) == len(stderr) == 300 * 65536


@pytest.mark.asyncio
async def test_maple_reads_its_kernels_streams_without_a_limit(project_paths, monkeypatch) -> None:
    """Maple's collector is built as before: a kernel that writes more than the
    Wolfram limit to either stream is read to its end and its result kept."""
    from openphysics.capabilities.maple import (
        _CAPTURE_END_MARKER as MAPLE_END,
        _CAPTURE_START_MARKER as MAPLE_START,
        MapleConfig,
        MapleKernelBackend,
    )
    from openphysics.capabilities.maple_paths import MapleKernel

    def enc(value: str) -> str:
        return base64.b64encode(value.encode("utf-8")).decode("ascii")

    filler = b"w" * (17 * 1024 * 1024) + b"\n"
    payload = "\n".join(
        [MAPLE_START, f"result:{enc('7')}", f"warnings:{enc('')}", f"error:{enc('')}", MAPLE_END]
    ).encode("utf-8")

    class _Stdin:
        def write(self, _payload: bytes) -> None:
            return None

        async def drain(self) -> None:
            await asyncio.sleep(0)

        def close(self) -> None:
            return None

    process = _Process(
        _Stream([filler[i : i + 65536] for i in range(0, len(filler), 65536)] + [payload]),
        _Stream([b"e" * (17 * 1024 * 1024)]),
    )
    process.stdin = _Stdin()

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return process

    backend = MapleKernelBackend(
        project_paths, MapleConfig(sandbox_enabled=False, ram_limit_mb=0, timeout_seconds=0)
    )
    monkeypatch.setattr(
        backend,
        "resolve_kernel",
        lambda: MapleKernel(
            cmaple="/opt/maple/bin.X86_64_LINUX/cmaple",
            root="/opt/maple",
            bindir="/opt/maple/bin.X86_64_LINUX",
        ),
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    result = await backend.evaluate("3 + 4")

    assert result.success is True, result.error
    assert result.output.endswith("7")


# --------------------------------------------------------------------------- #
# Reading the stream                                                          #
# --------------------------------------------------------------------------- #

import json  # noqa: E402
import os  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402
from pathlib import Path  # noqa: E402

from openphysics.capabilities.mathematica import (  # noqa: E402
    _CAPTURE_END_MARKER,
    _CAPTURE_EVENT_MARKER,
    _CAPTURE_START_MARKER,
    _SANDBOX_BLOCK_MARKER,
    _read_capture_stream,
)

#: What a Wolfram 13.2.1 kernel wrote to standard output for each of the
#: wrapper's programs, byte for byte, with how the run ended beside it.
_STREAMS = Path(__file__).resolve().parent / "capture_streams"

_VERSION = "13.2.1 for Linux x86 (64-bit) (January 28, 2023)"
_INFY = "Power::infy: Infinite expression 0^(-1) encountered."
_ARGX = "Sin::argx: Sin called with 2 arguments; 1 argument is expected."
_SUB_INFY = (
    "Power::infy:\n                                 1\n"
    "Power::infy: Infinite expression - encountered.\n                                 0"
)
_NOT_FOUND = "-- Message text not found --"


class _Cut:
    """A message the wrapper cut: its head, 500 characters and the ellipsis."""

    def __init__(self, head: str) -> None:
        self.head = head

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, str)
            and other.startswith(self.head)
            and len(other) == 501
            and other.endswith("…")
        )

    def __repr__(self) -> str:
        return f"_Cut({self.head!r})"


class _Starts:
    def __init__(self, head: str) -> None:
        self.head = head

    def __eq__(self, other: object) -> bool:
        return isinstance(other, str) and other.startswith(self.head)

    def __repr__(self) -> str:
        return f"_Starts({self.head!r})"


_LONG = _Cut("g::long: {1, 4, 9, 16, 25, 36")

#: The kernel's identity as the end payload carries it.
_IDENTITY = {
    "kernelVersion": _VERSION,
    "kernelVersionNumber": "13.2",
    "kernelReleaseNumber": "1",
    "kernelSystemId": "Linux-x86-64",
    "kernelCommand": "/usr/local/Wolfram/Mathematica/13.2/SystemFiles/Kernel/Binaries/"
    "Linux-x86-64/WolframKernel",
}

#: stream -> (output, messages, payload keys and values, or None for no payload)
_EXPECTED: dict[str, tuple[str, list, dict | None]] = {
    "01_inline_plain": (
        "a = x^2/(1 + y) 2.01456*^-23\nNumberForm[1.5, 3]TableForm[{{1, 2}}]",
        [_INFY, _ARGX],
        {"result": "4", "dropped": "0", "names": ""},
    ),
    "02_inline_tex": ("a = \\frac{x^2}{y+1}", [], {"result": "\\tan ^{-1}(x)"}),
    "03_script": (
        "r = 44483\nraw from script\nNull",
        [
            "SeedRandom::seed: Argument $OpenPhysicsSeed in SeedRandom[$OpenPhysicsSeed] "
            "should be an integer, string, or valid RandomGeneratorState expression."
        ],
        {"result": "9", "version": _VERSION, "seedInitial": "12345", "seedFinal": "cleared"},
    ),
    "04_syntax": ("", [], {"result": "", "syntax": "4", "seedFinal": "12345"}),
    "05_abort": (
        "before abort",
        [f"f::bad: {_NOT_FOUND}"],
        {"result": "$Aborted", "aborted": "true"},
    ),
    "06_message_cap": (
        "",
        ["f::t: value 1 reached", "f::t: value 2 reached", "f::t: value 3 reached", _LONG],
        {"result": '"done"', "dropped": "27"},
    ),
    "08a_block_one": ("before", [], {"result": _Starts(f'{_SANDBOX_BLOCK_MARKER}:"DeleteFile":')}),
    "08b_block_two": ("", [], {"result": _Starts(f'{_SANDBOX_BLOCK_MARKER}:"CopyFile":')}),
    "08c_block_zero": ("", [], {"result": f'{_SANDBOX_BLOCK_MARKER}:"OpenWrite"'}),
    "08d_block_uncond": ("", [], {"result": f'{_SANDBOX_BLOCK_MARKER}:"Run"'}),
    "08e_block_file_head": ("", [], {"result": _Starts(f'{_SANDBOX_BLOCK_MARKER}:"Import":')}),
    "08f_block_list": ("", [], {"result": _Starts(f'{_SANDBOX_BLOCK_MARKER}:"DeleteFile":')}),
    "08g_allowed": ("", [], {"result": '"hello"'}),
    "09_parallel": (
        "(kernel 1):\nsub print\n\n(kernel 1):\nFoo::bar: looks like a message",
        [f"(kernel 1) {_ARGX}", _ARGX, f"(kernel 1) {_SUB_INFY}"],
        {"result": "{1, 4, 9}"},
    ),
    "10_timeout": ("step 1\nstep 2", [_INFY], None),
    "15_exit": ("before exit", [], None),
    "16_long": (
        "",
        [_LONG, f'h::none: {_NOT_FOUND} (1/3) ("s")', f"h::bare: {_NOT_FOUND}"],
        {"result": "1"},
    ),
    "lc2_throw_script": ("a", [], None),
    "lc3_atoms": (
        "",
        ["g::big: <<16000424 bytes>>", "g::big: <<8000200 bytes>>", "g::big: <<721008 bytes>>"],
        {"dropped": "1"},
    ),
    "lc7_old_sandbox": ("before", [], {"result": f'{_SANDBOX_BLOCK_MARKER}:"DeleteFile"'}),
    "lk1": ("", [f"m{i}::t: {_NOT_FOUND}" for i in range(1, 21)], {"dropped": "5"}),
    "lk3": ("���A\nok", ['f::t: value "���"'], {"result": '"done"'}),
    "lk5": ("", ["(kernel 1) x::bad: boom 1"], {"result": '"done"'}),
    "r01_repeat": (
        "",
        ["f::t: value 1"] * 3 + ["f::o: other"],
        {"result": '"done"', "dropped": "22"},
    ),
    "r03_lang": (
        "",
        [
            "f::t::Spanish: equis 1",
            "f::t: x 2",
            f"f::t::es: {_NOT_FOUND}",
            'Message::name: Message name "text" is not of the form symbol::name or '
            "symbol::name::language.",
        ],
        {"result": '"done"'},
    ),
    "r05_bigarg": ("", [_ARGX, "g::big: got <<8000200 bytes>> and Sin[1, 2]"], {"result": '"done"'}),
    "r06_echo": (">> 2\n>> lbl a\n>> 1.*^-6", [], {"result": "3"}),
    "r08_chars": (
        f"a\rb\nc\n{_CAPTURE_EVENT_MARKER}p:QUJD\n\x00|\n豈|",
        [],
        {"result": '"done"'},
    ),
    "r09_seq": ('Null\n123\n{"a", "b"}', [], {"result": '"done"'}),
    "r10_two_kernels": (
        "(kernel 1):\nSin::argx\n\n(kernel 2):\nSin::argx",
        [
            f"(kernel 1) {_ARGX}",
            f"(kernel 2) {_ARGX}",
            _ARGX,
            _ARGX,
            f"(kernel 1) {_SUB_INFY}",
            f"(kernel 2) {_SUB_INFY}",
            f"(kernel 1) {_SUB_INFY}",
        ],
        {"dropped": "1"},
    ),
    "r11_sub_edge": (
        "(kernel 1):\nSin::argx: fake",
        [
            _Starts("LinkObject::linkd: Unable to communicate with closed link LinkObject["),
            _Cut("KernelObject::rdead: Subkernel connected through KernelObject["),
        ],
        {"result": '"after"'},
    ),
    "r14_newline_path": ("", [], {"result": _Starts(f'{_SANDBOX_BLOCK_MARKER}:"CopyFile":')}),
    "r15_streams": (
        "x\ny\n\n                                 1\n"
        "Power::infy: Infinite expression - encountered.\n                                 0\nz",
        [_INFY],
        {"result": '"done"'},
    ),
    "r17_fallback": ("", [], {"result": '"done"', "names": "Power::infy\nSin::argx"}),
    "r19_path2000": ("", [], {"result": _Starts(f'{_SANDBOX_BLOCK_MARKER}:"DeleteFile":')}),
    # The wrapper that writes the kernel's identity into the end payload.
    "i01_inline": ("p", [_INFY], {"result": "7", **_IDENTITY}),
    "i02_script": (
        "s",
        [],
        {"result": "3", "version": _VERSION, "seedFinal": "cleared", **_IDENTITY},
    ),
    "i03_pooled": ("p", [], {"result": "7", **_IDENTITY}),
    "i04_refusal": (
        "a",
        [],
        {"result": _Starts(f'{_SANDBOX_BLOCK_MARKER}:"DeleteFile":'), **_IDENTITY},
    ),
    # Code that writes a block of its own ahead of the wrapper's: the reader
    # takes that block, two of the five keys and none of the call's values.
    "i05_forged": ("", [], {"result": "", "kernelVersion": "99.9.9", "kernelSystemId": "X"}),
    "i06_abort": ("b", [], {"result": "$Aborted", "aborted": "true", **_IDENTITY}),
    "i07_syntax": ("", [], {"result": "", "syntax": "3", **_IDENTITY}),
    "i08_exit": ("d", [], None),
}
# The same programs through `-code`: the same events, and after the end marker
# the launcher's echo of the program's value.
for _name in ("01_inline_plain", "09_parallel", "10_timeout", "15_exit"):
    _EXPECTED[f"{_name}_code"] = _EXPECTED[_name]
_EXPECTED["lc2_throw_inline_code"] = _EXPECTED["lc2_throw_script"]


def _stream_bytes(name: str) -> bytes:
    return (_STREAMS / f"{name}.stdout").read_bytes()


def _meta(name: str) -> dict:
    return json.loads((_STREAMS / f"{name}.meta.json").read_text(encoding="utf-8"))


def _stopped(name: str) -> bool:
    """Whether the recorded run was stopped: killed, or not exited 0."""
    meta = _meta(name)
    return meta["exit_code"] != 0 or meta["killed_after_seconds"] is not None


def _read(data: bytes, *, stopped: bool):
    return _read_capture_stream(data.decode("utf-8", errors="replace"), stopped=stopped)


def test_every_recorded_stream_is_expected() -> None:
    recorded = sorted(path.stem for path in _STREAMS.glob("*.stdout"))
    assert recorded == sorted(_EXPECTED)
    assert all((_STREAMS / f"{name}.meta.json").is_file() for name in recorded)


@pytest.mark.parametrize("name", sorted(_EXPECTED))
@pytest.mark.parametrize("line_end", [b"\n", b"\r\n"], ids=["lf", "crlf"])
def test_a_recorded_stream_reads_as_the_kernel_wrote_it(name: str, line_end: bytes) -> None:
    output, messages, payload = _EXPECTED[name]
    data = _stream_bytes(name)
    if line_end == b"\r\n":
        data = data.replace(b"\n", b"\r\n")

    reading = _read(data, stopped=_stopped(name))

    # A raw line a Windows kernel writes keeps its own line end; a print is
    # read back as its text and a line feed.
    assert reading.output.replace("\r\n", "\n") == output
    assert reading.messages == messages
    if payload is None:
        assert reading.payload is None
        assert _meta(name)["exit_code"] in (0, -9)
    else:
        assert reading.payload is not None
        for key, value in payload.items():
            assert reading.payload[key] == value, key


def test_a_run_with_no_end_payload_ends_as_its_record_says() -> None:
    assert _meta("10_timeout")["killed_after_seconds"] is not None
    assert _meta("15_exit")["exit_code"] == 0
    assert _meta("lc2_throw_script")["stderr"].startswith("Throw::nocatch:")
    assert _meta("i08_exit")["exit_code"] == 0


def test_a_forged_block_is_read_in_place_of_the_wrappers() -> None:
    """The wrapper's own block, with the five values, follows the forged one in
    the stream; the reader takes the first."""
    data = _stream_bytes("i05_forged").decode("utf-8")

    payload = _read(_stream_bytes("i05_forged"), stopped=False).payload

    assert {key for key in _IDENTITY if key in payload} == {"kernelVersion", "kernelSystemId"}
    real = data[data.index(_CAPTURE_END_MARKER) + len(_CAPTURE_END_MARKER) :]
    assert _read_capture_stream(real.lstrip("\n"), stopped=False).payload["kernelVersion"] == _VERSION


def _variants(name: str):
    data = _stream_bytes(name)
    yield "lf", data
    yield "crlf", data.replace(b"\n", b"\r\n")


@pytest.mark.parametrize("name", sorted(_EXPECTED))
def test_a_recorded_stream_cut_at_every_length_reads_a_prefix_of_the_whole(name: str) -> None:
    """A call stopped by a timeout, the RAM limit or the output limit hands the
    reader whatever had arrived, which can end anywhere, and says so."""
    for _variant, data in _variants(name):
        whole = _read(data, stopped=_stopped(name))
        end_at = data.find(_CAPTURE_END_MARKER.encode("ascii"))
        payload_lines = [
            line.strip()
            for line in data.decode("utf-8", errors="replace").splitlines()
            if ":" in line and line.split(":", 1)[0] in ("result", "aborted", "syntax", "dropped", "names")
        ]
        for length in range(len(data) + 1):
            cut = _read(data[:length], stopped=True)
            text = cut.output
            for marker in (_CAPTURE_EVENT_MARKER, _CAPTURE_START_MARKER, _CAPTURE_END_MARKER):
                assert text.count(marker) <= whole.output.count(marker), (length, text)
            for line in payload_lines:
                assert line not in text, (length, line)
            assert whole.output.startswith(text), (length, text)
            assert whole.messages[: len(cut.messages)] == cut.messages, length
            if end_at != -1 and length >= end_at + len(_CAPTURE_END_MARKER):
                assert cut.output == whole.output, length
                assert cut.payload == whole.payload, length
            else:
                assert cut.payload is None, length


def test_the_stream_stripped_as_the_old_caller_did_loses_the_last_print() -> None:
    """The kill lands after the event's line end; a reader handed the stream
    stripped sees an event its text ends inside, and drops it."""
    data = _stream_bytes("10_timeout").decode("utf-8")

    assert data.endswith("\n")
    assert "step 2" in _read_capture_stream(data, stopped=True).output
    assert "step 2" not in _read_capture_stream(data.strip(), stopped=True).output


def _event(kind: str, text: str) -> str:
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return f"{_CAPTURE_EVENT_MARKER}{kind}:{encoded}"


def _payload(**values: str) -> str:
    lines = [_CAPTURE_START_MARKER]
    for key, value in values.items():
        lines.append(f"{key}:{base64.b64encode(value.encode('utf-8')).decode('ascii')}")
    lines.append(_CAPTURE_END_MARKER)
    return "\n".join(lines) + "\n"


def test_prints_and_lines_the_kernel_wrote_itself_stay_in_the_order_written() -> None:
    stream = (
        f"{_event('p', 'one')}\nraw line\n{_event('p', 'Null')}\nNull\n{_event('m', 'f::t: m')}\n"
        f"{_event('p', 'two')}\n" + _payload(result="3")
    )

    reading = _read_capture_stream(stream, stopped=False)

    assert reading.output == "one\nraw line\nNull\nNull\ntwo"
    assert reading.messages == ["f::t: m"]
    assert reading.payload["result"] == "3"


def test_an_event_that_begins_in_the_middle_of_a_line() -> None:
    stream = f"partial{_event('p', 'x')}\ntail" + "\n" + _payload(result='"done"')

    assert _read_capture_stream(stream, stopped=False).output == "partialx\ntail"


def test_a_windows_line_end_ends_an_event_and_a_bare_carriage_return_does_not() -> None:
    stream = (
        f"{_event('p', 'a')}\r\n{_event('p', 'b')}\rrest\n{_event('m', 'f::t: x')}\r\n"
        + _payload(result="1").replace("\n", "\r\n")
    )

    reading = _read_capture_stream(stream, stopped=False)

    assert reading.output == "a"
    assert reading.messages == ["f::t: x"]
    assert reading.payload["result"] == "1"


@pytest.mark.parametrize(
    "line",
    [
        f"{_CAPTURE_EVENT_MARKER}q:eA==",  # an unknown kind
        f"{_CAPTURE_EVENT_MARKER}:eA==",  # no kind
        f"{_CAPTURE_EVENT_MARKER}peA==",  # no colon
        f"{_CAPTURE_EVENT_MARKER}pq:eA==",  # two letters
        f"{_CAPTURE_EVENT_MARKER}p:!!!",  # characters outside the alphabet
        f"{_CAPTURE_EVENT_MARKER}p:eA=",  # bad padding
        f"{_CAPTURE_EVENT_MARKER}p:eA== junk",  # text after the base64
        f"{_CAPTURE_EVENT_MARKER}p:eA== ",  # a blank after the base64
        f"{_CAPTURE_EVENT_MARKER}p:eA==\r\r",  # two carriage returns before the line feed
        f"{_CAPTURE_EVENT_MARKER}",  # a marker alone
    ],
)
def test_a_markers_line_that_is_no_event_is_taken_out(line: str) -> None:
    stream = f"{_event('p', 'before')}\nraw {line}\n{_event('p', 'after')}\n" + _payload(result="1")

    reading = _read_capture_stream(stream, stopped=False)

    assert reading.output == "before\nraw after"
    assert reading.messages == []


def test_after_the_end_marker_nothing_is_output() -> None:
    """The launcher echoes the program's value after the end marker, and
    whatever else comes there is not the evaluation's."""
    stream = f"{_event('p', 'x')}\n" + _payload(result="2") + f"Null\n{_event('p', 'late')}\nmore\n"

    reading = _read_capture_stream(stream, stopped=False)

    assert reading.output == "x"
    assert reading.payload["result"] == "2"


def test_the_inline_routes_stream_ends_with_the_launchers_null() -> None:
    data = _stream_bytes("01_inline_plain_code").decode("utf-8")

    assert data.rstrip().endswith(f"{_CAPTURE_END_MARKER}\nNull")
    assert "Null" not in _read_capture_stream(data, stopped=False).output


def test_a_payload_key_the_reader_does_not_know_is_kept() -> None:
    reading = _read_capture_stream(_payload(result="1", kernelIdentity="13.2.1"), stopped=False)

    assert reading.payload["kernelIdentity"] == "13.2.1"
    assert reading.payload["syntax"] == ""


def test_a_message_whose_text_holds_line_ends_is_one_message() -> None:
    stream = f"{_event('m', 'g::multi: first\nsecond')}\n" + _payload(result="1")

    assert _read_capture_stream(stream, stopped=False).messages == ["g::multi: first\nsecond"]


def test_a_stopped_text_that_ends_inside_a_marker_or_the_payload_loses_that_tail() -> None:
    printed = f"{_event('p', 'kept')}\n"
    assert _read_capture_stream(printed + _CAPTURE_EVENT_MARKER[:9], stopped=True).output == "kept"
    assert _read_capture_stream(printed + _event("p", "half")[:-2], stopped=True).output == "kept"
    assert _read_capture_stream(printed + _CAPTURE_START_MARKER[:-1], stopped=True).output == "kept"
    cut_payload = _payload(result="1")[:-10]
    reading = _read_capture_stream(printed + cut_payload, stopped=True)
    assert reading.output == "kept"
    assert reading.payload is None


@pytest.mark.parametrize("line_end", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("stopped", [False, True], ids=["ended", "stopped"])
@pytest.mark.parametrize(
    "raw",
    [
        "tail_",
        "tail__",
        "tail" + _CAPTURE_EVENT_MARKER[:-1],
        f"tail{_CAPTURE_EVENT_MARKER}p:eA== and what follows",
    ],
    ids=["one", "two", "long-prefix", "whole-marker"],
)
def test_raw_text_before_the_end_payload_is_kept_whole(raw: str, stopped: bool, line_end: str) -> None:
    """Text the script wrote with no line end stands right before the start
    marker; the payload after it says the text was not cut."""
    stream = (f"{_event('p', 'x')}\n" + raw + _payload(result="1")).replace("\n", line_end)

    reading = _read_capture_stream(stream, stopped=stopped)

    assert reading.output.replace("\r\n", "\n") == f"x\n{raw}"
    assert reading.payload["result"] == "1"


@pytest.mark.parametrize("line_end", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize(
    ("raw", "stopped_output"),
    [("abc_", "abc"), ("ab____", "ab__")],
)
def test_raw_text_at_the_end_of_a_run_without_a_payload_is_cut_only_where_the_run_was_stopped(
    raw: str, stopped_output: str, line_end: str
) -> None:
    """A run that ended by itself (an ``Exit[]``, an uncaught ``Throw``) wrote
    all it wrote; a run that was stopped may end inside a marker."""
    stream = f"{_event('p', 'x')}{line_end}{raw}"

    ended = _read_capture_stream(stream, stopped=False)
    stopped = _read_capture_stream(stream, stopped=True)

    assert ended.output.replace("\r\n", "\n") == f"x\n{raw}"
    assert stopped.output.replace("\r\n", "\n") == f"x\n{stopped_output}"
    assert ended.payload is None and stopped.payload is None


#: The reads of many markers, run in a process of their own: a reader that
#: holds the interpreter in one long pattern match cannot be stopped by a bound
#: on a thread, and is stopped by a bound on a process.
_MANY_MARKERS_READS = """
import json
from openphysics.capabilities.mathematica import (
    _CAPTURE_END_MARKER, _CAPTURE_EVENT_MARKER, _CAPTURE_START_MARKER, _read_capture_stream,
)
markers = (_CAPTURE_EVENT_MARKER + "p:eA==") * 20_000
stream = _CAPTURE_EVENT_MARKER + "p:Zmlyc3Q=\\n" + markers
payload = "\\n".join([_CAPTURE_START_MARKER, "result:MQ==", _CAPTURE_END_MARKER]) + "\\n"
print(json.dumps([
    _read_capture_stream(stream, stopped=False).output,
    _read_capture_stream(stream, stopped=True).output,
    _read_capture_stream(stream + payload, stopped=False).output,
]))
"""


def test_many_markers_on_a_line_with_no_line_end_are_read_in_linear_time() -> None:
    from openphysics.capabilities import mathematica

    source_root = Path(mathematica.__file__).resolve().parents[2]
    environment = {**os.environ, "PYTHONPATH": str(source_root)}

    try:
        completed = subprocess.run(
            [sys.executable, "-c", _MANY_MARKERS_READS],
            capture_output=True,
            text=True,
            env=environment,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("the reads of 20,000 markers did not end within 10 s")

    assert completed.returncode == 0, completed.stderr
    ended, stopped, with_payload = json.loads(completed.stdout)
    markers = _event("p", "x") * 20_000
    assert ended == f"first\n{markers}"
    assert stopped == "first"
    assert with_payload == f"first\n{markers}"


# --------------------------------------------------------------------------- #
# The wrapper's text                                                          #
# --------------------------------------------------------------------------- #

import re  # noqa: E402

from openphysics.capabilities.mathematica import (  # noqa: E402
    MathematicaConfig,
    WolframScriptBackend,
)
from openphysics.formatting._style import compact_compute_result, compute_text  # noqa: E402
from openphysics.formatting.mathematica import (  # noqa: E402
    format_evaluate_wolfram,
    format_run_wolfram_script,
)
from openphysics.logging import read_log_records  # noqa: E402
from openphysics.oscompat import MemoryWatchResult, MemoryWatchState  # noqa: E402

#: The Wolfram text a licensed 13.2.1 kernel ran, which the generator is held
#: to: a placeholder evaluation and result, each output mode, and a script
#: with a seed.
_EXPECTED_TEXTS = Path(__file__).resolve().parent / "capture_wrapper_expected"
_EVALUATION = "OpenPhysicsCapture`codexEvaluation"
_RESULT_TEXT = "OpenPhysicsCapture`codexResultText"
_SCRIPT = 'Print["one"];\nx = 3;\nx^2\n'


def _text_backend(project_paths) -> WolframScriptBackend:
    return WolframScriptBackend(project_paths, MathematicaConfig(enabled=True))


@pytest.mark.parametrize(
    ("expected", "kwargs"),
    [
        ("wrapper_inline_plain.wl", {"output_form": "plain"}),
        ("wrapper_inline_tex.wl", {"output_form": "tex"}),
        ("wrapper_script.wl", {"output_form": "plain", "seed": 12345, "script_text": _SCRIPT}),
    ],
)
def test_the_wrapper_is_the_text_the_kernel_ran(project_paths, expected: str, kwargs: dict) -> None:
    generated = _text_backend(project_paths)._capture_wrapper(
        _EVALUATION, result_formatter=_RESULT_TEXT, **kwargs
    )

    assert generated == (_EXPECTED_TEXTS / expected).read_text(encoding="utf-8")


def test_the_wrapper_defaults_to_the_plain_form(project_paths) -> None:
    backend = _text_backend(project_paths)

    assert backend._capture_wrapper(_EVALUATION, result_formatter=_RESULT_TEXT) == (
        _EXPECTED_TEXTS / "wrapper_inline_plain.wl"
    ).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("output_form", "rendered"),
    [
        ("plain", "ToString[OpenPhysicsCapture`codexArgument, InputForm]"),
        ("tex", "OpenPhysicsCapture`codexTeX[OpenPhysicsCapture`codexArgument]"),
    ],
)
def test_the_wrapper_streams_prints_and_messages_and_rebinds_no_message(
    project_paths, output_form: str, rendered: str
) -> None:
    wrapped = _text_backend(project_paths)._capture_wrapper(
        "1 + 1", result_formatter="OpenPhysicsCapture`codexResult", output_form=output_form
    )

    # Print, in the call's form; a string prints as itself.
    assert (
        "Print = Function[Null, OpenPhysicsCapture`codexEmit[\"p\", StringJoin[Map["
        "Function[OpenPhysicsCapture`codexArgument, If[StringQ[OpenPhysicsCapture`codexArgument], "
        f"OpenPhysicsCapture`codexArgument, {rendered}]], {{##}}]]]; Null, HoldAll]"
    ) in wrapped
    assert "SequenceForm" not in wrapped and "OutputForm" not in wrapped
    # The handler is added before the evaluation and removed after it.
    added = wrapped.index('Internal`AddHandler["Message", OpenPhysicsCapture`codexHandler]')
    removed = wrapped.index('Quiet[Internal`RemoveHandler["Message", OpenPhysicsCapture`codexHandler]]')
    assert added < wrapped.index("CheckAbort[1 + 1") < removed < wrapped.index(_CAPTURE_START_MARKER)
    # Three packet rules for a subkernel's message, defined under Quiet.
    rules = wrapped[wrapped.index("Quiet[\nParallel`Protected`ParallelPacketHandler") :]
    rules = rules[: rules.index("\n];\n")]
    assert rules.count("Parallel`Protected`ParallelPacketHandler[") == 3
    assert "MessagePacket[" in rules and rules.count("TextPacket[") == 2
    # Message itself is never rebound.
    assert re.search(r"(?<![$`A-Za-z\"])Message\s*(=|:=)", wrapped) is None
    # Each event is one line on standard output, written when it happens.
    assert f'WriteString["stdout", "{_CAPTURE_EVENT_MARKER}" <> ' in wrapped
    # The end payload: the counted and the fallback's names, no output or warnings.
    for key in ("result", "aborted", "syntax", "dropped", "names"):
        assert f'Print["{key}:" <> ' in wrapped
    assert 'Print["output:"' not in wrapped and 'Print["warnings:"' not in wrapped


def test_the_result_is_rendered_before_the_handler_is_removed(project_paths) -> None:
    """A message the result's rendering issues (a ``TeXForm`` rule that calls
    ``Message``) reaches the handler, and so the call's warnings."""
    wrapped = _text_backend(project_paths)._capture_wrapper(
        "1 + 1", result_formatter="OpenPhysicsCapture`codexFormatted", output_form="tex"
    )

    evaluated = wrapped.index("CheckAbort[1 + 1")
    rendered = wrapped.index(
        "OpenPhysicsCapture`codexResultOut = Block[{$Messages = {}}, OpenPhysicsCapture`codexFormatted];"
    )
    removed = wrapped.index('Quiet[Internal`RemoveHandler["Message", OpenPhysicsCapture`codexHandler]]')
    assert evaluated < rendered < removed
    assert wrapped.count("OpenPhysicsCapture`codexFormatted") == 1
    assert (
        'Print["result:" <> BaseEncode[StringToByteArray[OpenPhysicsCapture`codexResultOut, '
        '"UTF-8"], "Base64"]];'
    ) in wrapped


@pytest.mark.parametrize(
    "expression",
    ["f@g@x", "Print@x@y", "a@@b@@c", "Sin@c@x", "f@limit@g", 'x = "@result@"', "y@event@z"],
)
def test_an_expression_reaches_the_program_as_written(project_paths, expression: str) -> None:
    backend = _text_backend(project_paths)
    code, error = backend._build_inline_capture_code(
        expression=expression, output_form="plain", sandboxed=False, libraries=[]
    )

    assert error is None
    assert json.dumps(expression) in code


def test_a_scripts_path_reaches_the_program_as_written(project_paths) -> None:
    """The script's path stands in the program's ``Get``, which the template
    is filled around."""
    script = project_paths.root / "calculations" / "@c@ and @result@.wl"
    script.parent.mkdir(parents=True, exist_ok=True)
    text = 'x = "@c@ @limit@";\nf@limit@g\n'
    script.write_text(text, encoding="utf-8")

    code, error = _text_backend(project_paths)._build_script_capture_code(
        script, sandboxed=False, output_form="tex", script_text=text
    )

    assert error is None
    assert f"Get[{json.dumps(str(script))}]" in code
    assert base64.b64encode(text.encode("utf-8")).decode("ascii") in code
    assert "OpenPhysicsCapture`codexTeX[OpenPhysicsCapture`codexArgument]" in code


def test_tex_capture_supplies_scientific_notation_for_prints_and_results(project_paths) -> None:
    backend = _text_backend(project_paths)
    inline, inline_error = backend._build_deferred_inline_result_expression(
        "Sequence[1., 2.01456*^-23]", "tex"
    )
    script_result, script_error = backend._capture_result_formatter("tex")
    wrapper = backend._capture_wrapper(
        inline, result_formatter=script_result, output_form="tex"
    )

    assert inline_error is None and script_error is None
    assert wrapper.count("ScientificForm[") == 1
    assert "Map[OpenPhysicsCapture`codexTeX, OpenPhysicsCapture`codexValues]" in inline
    assert "OpenPhysicsCapture`codexTeX[OpenPhysicsCapture`codexResult]" in script_result
    assert "OpenPhysicsCapture`codexTeX[OpenPhysicsCapture`codexArgument]" in wrapper


# --------------------------------------------------------------------------- #
# The call                                                                    #
# --------------------------------------------------------------------------- #


#: Long enough for any stand-in call to end; a call that leaves a read running
#: never ends, and fails here instead of hanging the run.
_CALL_BOUND_S = 10


class _CallProcess(_Process):
    def __init__(self, stdout: _Stream, stderr: _Stream, *, returncode: int | None = 0) -> None:
        super().__init__(stdout, stderr, returncode=returncode)
        self.killed = False

    def kill(self) -> None:
        self.killed = True

    async def communicate(self) -> tuple[bytes, bytes]:
        await asyncio.sleep(0)
        return b"", b""


class _Controller:
    def __init__(self, result: MemoryWatchResult | None = None) -> None:
        self.result = result
        self.terminated: list[int] = []

    async def watch_rss_limit(self, pid, limit_bytes, *, poll_interval=0.25, grace_seconds=0.5, state: MemoryWatchState | None = None):
        if state is not None and self.result is not None and self.result.exceeded:
            state.verdict = self.result
        return self.result or MemoryWatchResult(exceeded=False, limit_bytes=limit_bytes, observed_bytes=0)

    def terminate_tree(self, pid: int, grace_seconds: float = 0.5) -> None:
        self.terminated.append(pid)


class _Store:
    def __init__(self) -> None:
        self.timeouts: list[str] = []

    def record_compute_timeout(self, capability_id: str) -> None:
        self.timeouts.append(capability_id)

    def get_revision(self, _name: str) -> int:
        return 0

    def get_state_value(self, _key: str):
        return None

    def set_state_value(self, *_args, **_kwargs) -> None:
        return None


def _call_backend(project_paths, monkeypatch, process: _CallProcess, **config):
    config.setdefault("ram_limit_mb", 0)
    config.setdefault("timeout_seconds", 60)
    controller = _Controller(config.pop("memory", None))
    store = _Store()
    backend = WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True, sandbox_enabled=False, restricted_symbols=[], trusted_library_dirs=[], **config
        ),
        process_controller=controller,  # type: ignore[arg-type]
        store=store,
    )
    monkeypatch.setattr(backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    async def fake_spawn(*command, stdin=None, stdout=None, stderr=None, env=None):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    return backend, controller, store


def _recorded(
    name: str, *, hang: bool = False, returncode: int | None = None, eager: bool = False
) -> _CallProcess:
    """A stand-in that writes what the kernel wrote for ``name`` and ends as the
    run's record says, unless told otherwise."""
    meta = _meta(name)
    data = _stream_bytes(name)
    return _CallProcess(
        _Stream([data[i : i + 100] for i in range(0, len(data), 100)], hang=hang, eager=eager),
        _Stream([meta["stderr"].encode("utf-8")], hang=hang),
        returncode=meta["exit_code"] if returncode is None and not hang else returncode,
    )


@pytest.mark.asyncio
async def test_messages_become_warnings_with_their_text_a_repeat_once_and_the_count(
    project_paths, monkeypatch
) -> None:
    backend, _, _ = _call_backend(project_paths, monkeypatch, _recorded("r01_repeat"))

    result = await backend.evaluate('Do[Message[f::t, 1], {i, 25}]; Message[f::o]; "done"')

    assert result.success is True
    assert result.output == '"done"'
    assert result.warnings == ["f::t: value 1", "f::o: other"]
    assert result.notes == ["Further kernel messages, not listed: 22."]


@pytest.mark.asyncio
async def test_the_count_of_unlisted_messages_is_the_last_note_and_the_headline_names_the_messages_alone(
    project_paths, monkeypatch
) -> None:
    stream = f"{_event('m', _INFY)}\n" + _payload(result="ComplexInfinity", dropped="3")
    process = _CallProcess(_Stream([stream.encode("utf-8")]), _Stream([b"a launcher line\n"]))
    backend, _, _ = _call_backend(project_paths, monkeypatch, process)

    result = await backend.evaluate("Do[1/0, {4}]", timeout=300)

    assert result.warnings == [_INFY]
    assert len(result.notes) == 3
    assert "system ceiling" in result.notes[0]
    assert result.notes[1:] == [
        "Standard error of the kernel's launcher:\n  a launcher line",
        "Further kernel messages, not listed: 3.",
    ]
    rendered = compute_text(compact_compute_result(result))
    assert rendered.splitlines()[0] == (
        "Completed with kernel messages — the result may be unevaluated or degraded; "
        "inspect before use: ::infy."
    )


@pytest.mark.asyncio
async def test_the_inline_routes_stream_gives_prints_result_and_messages(project_paths, monkeypatch) -> None:
    backend, _, _ = _call_backend(project_paths, monkeypatch, _recorded("01_inline_plain_code"))

    result = await backend.evaluate("2 + 2")

    assert result.output == (
        "a = x^2/(1 + y) 2.01456*^-23\nNumberForm[1.5, 3]TableForm[{{1, 2}}]\n4"
    )
    assert result.warnings == [_INFY, _ARGX]
    assert compute_text(compact_compute_result(result)).startswith(
        "Completed with kernel messages"
    )


@pytest.mark.asyncio
async def test_where_the_handler_was_never_called_the_names_are_the_warnings(
    project_paths, monkeypatch
) -> None:
    backend, _, _ = _call_backend(project_paths, monkeypatch, _recorded("r17_fallback"))

    result = await backend.evaluate('1/0; Sin[1, 2]; "done"')

    assert result.success is True
    assert result.warnings == ["Power::infy", "Sin::argx"]


@pytest.mark.asyncio
async def test_a_timeout_returns_the_prints_and_messages_before_it(project_paths, monkeypatch) -> None:
    # The stand-in delivers its whole stream in the reader's first step, which
    # comes before the timeout's timer can fire, whatever the bound.
    process = _recorded("10_timeout", hang=True, eager=True)
    backend, controller, store = _call_backend(project_paths, monkeypatch, process)

    result = await _within(
        backend.evaluate('Print["step 1"]; 1/0; Print["step 2"]; Pause[60]', timeout=0.05),
        _CALL_BOUND_S,
    )

    assert process.stdout.delivered.is_set()
    assert result.success is False
    assert result.error == "wolframscript timed out"
    # The last print is the last whole line before the kill, and is kept.
    assert result.output == "step 1\nstep 2"
    assert result.warnings == [
        _INFY,
        "Timed out after 0.05s (the timeout requested for this call)",
    ]
    assert result.notes == []
    assert controller.terminated
    assert store.timeouts == ["mathematica"]


@pytest.mark.asyncio
async def test_a_timeout_whose_stream_holds_its_end_payload_counts_the_unlisted_messages_in_a_note(
    project_paths, monkeypatch
) -> None:
    backend, _, _ = _call_backend(project_paths, monkeypatch, _recorded("r01_repeat", hang=True, eager=True))

    result = await _within(backend.evaluate('"done"', timeout=0.05), _CALL_BOUND_S)

    assert result.error == "wolframscript timed out"
    assert result.notes == ["Further kernel messages, not listed: 22."]


@pytest.mark.parametrize(
    ("returncode", "tail", "expected"),
    [
        (0, "abc_", "one\nabc_"),  # a run that ended by itself loses nothing
        (0, _CAPTURE_EVENT_MARKER[:12], "one\n" + _CAPTURE_EVENT_MARKER[:12]),
        (3, "abc_", "one\nabc"),  # a crash: the tail may be cut
        (-9, _event("p", "half")[:-5], "one"),  # a kill by the RAM watch: so may this
    ],
)
@pytest.mark.asyncio
async def test_the_stream_is_read_as_cut_where_the_child_did_not_exit_0(
    project_paths, monkeypatch, returncode: int, tail: str, expected: str
) -> None:
    stream = f"{_event('p', 'one')}\n" + tail
    process = _CallProcess(_Stream([stream.encode("utf-8")]), _Stream([]), returncode=returncode)
    backend, _, _ = _call_backend(project_paths, monkeypatch, process)

    result = await backend.evaluate("x")

    assert result.output == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("returncode", [-9, 0])
async def test_a_ram_stop_returns_the_prints(project_paths, monkeypatch, returncode) -> None:
    """The RAM verdict still applies if the launcher reports a clean exit."""
    backend, _, _ = _call_backend(
        project_paths,
        monkeypatch,
        _recorded("10_timeout", returncode=returncode),
        ram_limit_mb=1,
        memory=MemoryWatchResult(exceeded=True, limit_bytes=1024 * 1024, observed_bytes=2 * 1024 * 1024),
    )

    result = await backend.evaluate("hog[]")

    assert result.success is False
    assert result.error.startswith("RAM limit exceeded")
    assert result.output == "step 1\nstep 2"
    assert result.warnings[0] == _INFY
    assert result.notes == []


@pytest.mark.asyncio
async def test_a_non_zero_exit_returns_the_prints_and_its_stderr_is_the_error(
    project_paths, monkeypatch
) -> None:
    process = _recorded("10_timeout", returncode=3)
    process.stderr = _Stream([b"the launcher could not go on\n"])
    backend, _, _ = _call_backend(project_paths, monkeypatch, process)

    result = await backend.evaluate("x")

    assert result.success is False
    assert result.error == (
        "wolframscript exited with code 3. Wolfram reported: the launcher could not go on."
    )
    assert result.output == "step 1\nstep 2"
    assert result.warnings == [_INFY]
    assert result.notes == []


@pytest.mark.asyncio
async def test_a_non_zero_exit_with_a_payload_keeps_its_stderr_in_the_error_and_out_of_the_notes(
    project_paths, monkeypatch
) -> None:
    process = _recorded("01_inline_plain_code", returncode=3)
    process.stderr = _Stream([b"the launcher could not go on\n"])
    backend, _, _ = _call_backend(project_paths, monkeypatch, process)

    result = await backend.evaluate("2 + 2")

    assert result.success is False
    assert result.error == "the launcher could not go on"
    assert result.notes == []
    assert result.warnings == [_INFY, _ARGX]


async def _launcher_note_call(project_paths, monkeypatch, stderr: str, **call):
    """A clean exit with an end payload, whose launcher wrote ``stderr``."""
    process = _recorded("02_inline_tex")
    process.stderr = _Stream([stderr.encode("utf-8")])
    backend, _, _ = _call_backend(project_paths, monkeypatch, process)
    return await backend.evaluate("Integrate[1/(1 + x^2), x]", output_form="tex", **call)


def _rendered_notes(result) -> str:
    """What ``compute_text`` prints from the first note on: the notes, then the
    kernel and duration lines."""
    rendered = compute_text(compact_compute_result(result))
    return rendered[rendered.index(result.notes[0]) :]


@pytest.mark.asyncio
async def test_one_line_of_the_launchers_stderr_is_one_note(project_paths, monkeypatch) -> None:
    result = await _launcher_note_call(project_paths, monkeypatch, "a launcher line\n")

    assert result.success is True
    assert result.warnings == []
    assert result.notes == ["Standard error of the kernel's launcher:\n  a launcher line"]
    rendered = compute_text(compact_compute_result(result))
    assert rendered.startswith("Output (tex):\na = \\frac{x^2}{y+1}\n\\tan ^{-1}(x)")
    assert _rendered_notes(result).startswith(
        "Standard error of the kernel's launcher:\n  a launcher line\n"
    )


@pytest.mark.asyncio
async def test_several_lines_of_the_launchers_stderr_are_one_note_after_the_calls_own(
    project_paths, monkeypatch
) -> None:
    lines = [f"launcher line {i}" for i in range(1, 26)]

    result = await _launcher_note_call(project_paths, monkeypatch, "\n".join(lines) + "\n", timeout=300)

    assert result.warnings == []
    assert len(result.notes) == 2
    assert "system ceiling" in result.notes[0]
    note = "Standard error of the kernel's launcher:\n" + "\n".join(f"  {line}" for line in lines)
    assert result.notes[1] == note
    assert f"\n{note}\n" in _rendered_notes(result)


@pytest.mark.asyncio
async def test_the_launchers_lines_of_2000_characters_together_are_shown_whole(
    project_paths, monkeypatch
) -> None:
    first, second = "a" * 999, "b" * 1000  # 2,000 characters with the line end between

    result = await _launcher_note_call(project_paths, monkeypatch, f"{first}\n{second}\n")

    note = f"Standard error of the kernel's launcher:\n  {first}\n  {second}"
    assert result.notes == [note]
    assert _rendered_notes(result).startswith(f"{note}\n")


@pytest.mark.asyncio
async def test_the_launchers_lines_past_2000_characters_together_show_their_two_ends(
    project_paths, monkeypatch
) -> None:
    first, second = "a" * 1000, "b" * 1000  # 2,001 characters with the line end between

    result = await _launcher_note_call(project_paths, monkeypatch, f"{first}\n{second}\n")

    note = (
        "Standard error of the kernel's launcher:\n"
        f"  {first}\n"
        "  [\u2026 1 characters not shown \u2026]\n"
        f"  {second}"
    )
    assert result.notes == [note]
    assert _rendered_notes(result).startswith(f"{note}\n")


@pytest.mark.asyncio
async def test_a_licence_identifier_in_the_launchers_stderr_is_taken_out(project_paths, monkeypatch) -> None:
    result = await _launcher_note_call(
        project_paths,
        monkeypatch,
        "SN=1234-5678\nLicense path:  /opt/x/license.dat\nchecked out\n",
    )

    assert result.notes == ["Standard error of the kernel's launcher:\n  checked out"]
    rendered = _rendered_notes(result)
    assert rendered.startswith("Standard error of the kernel's launcher:\n  checked out\n")
    assert "SN=" not in rendered and "license.dat" not in rendered


@pytest.mark.asyncio
async def test_a_licence_identifier_on_a_clean_exit_without_a_payload_is_taken_out(
    project_paths, monkeypatch
) -> None:
    process = _recorded("lc2_throw_script")
    process.stderr = _Stream(
        [b"SN=1234-5678\nLicense path:  /opt/x/license.dat\nThrow::nocatch: Uncaught Throw[2] returned to top level.\n"]
    )
    backend, _, _ = _call_backend(project_paths, monkeypatch, process)

    result = await backend.evaluate('Print["a"]; Throw[2]; Print["b"]')

    assert result.success is True
    assert result.warnings == ["Throw::nocatch: Uncaught Throw[2] returned to top level."]


_EARLY_EXIT_NOTE = "The Wolfram run ended before it returned a value."


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "binary", "script"])
@pytest.mark.parametrize("name", ["15_exit", "lc2_throw_inline_code", "lc2_throw_script"])
async def test_a_clean_exit_without_an_end_payload_reports_no_value(
    project_paths, monkeypatch, mode, name
) -> None:
    if name == "15_exit" and mode == "script":
        name = "15_exit_code"
    meta = _meta(name)
    backend, _, _ = _call_backend(
        project_paths, monkeypatch, _recorded(name),
        operating_mode=mode,
        wolframscript_path="/usr/bin/wolframscript",
        wolframscript_command=["/usr/bin/wolframscript", "--route"],
    )

    source = meta["program"]["source"]
    if meta["program"]["kind"] == "script":
        script = project_paths.root / "code" / "throw.wl"
        script.parent.mkdir(exist_ok=True)
        script.write_text(source, encoding="utf-8")
        result = await backend.run_script(script)
        formatter = format_run_wolfram_script
        flag = "-file"
    else:
        result = await backend.evaluate(source)
        formatter = format_evaluate_wolfram
        flag = "-code" if mode == "script" else "-file"

    assert result.success is True
    assert result.error is None
    assert result.command[-2] == flag
    assert result.output == _EXPECTED[name][0]
    assert result.warnings == meta["stderr"].splitlines()
    rendered = formatter(result.to_dict())
    assert f"Output (plain):\n{result.output}\n" in rendered
    for warning in result.warnings:
        assert f"  - {warning}\n" in rendered
    assert _EARLY_EXIT_NOTE in rendered, rendered
    assert result.notes == [_EARLY_EXIT_NOTE]
    assert result.to_agent_dict()["notes"] == [_EARLY_EXIT_NOTE]


@pytest.mark.asyncio
async def test_a_program_the_launcher_could_not_open_reports_no_value(project_paths, monkeypatch) -> None:
    warning = "Failed to open file at path: /path/to/inline-program.wl"
    process = _CallProcess(_Stream([]), _Stream([f"{warning}\n".encode()]))
    backend, _, _ = _call_backend(project_paths, monkeypatch, process)

    result = await backend.evaluate("1 + 1")

    assert result.command[-2] == "-file"
    assert result.success is True
    assert result.error is None
    assert result.output == ""
    assert result.warnings == [warning]
    rendered = format_evaluate_wolfram(result.to_dict())
    assert f"  - {warning}\n" in rendered
    assert _EARLY_EXIT_NOTE in rendered, rendered
    assert result.notes == [_EARLY_EXIT_NOTE]


@pytest.mark.asyncio
async def test_a_script_that_returns_null_has_no_early_exit_note(project_paths, monkeypatch) -> None:
    script = project_paths.root / "code" / "null.wl"
    script.parent.mkdir(exist_ok=True)
    script.write_text("Null\n", encoding="utf-8")
    process = _CallProcess(_Stream([_payload(result="").encode()]), _Stream([]))
    backend, _, _ = _call_backend(project_paths, monkeypatch, process)

    result = await backend.run_script(script)

    assert result.success is True
    assert result.output == ""
    assert result.notes == []


_OUTPUT_LIMIT_ERROR = (
    "Output limit exceeded: the call wrote more than the 16 MiB that are transferred, "
    "and was stopped. Write large data to a file under the working directory and "
    "print a summary."
)


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
@pytest.mark.asyncio
async def test_a_child_that_writes_past_the_limit_is_stopped_and_keeps_its_prints(
    project_paths, monkeypatch, stream: str
) -> None:
    from openphysics.capabilities import mathematica

    monkeypatch.setattr(mathematica, "_OUTPUT_LIMIT_BYTES", 4096)
    printed = _stream_bytes("10_timeout")
    flood = [b"y" * 1024] * 8
    if stream == "stdout":
        process = _CallProcess(_Stream([printed, *flood], hang=True), _Stream([], hang=True), returncode=None)
    else:
        process = _CallProcess(_Stream([printed], hang=True), _Stream(flood, hang=True), returncode=None)
    backend, controller, store = _call_backend(project_paths, monkeypatch, process)

    result = await _within(
        backend.evaluate('Do[Print[StringRepeat["y", 1000]], {10^6}]'), _CALL_BOUND_S
    )

    assert result.success is False
    assert result.error == _OUTPUT_LIMIT_ERROR
    assert result.output.startswith("step 1\nstep 2")
    assert result.warnings == [_INFY]
    assert controller.terminated
    assert process.stdout.cancelled or process.stderr.cancelled
    assert store.timeouts == []
    rows = [row for row in read_log_records(project_paths) if row["event"] == "capability_execution_failed"]
    assert rows and rows[-1]["message"] == "wolframscript wrote more than the output limit."
    assert rows[-1]["context"]["failure_kind"] == "output_limit"
    assert rows[-1]["context"]["output_limit_mib"] == 16
    assert rows[-1]["context"]["stream"] == stream


def _delivered_before_the_limit(chunks: list[bytes], limit: int) -> bytes:
    """What the collector holds when it stops: every chunk up to and including
    the one that took the stream past ``limit``."""
    delivered: list[bytes] = []
    for chunk in chunks:
        delivered.append(chunk)
        if sum(map(len, delivered)) > limit:
            break
    return b"".join(delivered)


@pytest.mark.parametrize("flood", ["prints", "raw"])
@pytest.mark.asyncio
async def test_an_output_limit_failure_returns_the_beginning_and_the_end_of_its_output(
    project_paths, monkeypatch, flood: str
) -> None:
    from openphysics.capabilities import mathematica

    limit = 64 * 1024
    monkeypatch.setattr(mathematica, "_OUTPUT_LIMIT_BYTES", limit)
    if flood == "prints":
        text = "".join(f"{_event('p', f'print {i:06d}')}\n" for i in range(20_000))
    else:
        text = "".join(f"raw line {i:06d}\n" for i in range(20_000))
    data = text.encode("utf-8")
    chunks = [data[i : i + 4096] for i in range(0, len(data), 4096)]
    process = _CallProcess(_Stream(chunks, hang=True), _Stream([], hang=True), returncode=None)
    backend, _, _ = _call_backend(project_paths, monkeypatch, process)

    result = await _within(
        backend.evaluate("Do[Print[i], {i, 10^6}]", timeout=300), _CALL_BOUND_S
    )

    whole = _read_capture_stream(
        _delivered_before_the_limit(chunks, limit).decode("utf-8"), stopped=True
    ).output
    assert len(whole) > 10_000
    assert result.output == (
        f"{whole[:2000]}\n[\u2026 {len(whole) - 4000} characters not shown \u2026]\n{whole[-2000:]}"
    )
    assert result.error == _OUTPUT_LIMIT_ERROR
    # The call's own note (the clamp) is on the failure.
    assert len(result.notes) == 1 and "system ceiling" in result.notes[0]
    rendered = compute_text(compact_compute_result(result))
    assert len(rendered) < 5000
    assert f"Error: {_OUTPUT_LIMIT_ERROR}" in rendered
    assert result.notes[0] in rendered


@pytest.mark.asyncio
async def test_an_output_limit_failure_with_a_short_output_returns_it_whole(project_paths, monkeypatch) -> None:
    from openphysics.capabilities import mathematica

    monkeypatch.setattr(mathematica, "_OUTPUT_LIMIT_BYTES", 8192)
    printed = f"{_event('p', 'x' * 4000)}\n".encode("utf-8")
    process = _CallProcess(_Stream([printed], hang=True), _Stream([b"e" * 8192] * 2, hang=True), returncode=None)
    backend, _, _ = _call_backend(project_paths, monkeypatch, process)

    result = await _within(backend.evaluate("x"), _CALL_BOUND_S)

    assert result.error == _OUTPUT_LIMIT_ERROR
    assert result.output == "x" * 4000


def _record_threads(monkeypatch, *names: str) -> dict[str, list[int]]:
    """Wrap each named function of the module so that it records the thread it
    ran on."""
    from openphysics.capabilities import mathematica

    threads: dict[str, list[int]] = {}
    for name in names:
        function = getattr(mathematica, name)

        def recording(*args, _name=name, _function=function, **kwargs):
            threads.setdefault(_name, []).append(threading.get_ident())
            return _function(*args, **kwargs)

        monkeypatch.setattr(mathematica, name, recording)
    return threads


@pytest.mark.asyncio
async def test_a_completed_calls_streams_are_read_and_its_notes_built_off_the_event_loop(
    project_paths, monkeypatch
) -> None:
    threads = _record_threads(
        monkeypatch, "_read_capture_stream", "_normalize_wolfram_output", "_launcher_stderr_notes"
    )
    process = _recorded("r01_repeat")
    process.stderr = _Stream([b"a launcher line\n"])
    backend, _, _ = _call_backend(project_paths, monkeypatch, process)

    result = await backend.evaluate('"done"')

    assert result.notes == [
        "Standard error of the kernel's launcher:\n  a launcher line",
        "Further kernel messages, not listed: 22.",
    ]
    assert sorted(threads) == ["_launcher_stderr_notes", "_normalize_wolfram_output", "_read_capture_stream"]
    assert threading.get_ident() not in {ident for idents in threads.values() for ident in idents}


@pytest.mark.asyncio
async def test_a_stopped_calls_stream_is_read_off_the_event_loop(project_paths, monkeypatch) -> None:
    from openphysics.capabilities import mathematica

    monkeypatch.setattr(mathematica, "_OUTPUT_LIMIT_BYTES", 4096)
    threads = _record_threads(monkeypatch, "_read_capture_stream")
    process = _CallProcess(
        _Stream([_stream_bytes("10_timeout"), *[b"y" * 1024] * 8], hang=True),
        _Stream([], hang=True),
        returncode=None,
    )
    backend, _, _ = _call_backend(project_paths, monkeypatch, process)

    result = await _within(backend.evaluate("x"), _CALL_BOUND_S)

    assert result.error == _OUTPUT_LIMIT_ERROR
    assert len(threads["_read_capture_stream"]) == 1
    assert threads["_read_capture_stream"][0] != threading.get_ident()


def test_the_output_limit_is_16_mib() -> None:
    from openphysics.capabilities import mathematica

    assert mathematica._OUTPUT_LIMIT_MIB == 16
    assert mathematica._OUTPUT_LIMIT_BYTES == 16 * 1024 * 1024


@pytest.mark.asyncio
async def test_the_call_bounds_both_streams_at_the_output_limit(project_paths, monkeypatch) -> None:
    from openphysics.capabilities import mathematica

    limits: list[int | None] = []

    class _RecordingCollector(StreamCollector):
        def __init__(self, process, *, limit_bytes=None) -> None:
            limits.append(limit_bytes)
            super().__init__(process, limit_bytes=limit_bytes)

    monkeypatch.setattr(mathematica, "StreamCollector", _RecordingCollector)
    backend, _, _ = _call_backend(project_paths, monkeypatch, _recorded("02_inline_tex"))

    result = await backend.evaluate("1")

    assert result.success is True
    assert limits == [16 * 1024 * 1024]


@pytest.mark.asyncio
async def test_a_stopped_call_whose_stream_holds_its_end_payload_counts_the_unlisted_messages_in_a_note(
    project_paths, monkeypatch
) -> None:
    """The output limit stops this call on its standard error, after the
    kernel had written its whole standard output."""
    from openphysics.capabilities import mathematica

    monkeypatch.setattr(mathematica, "_OUTPUT_LIMIT_BYTES", 4096)
    process = _CallProcess(
        _Stream([_stream_bytes("r01_repeat")], hang=True),
        _Stream([b"e" * 1024] * 8, hang=True),
        returncode=None,
    )
    backend, _, _ = _call_backend(project_paths, monkeypatch, process)

    result = await _within(backend.evaluate('"done"'), _CALL_BOUND_S)

    assert result.success is False
    assert result.error == _OUTPUT_LIMIT_ERROR
    assert result.output == '"done"'
    assert result.warnings == ["f::t: value 1", "f::o: other"]
    assert result.notes == ["Further kernel messages, not listed: 22."]


@pytest.mark.asyncio
async def test_a_stopped_call_whose_stream_holds_its_end_payload_returns_the_prints_and_the_result(
    project_paths, monkeypatch
) -> None:
    from openphysics.capabilities import mathematica

    monkeypatch.setattr(mathematica, "_OUTPUT_LIMIT_BYTES", 4096)
    process = _CallProcess(
        _Stream([_stream_bytes("01_inline_plain")], hang=True),
        _Stream([b"e" * 1024] * 8, hang=True),
        returncode=None,
    )
    backend, _, _ = _call_backend(project_paths, monkeypatch, process)

    result = await _within(backend.evaluate("2 + 2"), _CALL_BOUND_S)

    assert result.success is False
    assert result.output == (
        "a = x^2/(1 + y) 2.01456*^-23\nNumberForm[1.5, 3]TableForm[{{1, 2}}]\n4"
    )
    assert result.warnings == [_INFY, _ARGX]


@pytest.mark.parametrize(
    ("output_form", "rendered"),
    [
        ("plain", "ToString[OpenPhysicsCapture`codexArgument, InputForm]"),
        ("tex", "OpenPhysicsCapture`codexTeX[OpenPhysicsCapture`codexArgument]"),
    ],
)
def test_an_inline_calls_prints_follow_its_output_form(project_paths, output_form: str, rendered: str) -> None:
    code, error = _text_backend(project_paths)._build_inline_capture_code(
        expression="Print[x^2]", output_form=output_form, sandboxed=False, libraries=[]
    )

    assert error is None
    assert f"OpenPhysicsCapture`codexArgument, {rendered}]]" in code


#: What the call makes of each refusal a kernel wrote: the error, the symbol
#: and the paths in the log row, and the output. ``lc7_old_sandbox`` was
#: written under guards that threw the symbol alone for a call that named a
#: path: its line reads as a refusal with no path, and its row holds no error.
_RECORDED_REFUSALS = {
    "08a_block_one": (
        'Blocked by OpenPhysics sandbox ("DeleteFile" on "/tmp/zz_openphysics_missing_file")',
        ["DeleteFile", ["/tmp/zz_openphysics_missing_file"]],
        "before",
    ),
    "08b_block_two": (
        'Blocked by OpenPhysics sandbox ("CopyFile" from "/etc/hostname" to '
        '"/openphysics-probe/project/code/t/copied.txt")',
        ["CopyFile", ["/etc/hostname", "/openphysics-probe/project/code/t/copied.txt"]],
        "",
    ),
    "08c_block_zero": (
        'Blocked by OpenPhysics sandbox ("OpenWrite" called with no argument)',
        ["OpenWrite", []],
        "",
    ),
    "08d_block_uncond": ('Blocked by OpenPhysics sandbox ("Run")', ["Run", []], ""),
    "08e_block_file_head": (
        'Blocked by OpenPhysics sandbox ("Import" on "/etc/hostname")',
        ["Import", ["/etc/hostname"]],
        "",
    ),
    "08f_block_list": (
        'Blocked by OpenPhysics sandbox ("DeleteFile" on "{"/tmp/zz_a", "/tmp/zz_b"}")',
        ["DeleteFile", ['{"/tmp/zz_a", "/tmp/zz_b"}']],
        "",
    ),
    "r14_newline_path": (
        'Blocked by OpenPhysics sandbox ("CopyFile" from "/tmp/a\nb" to "/tmp/c")',
        ["CopyFile", ["/tmp/a\nb", "/tmp/c"]],
        "",
    ),
    "r19_path2000": (
        f'Blocked by OpenPhysics sandbox ("DeleteFile" on "/tmp/{"x" * 495}…")',
        ["DeleteFile", [f"/tmp/{'x' * 495}…"]],
        "",
    ),
    "lc7_old_sandbox": (None, ["DeleteFile", []], "before"),
    "i04_refusal": (
        'Blocked by OpenPhysics sandbox ("DeleteFile" on "/tmp/zz_identity")',
        ["DeleteFile", ["/tmp/zz_identity"]],
        "a",
    ),
}


def test_every_recorded_refusal_is_fed_to_the_call() -> None:
    refusals = {
        name
        for name, (_, _, payload) in _EXPECTED.items()
        if payload is not None and _SANDBOX_BLOCK_MARKER in repr(payload.get("result"))
    }
    assert refusals == set(_RECORDED_REFUSALS)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(_RECORDED_REFUSALS))
async def test_a_recorded_refusal_names_what_it_refused(project_paths, monkeypatch, name: str) -> None:
    error, (symbol, paths), output = _RECORDED_REFUSALS[name]
    backend, _, _ = _call_backend(project_paths, monkeypatch, _recorded(name))

    result = await _within(backend.evaluate(_meta(name)["program"]["source"]), _CALL_BOUND_S)

    assert result.success is False
    if error is not None:
        assert result.error == error
    assert result.output == output
    assert _SANDBOX_BLOCK_MARKER not in compute_text(compact_compute_result(result))
    rows = [row for row in read_log_records(project_paths) if row["event"] == "capability_sandbox_blocked"]
    assert [(row["context"]["restricted_symbol"], row["context"]["paths"]) for row in rows] == [
        (symbol, paths)
    ]


def test_scientific_form_is_applied_only_to_individual_numeric_boxes():
    from openphysics.capabilities.mathematica import _CAPTURE_TEX_FORMATTER
    assert "ScientificForm[OpenPhysicsCapture`codexValue," not in _CAPTURE_TEX_FORMATTER
    assert "ToBoxes[" in _CAPTURE_TEX_FORMATTER
