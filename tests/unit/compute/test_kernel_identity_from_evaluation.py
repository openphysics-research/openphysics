"""The kernel's identity from an evaluation.

The capture wrapper writes the kernel's five identity values into the end
payload. They are read under the keys of the identity the probe reads, each
cut at 512 characters, and are an identity where a version of at most 32
characters is read from them.

A call that read an end payload, and was not stopped by its timeout or by the
output limit, gives the store's entry for its route's signature the identity
the payload carries, where the entry's command is the route's and the entry
holds no readable version or another one. The entry then holds the time and
``evaluation`` as how it was identified, and the call's result names the
kernel.

The calls here run on stand-in processes that write what a Wolfram 13.2.1
kernel wrote; no Wolfram launcher runs, and the affected host's tests run a
shell script in its place.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import threading
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from openphysics.capabilities import _compute_children, mathematica as mathematica_module
from openphysics.capabilities.mathematica import (
    KernelPoolConfig,
    MathematicaConfig,
    WolframScriptBackend,
    _CAPTURE_END_MARKER,
    _kernel_identity_from_payload,
    _read_capture_stream,
    _ResolvedWolframRoute,
    _shaped_kernel_identity,
)
from openphysics.common import utc_now
from openphysics.oscompat import MemoryWatchResult, MemoryWatchState
from openphysics.project import ProjectPaths

#: What a Wolfram 13.2.1 kernel wrote for the wrapper's programs.
_STREAMS = Path(__file__).resolve().parent / "capture_streams"

_VERSION_TEXT = "13.2.1 for Linux x86 (64-bit) (January 28, 2023)"
_KERNEL_COMMAND = (
    "/usr/local/Wolfram/Mathematica/13.2/SystemFiles/Kernel/Binaries/Linux-x86-64/WolframKernel"
)
#: The identity the recorded streams carry, as it is read.
_IDENTITY = {
    "raw": _VERSION_TEXT,
    "version_number": "13.2",
    "release_number": "1",
    "system_id": "Linux-x86-64",
    "kernel_command_path": _KERNEL_COMMAND,
}


def _stream(name: str) -> str:
    return (_STREAMS / f"{name}.stdout").read_bytes().decode("utf-8", errors="replace")


def _payload(name: str) -> dict[str, str]:
    payload = _read_capture_stream(_stream(name), stopped=False).payload
    assert payload is not None
    return payload


# --------------------------------------------------------------------------- #
# The reading                                                                 #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "name",
    ["i01_inline", "i02_script", "i03_pooled", "i04_refusal", "i06_abort", "i07_syntax"],
)
def test_a_payload_s_five_values_are_read_under_the_identity_s_keys(name: str) -> None:
    assert _kernel_identity_from_payload(_payload(name)) == (_IDENTITY, "13.2.1")


def test_the_forged_block_reads_as_the_version_it_names() -> None:
    identity, version = _kernel_identity_from_payload(_payload("i05_forged"))

    assert version == "99.9.9"
    assert identity == {
        "raw": "99.9.9",
        "version_number": "",
        "release_number": "",
        "system_id": "X",
        "kernel_command_path": "",
    }


@pytest.mark.parametrize(
    ("number", "release", "version"),
    [("14.", "1", "14.0.1"), ("15.", "1", "15.0.1"), ("13.2", "1", "13.2.1")],
)
@pytest.mark.parametrize("raw", ["", "Wolfram Language"], ids=["empty", "no-version"])
def test_the_version_is_read_from_the_numbers_alone(
    raw: str, number: str, release: str, version: str
) -> None:
    """``ToString[14., InputForm]`` is ``14.``: the number's text is completed
    with ``0``, as the probe's own number reads."""
    shaped = _kernel_identity_from_payload(
        {"kernelVersion": raw, "kernelVersionNumber": number, "kernelReleaseNumber": release}
    )

    assert shaped is not None
    identity, read = shaped
    assert read == version
    assert identity["version_number"] == (number + "0" if number.endswith(".") else number)
    assert identity["system_id"] == identity["kernel_command_path"] == ""


def test_a_missing_value_reads_as_empty() -> None:
    payload = dict(_payload("i01_inline"))
    del payload["kernelCommand"]
    del payload["kernelSystemId"]

    identity, version = _kernel_identity_from_payload(payload)

    assert version == "13.2.1"
    assert identity["kernel_command_path"] == identity["system_id"] == ""


def test_a_payload_without_the_five_keys_is_no_identity() -> None:
    assert _kernel_identity_from_payload({"result": "2", "version": _VERSION_TEXT}) is None


@pytest.mark.parametrize(
    "values",
    [
        {"kernelVersion": "Wolfram", "kernelVersionNumber": "fourteen", "kernelReleaseNumber": "x"},
        {key: "\x00\x00\x00" for key, _ in mathematica_module._PAYLOAD_IDENTITY_KEYS},
        {"kernelVersion": "1." * 255, "kernelSystemId": "Linux-x86-64"},
        {"kernelVersion": "", "kernelVersionNumber": "1." * 255, "kernelReleaseNumber": "1"},
    ],
    ids=["junk-numbers", "three-null-characters", "510-characters", "510-characters-of-number"],
)
def test_a_version_that_cannot_be_read_is_no_identity(values: dict) -> None:
    assert _kernel_identity_from_payload(values) is None


#: ``13.2.1``, ``13.2`` and ``1`` in decimal digits other than ``0`` to ``9``.
_OTHER_DIGITS = {
    "arabic-indic": ("١٣.٢.١", "١٣.٢", "١"),
    "fullwidth": ("１３.２.１", "１３.２", "１"),
    "mathematical-bold": ("𝟏𝟑.𝟐.𝟏", "𝟏𝟑.𝟐", "𝟏"),
}


@pytest.mark.parametrize("digits", list(_OTHER_DIGITS.values()), ids=list(_OTHER_DIGITS))
def test_a_version_of_other_digits_is_no_identity(digits: tuple[str, str, str]) -> None:
    version, number, release = digits

    assert _kernel_identity_from_payload({"kernelVersion": version}) is None
    assert _kernel_identity_from_payload({"kernelVersion": f"{version} for Linux"}) is None
    assert (
        _kernel_identity_from_payload(
            {"kernelVersion": "", "kernelVersionNumber": number, "kernelReleaseNumber": release}
        )
        is None
    )


@pytest.mark.parametrize("digits", list(_OTHER_DIGITS.values()), ids=list(_OTHER_DIGITS))
def test_a_release_number_of_other_digits_is_not_read(digits: tuple[str, str, str]) -> None:
    _, _, release = digits

    _, version = _kernel_identity_from_payload(
        {"kernelVersion": "", "kernelVersionNumber": "13.2", "kernelReleaseNumber": release}
    )

    assert version == "13.2"


def test_a_version_of_32_characters_is_read_and_one_of_33_is_not() -> None:
    version_32 = "1." * 15 + "12"
    version_33 = "1." * 15 + "123"
    assert len(version_32) == 32 and len(version_33) == 33

    assert _kernel_identity_from_payload({"kernelVersion": version_32})[1] == version_32
    assert _kernel_identity_from_payload({"kernelVersion": version_33}) is None


@pytest.mark.parametrize(
    "key", [payload_key for payload_key, _ in mathematica_module._PAYLOAD_IDENTITY_KEYS]
)
def test_every_value_is_cut_at_512_characters(key: str) -> None:
    payload = dict(_payload("i01_inline"))
    long_value = payload[key] + "x" * 600
    payload[key] = long_value

    identity, version = _kernel_identity_from_payload(payload)

    identity_key = dict(mathematica_module._PAYLOAD_IDENTITY_KEYS)[key]
    assert identity[identity_key] == long_value[:512]
    assert all(len(value) <= 512 for value in identity.values())


def test_a_version_text_of_600_characters_that_begins_with_a_version_is_an_identity() -> None:
    raw = "13.2.1 for Linux " + "y" * 583
    assert len(raw) == 600

    identity, version = _kernel_identity_from_payload({"kernelVersion": raw})

    assert version == "13.2.1"
    assert len(identity["raw"]) == 512
    assert identity["raw"] == raw[:512]


def test_a_payload_value_of_megabytes_reaches_the_identity_cut() -> None:
    raw = "13.2.1 " + "z" * (4 * 1024 * 1024)

    identity, _ = _kernel_identity_from_payload({"kernelVersion": raw})

    assert len(identity["raw"]) == 512


def test_values_that_are_numbers_read_as_their_text() -> None:
    """The identity a probe read holds its two numbers as numbers; shaped, it
    reads as a payload's text does."""
    shaped = _shaped_kernel_identity(
        {
            "raw": "14.0.0 for Linux x86 (64-bit)",
            "version_number": 14.0,
            "release_number": 0,
            "system_id": "Linux-x86-64",
            "kernel_command_path": "/stand-in/WolframKernel",
        }
    )

    assert shaped == (
        {
            "raw": "14.0.0 for Linux x86 (64-bit)",
            "version_number": "14.0",
            "release_number": "0",
            "system_id": "Linux-x86-64",
            "kernel_command_path": "/stand-in/WolframKernel",
        },
        "14.0.0",
    )


@pytest.mark.parametrize(
    "values",
    [None, "13.2.1", ["13.2.1"], {"raw": True, "version_number": None, "release_number": [1]}],
    ids=["none", "text", "list", "values-of-other-kinds"],
)
def test_values_of_other_shapes_are_no_identity(values) -> None:
    assert _shaped_kernel_identity(values) is None


def test_an_integer_too_long_to_write_reads_as_empty() -> None:
    shaped = _shaped_kernel_identity(
        {"raw": "13.2.1 for Linux", "version_number": 10**5000, "release_number": 1}
    )

    assert shaped is not None
    identity, version = shaped
    assert identity["version_number"] == ""
    assert version == "13.2.1"


def test_a_number_s_text_of_512_characters_that_ends_in_a_dot_stays_512_characters_long() -> None:
    number = "1." * 256
    assert len(number) == 512

    identity, version = _shaped_kernel_identity(
        {"raw": _VERSION_TEXT, "version_number": number, "release_number": "1"}
    )

    assert version == "13.2.1"
    assert len(identity["version_number"]) == 512


def test_a_boolean_reads_as_empty() -> None:
    shaped = _shaped_kernel_identity(
        {
            "raw": _VERSION_TEXT,
            "version_number": True,
            "release_number": False,
            "system_id": True,
            "kernel_command_path": False,
        }
    )

    assert shaped is not None
    identity, version = shaped
    assert version == "13.2.1"
    assert [identity[key] for key in mathematica_module._KERNEL_IDENTITY_KEYS[1:]] == [""] * 4


class _UnreadableMapping(Mapping):
    """A mapping whose reads raise."""

    def __getitem__(self, key):
        raise RuntimeError("cannot be read")

    def __iter__(self):
        return iter(mathematica_module._KERNEL_IDENTITY_KEYS)

    def __len__(self) -> int:
        return len(mathematica_module._KERNEL_IDENTITY_KEYS)

    def get(self, key, default=None):
        raise RuntimeError("cannot be read")


def test_a_mapping_that_cannot_be_read_is_no_identity() -> None:
    assert _shaped_kernel_identity(_UnreadableMapping()) is None


# --------------------------------------------------------------------------- #
# Adoption                                                                    #
# --------------------------------------------------------------------------- #


_SIGNATURE = ("identity-from-an-evaluation",)
_LAUNCHER = ("/stand-in/wolframscript",)
_PROBE_FAILURE = mathematica_module._KernelProbeFailure(
    kind="timeout", command=_LAUNCHER, timeout_s=5.0
)
#: An identity a probe read, of another version than the streams'.
_PROBED_IDENTITY = {
    "raw": "14.0.0 for Linux x86 (64-bit)",
    "version_number": 14.0,
    "release_number": 0,
    "system_id": "Linux-x86-64",
    "kernel_command_path": "/stand-in/WolframKernel",
}


class _Stream:
    """Reader half of a stand-in pipe: its chunks, then the end, or, when
    ``hang``, a read that never returns."""

    def __init__(self, data: bytes, *, hang: bool = False, on_first_read=None) -> None:
        self._chunks = [data] if data else []
        self._hang = hang
        self._on_first_read = on_first_read

    async def read(self, _size: int = -1) -> bytes:
        await asyncio.sleep(0)
        if self._on_first_read is not None:
            hook, self._on_first_read = self._on_first_read, None
            hook()
        if self._chunks:
            return self._chunks.pop(0)
        if self._hang:
            await asyncio.sleep(3600)
        return b""


class _Process:
    """A stand-in child that writes ``stdout`` and exits with ``returncode``,
    or, when ``hang``, writes it and never ends."""

    def __init__(self, stdout: str, *, returncode: int | None = 0, hang: bool = False) -> None:
        self.stdout = _Stream(stdout.encode("utf-8"), hang=hang)
        self.stderr = _Stream(b"", hang=hang)
        self.stdin = None
        self.returncode = returncode
        self.pid = 1234

    async def wait(self) -> int | None:
        await asyncio.sleep(0)
        return self.returncode

    async def communicate(self) -> tuple[bytes, bytes]:
        await asyncio.sleep(0)
        return b"", b""

    def kill(self) -> None:
        self.returncode = -9


class _Controller:
    """A stand-in for the process-tree controller: the watch answers
    ``verdict`` and a tree stop is recorded, never sent."""

    def __init__(self, verdict: MemoryWatchResult | None = None) -> None:
        self.verdict = verdict
        self.stopped: list[int] = []

    async def watch_rss_limit(self, pid, limit_bytes, *, state: MemoryWatchState | None = None, **_):
        if state is not None and self.verdict is not None:
            state.verdict = self.verdict
        return self.verdict or MemoryWatchResult(
            exceeded=False, limit_bytes=limit_bytes, observed_bytes=0
        )

    def terminate_tree(self, pid: int, grace_seconds: float = 0.5) -> None:
        self.stopped.append(pid)


def _backend(
    project_paths: ProjectPaths,
    monkeypatch: pytest.MonkeyPatch,
    *,
    controller: _Controller | None = None,
    **config,
) -> WolframScriptBackend:
    """A backend whose route's signature is :data:`_SIGNATURE`, resolved by
    the backend's own resolver from the store."""
    inputs = mathematica_module._WolframRouteInputs(
        launcher_command=_LAUNCHER, signature=_SIGNATURE, explicit=True
    )
    monkeypatch.setattr(mathematica_module, "_route_inputs", lambda config: inputs)
    config.setdefault("ram_limit_mb", 0)
    return WolframScriptBackend(
        project_paths,
        MathematicaConfig(
            enabled=True,
            sandbox_enabled=False,
            restricted_symbols=[],
            trusted_library_dirs=[],
            **config,
        ),
        process_controller=controller or _Controller(),  # type: ignore[arg-type]
    )


def _install(
    backend: WolframScriptBackend,
    *,
    identity: dict | None = None,
    command: tuple[str, ...] = _LAUNCHER,
) -> _ResolvedWolframRoute:
    """The store's entry for :data:`_SIGNATURE`: a route whose probe failed,
    or one that reads ``identity``."""
    return mathematica_module._install_route_for_tests(
        backend,
        _ResolvedWolframRoute(
            command=command,
            identity=identity,
            fallback_used=False,
            explicit=True,
            probe_failure=None if identity is not None else _PROBE_FAILURE,
            probe_failures=() if identity is not None else (_PROBE_FAILURE,),
        ),
        signature=_SIGNATURE,
    )


def _entry():
    return mathematica_module._SUBSTITUTION_ROUTE_COMPLETED.get(_SIGNATURE)


def _serve(
    monkeypatch: pytest.MonkeyPatch,
    stdout: str,
    *,
    returncode: int | None = 0,
    hang: bool = False,
    during=None,
) -> list[tuple]:
    """Every spawn gets a stand-in that writes ``stdout``; ``during`` runs in
    the spawn, while the call is under way."""
    spawned: list[tuple] = []

    async def spawn(*command, **_kwargs):
        spawned.append(command)
        if during is not None:
            during()
        return _Process(stdout, returncode=returncode, hang=hang)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    return spawned


def _count_replacements(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The ``source`` of each replacement of an entry's identity."""
    sources: list[str] = []
    real = mathematica_module._replace_route_identity

    def counted(*args, **kwargs):
        sources.append(kwargs["source"])
        return real(*args, **kwargs)

    monkeypatch.setattr(mathematica_module, "_replace_route_identity", counted)
    return sources


def _assert_adopted(version: str = "13.2.1") -> None:
    entry = _entry()
    assert entry.source == "evaluation"
    assert entry.version == version
    assert entry.usable_version is True
    assert entry.identified_at.endswith("Z")
    route = entry.route
    assert route.command == _LAUNCHER and route.signature == _SIGNATURE
    assert route.probe_failure is None and route.probe_failures == ()


def _script(project_paths: ProjectPaths, text: str = 'Print["s"];\n3\n') -> str:
    path = project_paths.root / "code" / "identity.wl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return "code/identity.wl"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "kind", "returncode", "success"),
    [
        ("i01_inline", "expression", 0, True),
        ("i01_inline", "expression", 3, False),
        ("i02_script", "script", 0, True),
        ("i04_refusal", "expression", 0, False),
        ("i06_abort", "expression", 0, False),
        ("i07_syntax", "script", 0, False),
    ],
    ids=["result", "non-zero-exit", "script", "refusal", "abort", "syntax"],
)
async def test_each_exit_that_read_a_payload_adopts_once_and_names_the_kernel(
    project_paths, monkeypatch, name: str, kind: str, returncode: int, success: bool
) -> None:
    backend = _backend(project_paths, monkeypatch)
    _install(backend)
    sources = _count_replacements(monkeypatch)
    _serve(monkeypatch, _stream(name), returncode=returncode)

    if kind == "script":
        result = await backend.run_script(_script(project_paths))
    else:
        result = await backend.evaluate("1+1")

    assert result.success is success
    assert sources == ["evaluation"]
    _assert_adopted()
    assert _entry().route.identity == _IDENTITY
    # A script's result names the kernel by the ``$Version`` it ran under, as
    # before; an inline call's by the route, which now reads one.
    assert result.kernel == (
        f"Wolfram {_VERSION_TEXT}" if kind == "script" else "Wolfram 13.2.1"
    )
    assert result.kernel_route == "wolframscript, auto mode"


@pytest.mark.asyncio
async def test_a_run_the_ram_watch_claims_adopts_what_its_payload_carries(
    project_paths, monkeypatch
) -> None:
    verdict = MemoryWatchResult(
        exceeded=True, limit_bytes=1024 * 1024, observed_bytes=2 * 1024 * 1024
    )
    backend = _backend(project_paths, monkeypatch, controller=_Controller(verdict), ram_limit_mb=1)
    _install(backend)
    _serve(monkeypatch, _stream("i01_inline"), returncode=-15)

    result = await backend.evaluate("1+1")

    assert result.success is False
    assert result.error == backend._ram_limit_warning(verdict)
    _assert_adopted()
    assert result.kernel == "Wolfram 13.2.1"


@pytest.mark.asyncio
async def test_a_call_stopped_by_its_timeout_adopts_nothing(project_paths, monkeypatch) -> None:
    """The stream the call had read when it was stopped holds a whole payload."""
    backend = _backend(project_paths, monkeypatch)
    _install(backend)
    sources = _count_replacements(monkeypatch)
    stream = _stream("i01_inline")
    assert _CAPTURE_END_MARKER in stream
    _serve(monkeypatch, stream, returncode=None, hang=True)

    result = await backend.evaluate("1+1", timeout=0.2)

    assert result.error == "wolframscript timed out"
    assert sources == []
    assert _entry().source == "probe" and _entry().route.identity is None
    assert result.kernel == "Wolfram"


@pytest.mark.asyncio
async def test_a_call_stopped_by_the_output_limit_adopts_nothing(
    project_paths, monkeypatch
) -> None:
    backend = _backend(project_paths, monkeypatch)
    _install(backend)
    sources = _count_replacements(monkeypatch)
    stream = _stream("i01_inline")
    monkeypatch.setattr(mathematica_module, "_OUTPUT_LIMIT_BYTES", len(stream.encode()) + 10)
    _serve(monkeypatch, stream + "x" * 100, returncode=None, hang=True)

    result = await backend.evaluate("1+1")

    assert result.error == mathematica_module._OUTPUT_LIMIT_MESSAGE.format(
        limit=mathematica_module._OUTPUT_LIMIT_MIB
    )
    assert sources == []
    assert _entry().source == "probe" and _entry().route.identity is None


@pytest.mark.asyncio
async def test_a_run_that_ends_itself_writes_no_payload_and_adopts_nothing(
    project_paths, monkeypatch
) -> None:
    backend = _backend(project_paths, monkeypatch)
    _install(backend)
    sources = _count_replacements(monkeypatch)
    _serve(monkeypatch, _stream("i08_exit"))

    await backend.evaluate("1+1")

    assert sources == []
    assert _entry().route.identity is None


@pytest.mark.asyncio
async def test_a_payload_of_another_version_replaces_a_held_one(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths, monkeypatch)
    _install(backend, identity=dict(_PROBED_IDENTITY))
    assert _entry().version == "14.0.0"
    _serve(monkeypatch, _stream("i01_inline"))

    result = await backend.evaluate("1+1")

    _assert_adopted()
    assert result.kernel == "Wolfram 13.2.1"


@pytest.mark.asyncio
async def test_the_time_an_adoption_gives_the_entry_is_when_it_adopts(
    project_paths, monkeypatch
) -> None:
    backend = _backend(project_paths, monkeypatch)
    _install(backend)
    with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
        mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[_SIGNATURE] = dataclasses.replace(
            _entry(), identified_at="2000-01-01T00:00:00Z"
        )
    _serve(monkeypatch, _stream("i01_inline"))

    before = utc_now()
    await backend.evaluate("1+1")
    after = utc_now()

    _assert_adopted()
    assert before <= _entry().identified_at <= after


@pytest.mark.asyncio
async def test_two_first_evaluations_at_once_both_name_the_kernel(
    project_paths, monkeypatch
) -> None:
    """Both calls run through the route whose probe failed. The first to end
    gives the entry its identity; the second's payload names the version the
    entry then holds, and its result names the kernel by the entry's route."""
    backend = _backend(project_paths, monkeypatch)
    _install(backend)
    sources = _count_replacements(monkeypatch)
    spawned: list[tuple] = []
    both = asyncio.Event()

    async def spawn(*command, **_kwargs):
        spawned.append(command)
        if len(spawned) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), timeout=_WAIT_S)
        return _Process(_stream("i01_inline"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    results = await asyncio.gather(backend.evaluate("1+1"), backend.evaluate("2+2"))

    assert len(spawned) == 2
    assert sources == ["evaluation", "evaluation"]
    _assert_adopted()
    assert [result.kernel for result in results] == ["Wolfram 13.2.1"] * 2


@pytest.mark.asyncio
async def test_a_payload_of_the_held_version_changes_nothing(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths, monkeypatch)
    held = _install(backend, identity=dict(_IDENTITY))
    before = _entry()
    _serve(monkeypatch, _stream("i01_inline"))

    result = await backend.evaluate("1+1")

    assert _entry() is before
    assert _entry().route is held and _entry().source == "probe"
    assert result.kernel == "Wolfram 13.2.1"


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["a version", "none"])
async def test_a_payload_with_no_readable_version_changes_nothing(
    project_paths, monkeypatch, held: str
) -> None:
    backend = _backend(project_paths, monkeypatch)
    _install(backend, identity=dict(_PROBED_IDENTITY) if held == "a version" else None)
    before = _entry()
    unreadable = _stream("i01_inline").replace(
        "kernelVersion:" + _encoded(_VERSION_TEXT), "kernelVersion:" + _encoded("Wolfram")
    ).replace("kernelVersionNumber:" + _encoded("13.2"), "kernelVersionNumber:" + _encoded("x"))
    assert unreadable != _stream("i01_inline")
    _serve(monkeypatch, unreadable)

    await backend.evaluate("1+1")

    assert _entry() is before


@pytest.mark.asyncio
@pytest.mark.parametrize("meanwhile", ["dropped", "replaced"])
async def test_an_adoption_after_the_entry_was_dropped_or_replaced_changes_nothing(
    project_paths, monkeypatch, meanwhile: str
) -> None:
    backend = _backend(project_paths, monkeypatch)
    _install(backend)
    other = ("/stand-in/other/wolframscript",)

    def during() -> None:
        if meanwhile == "dropped":
            mathematica_module.forget_unidentified_kernel_routes()
        else:
            _install(WolframScriptBackend(project_paths), command=other)

    _serve(monkeypatch, _stream("i01_inline"), during=during)

    result = await backend.evaluate("1+1")

    assert result.success is True
    if meanwhile == "dropped":
        assert _entry() is None
    else:
        assert _entry().route.command == other
        assert _entry().route.identity is None and _entry().source == "probe"
    assert result.kernel == "Wolfram"


@pytest.mark.asyncio
async def test_the_forged_block_is_adopted_and_the_next_call_puts_it_right(
    project_paths, monkeypatch
) -> None:
    backend = _backend(project_paths, monkeypatch)
    _install(backend)
    streams = iter([_stream("i05_forged"), _stream("i01_inline")])

    async def spawn(*command, **_kwargs):
        return _Process(next(streams))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    forged = await backend.evaluate("1+1")
    assert forged.kernel == "Wolfram 99.9.9"
    _assert_adopted("99.9.9")

    honest = await backend.evaluate("1+1")
    assert honest.kernel == "Wolfram 13.2.1"
    _assert_adopted("13.2.1")


@pytest.mark.asyncio
async def test_a_call_through_a_replaced_resolver_adopts_nothing(project_paths, monkeypatch) -> None:
    backend = _backend(project_paths, monkeypatch)
    _install(backend)
    monkeypatch.setattr(backend, "resolve_executable", lambda: _LAUNCHER[0])
    _serve(monkeypatch, _stream("i01_inline"))

    await backend.evaluate("1+1")

    assert _entry().route.identity is None


@pytest.mark.asyncio
async def test_a_call_through_a_route_with_no_signature_adopts_nothing(
    project_paths, monkeypatch
) -> None:
    backend = _backend(project_paths, monkeypatch)
    _install(backend)
    route = SimpleNamespace(
        command=_LAUNCHER, identity=None, fallback_used=False, probe_failure=None
    )
    monkeypatch.setattr(backend, "_selected_route", lambda: route)
    _serve(monkeypatch, _stream("i01_inline"))

    result = await backend.evaluate("1+1")

    assert result.success is True
    assert _entry().route.identity is None


class _WarmProcess(_Process):
    """A pooled kernel: running until the call reads it, and then the
    process that ran the payload delivered to it."""

    def __init__(self, stdout: str) -> None:
        super().__init__(stdout, returncode=None)
        self.exited = asyncio.Event()
        self.stdout = _Stream(stdout.encode("utf-8"), on_first_read=self._ran)

    def _ran(self) -> None:
        self.returncode = 0
        self.exited.set()

    async def wait(self) -> int | None:
        await self.exited.wait()
        return self.returncode

    def kill(self) -> None:
        self._ran()


@pytest.mark.asyncio
async def test_a_call_a_pooled_kernel_serves_adopts(project_paths, monkeypatch) -> None:
    backend = _backend(
        project_paths,
        monkeypatch,
        kernel_pool=KernelPoolConfig(enabled=True, count=1, idle_timeout_seconds=60),
    )
    _install(backend)
    stream = _stream("i03_pooled")
    warm: list[_WarmProcess] = []

    async def spawn(*command, **_kwargs):
        if any("_pool_payload_" in str(part) for part in command):
            warm.append(_WarmProcess(stream))
            return warm[-1]
        return _Process(stream)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    try:
        await backend.evaluate("1+1")
        for _ in range(60):
            await asyncio.sleep(0)
        assert backend._kernel_pool.idle_count == 1
        # The entry is the failed probe's again, for the pooled call to give
        # it its identity.
        _install(backend)

        pooled = await backend.evaluate("1+1")
    finally:
        await backend.drain_kernel_pool()

    assert any("_pool_payload_" in part for part in pooled.command)
    _assert_adopted()
    assert pooled.kernel == "Wolfram 13.2.1"


def _encoded(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


# --------------------------------------------------------------------------- #
# Adoption and the resolutions of the store                                   #
# --------------------------------------------------------------------------- #


_WAIT_S = 10.0


class _ProbeByCommand:
    """A stand-in identity probe: it answers ``identity``
    (:data:`_PROBED_IDENTITY` unless a test sets another) for the commands in
    ``answering``, fails every other, and waits to be released on a command it
    holds."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.answering: set[tuple[str, ...]] = set()
        self.identity: dict = _PROBED_IDENTITY
        self.started: dict[tuple[str, ...], threading.Event] = {}
        self.released: dict[tuple[str, ...], threading.Event] = {}

    def hold(self, command: tuple[str, ...]) -> None:
        self.started[command] = threading.Event()
        self.released[command] = threading.Event()

    def __call__(self, command, **kwargs):
        command = tuple(command)
        self.calls.append(command)
        if command in self.started:
            self.started[command].set()
            assert self.released[command].wait(timeout=_WAIT_S)
        return dict(self.identity) if command in self.answering else None


def _in_thread(function, *args):
    outcome: dict = {}

    def run() -> None:
        try:
            outcome["value"] = function(*args)
        except BaseException as exc:  # noqa: BLE001 — handed to the test
            outcome["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, outcome


@pytest.fixture
def auto_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """An unpinned ``auto`` route: a stand-in launcher where the process looks
    for one, and two stand-in kernels, of which the machine shows the first
    until the test moves it to the second."""
    launcher = tmp_path / "auto-bin" / "wolframscript"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\nexit 97\n", encoding="utf-8")
    launcher.chmod(0o755)
    kernels = []
    for version in ("14.0", "13.2"):
        path = tmp_path / f"kernel-{version}" / "WolframKernel"
        path.parent.mkdir()
        path.write_text("#!/bin/sh\nexit 97\n", encoding="utf-8")
        kernels.append(
            SimpleNamespace(
                path=path,
                product="Mathematica",
                version_text=version,
                version=tuple(int(part) for part in version.split(".")),
            )
        )
    shown = [kernels[0]]
    monkeypatch.setattr(
        mathematica_module, "discover_wolfram_kernel_candidates", lambda **kwargs: list(shown)
    )
    monkeypatch.setattr(
        mathematica_module, "resolve_wolframscript_path", lambda override: str(launcher)
    )
    monkeypatch.setattr(
        mathematica_module,
        "_persistent_kernel_pin",
        lambda environment: (None, ("/no-config", None, None, False)),
    )
    monkeypatch.delenv("WOLFRAMSCRIPT_KERNELPATH", raising=False)
    config = MathematicaConfig(
        operating_mode="auto",
        sandbox_enabled=False,
        restricted_symbols=[],
        trusted_library_dirs=[],
        ram_limit_mb=0,
    )

    def move_the_kernels() -> None:
        shown[:] = [kernels[1]]

    return SimpleNamespace(
        config=config,
        signature=mathematica_module._route_inputs(config).signature,
        launcher=(str(launcher),),
        local=[(str(launcher), "-local", str(kernel.path)) for kernel in kernels],
        move_the_kernels=move_the_kernels,
    )


def _auto_entry(auto_host):
    return mathematica_module._SUBSTITUTION_ROUTE_COMPLETED.get(auto_host.signature)


@pytest.mark.asyncio
async def test_an_auto_route_no_probe_of_which_succeeded_keeps_its_identity_when_the_kernels_move(
    project_paths, auto_host, monkeypatch
) -> None:
    probe = _ProbeByCommand()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    backend = WolframScriptBackend(project_paths, auto_host.config)
    first = backend._selected_route()
    assert first.identity is None and first.candidate_topology is not None
    assert probe.calls == [auto_host.launcher, auto_host.local[0]]
    _serve(monkeypatch, _stream("i01_inline"))

    result = await backend.evaluate("1+1")

    assert result.kernel == "Wolfram 13.2.1"
    entry = _auto_entry(auto_host)
    assert entry.source == "evaluation"
    assert entry.route.command == auto_host.launcher
    assert entry.route.candidate_topology is None
    auto_host.move_the_kernels()
    assert mathematica_module._resolve_substitution_route(auto_host.config) is entry.route
    assert backend._selected_route() is entry.route
    # A rebuilt capability object keeps a route with a version.
    mathematica_module.forget_unidentified_kernel_routes()
    assert mathematica_module.get_version(config=auto_host.config)["version"] == "13.2.1"
    assert probe.calls == [auto_host.launcher, auto_host.local[0]]


@pytest.mark.asyncio
@pytest.mark.parametrize("finds", ["a failure", "a version"])
async def test_an_adoption_while_a_resolution_runs_is_kept_when_the_resolution_ends(
    project_paths, auto_host, monkeypatch, finds: str
) -> None:
    """The entry is a route no probe of which succeeded; the kernels move, and
    a read resolves the signature again. A call adopts while that resolution
    probes: the resolution is stale, answers its caller, and stores nothing."""
    probe = _ProbeByCommand()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    backend = WolframScriptBackend(project_paths, auto_host.config)
    backend._selected_route()
    resolving: dict = {}

    def during() -> None:
        auto_host.move_the_kernels()
        if finds == "a version":
            probe.answering = {auto_host.local[1]}
        probe.hold(auto_host.launcher)
        resolving["thread"], resolving["outcome"] = _in_thread(
            mathematica_module._resolve_substitution_route, auto_host.config
        )
        assert probe.started[auto_host.launcher].wait(timeout=_WAIT_S)

    _serve(monkeypatch, _stream("i01_inline"), during=during)
    try:
        result = await backend.evaluate("1+1")
        with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
            flight = mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT[auto_host.signature]
        assert flight.stale is True
        adopted = _auto_entry(auto_host).route
    finally:
        probe.released[auto_host.launcher].set()
        resolving["thread"].join(timeout=_WAIT_S)
    assert not resolving["thread"].is_alive()

    assert result.kernel == "Wolfram 13.2.1"
    answered = resolving["outcome"]["value"]
    assert (answered.identity is not None) is (finds == "a version")
    entry = _auto_entry(auto_host)
    assert entry.route is adopted and entry.source == "evaluation"
    calls = len(probe.calls)
    assert mathematica_module._resolve_substitution_route(auto_host.config) is adopted
    assert len(probe.calls) == calls


@pytest.mark.asyncio
async def test_a_resolution_begun_after_an_adoption_is_stored(
    project_paths, auto_host, monkeypatch
) -> None:
    """A route found among the machine's kernels takes the identity of
    another version from a call and keeps the kernels found: when they move,
    the resolution that follows replaces the entry."""
    probe = _ProbeByCommand()
    probe.answering = {auto_host.local[0]}
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    backend = WolframScriptBackend(project_paths, auto_host.config)
    assert backend._selected_route().command == auto_host.local[0]
    _serve(monkeypatch, _stream("i01_inline"))

    await backend.evaluate("1+1")

    entry = _auto_entry(auto_host)
    assert entry.source == "evaluation" and entry.version == "13.2.1"
    assert entry.route.command == auto_host.local[0]
    assert entry.route.candidate_topology is not None
    auto_host.move_the_kernels()
    probe.answering = {auto_host.local[1]}

    route = mathematica_module._resolve_substitution_route(auto_host.config)

    assert route.command == auto_host.local[1]
    entry = _auto_entry(auto_host)
    assert entry.route is route and entry.source == "probe" and entry.version == "14.0.0"


@pytest.mark.asyncio
async def test_an_entry_through_a_kernel_the_launcher_names_keeps_its_identity(
    project_paths, auto_host, monkeypatch
) -> None:
    """A call runs through the launcher's own route, no probe of which
    succeeded. While it runs, the kernels move and a resolution finds the
    route through the kernel the launcher names with ``-local``. Neither the
    call's adoption nor a replacement whose command is the launcher's gives
    that entry the call's identity."""
    probe = _ProbeByCommand()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    backend = WolframScriptBackend(project_paths, auto_host.config)
    first = backend._selected_route()
    assert first.command == auto_host.launcher and first.identity is None
    resolving: dict = {}

    def during() -> None:
        auto_host.move_the_kernels()
        probe.answering = {auto_host.local[1]}
        probe.hold(auto_host.launcher)
        resolving["thread"], resolving["outcome"] = _in_thread(
            mathematica_module._resolve_substitution_route, auto_host.config
        )
        try:
            assert probe.started[auto_host.launcher].wait(timeout=_WAIT_S)
        finally:
            probe.released[auto_host.launcher].set()
            resolving["thread"].join(timeout=_WAIT_S)
        assert not resolving["thread"].is_alive()

    _serve(monkeypatch, _stream("i01_inline"), during=during)

    result = await backend.evaluate("1+1")

    entry = _auto_entry(auto_host)
    assert entry.route is resolving["outcome"]["value"]
    assert entry.route.command == auto_host.local[1]
    assert (entry.source, entry.version) == ("probe", "14.0.0")
    assert result.kernel == "Wolfram"
    taken = mathematica_module._replace_route_identity(
        auto_host.signature,
        dict(_IDENTITY),
        "13.2.1",
        source="evaluation",
        identified_at=utc_now(),
        command=auto_host.launcher,
    )
    assert taken is None
    assert _auto_entry(auto_host) is entry


@pytest.mark.asyncio
async def test_an_adoption_of_the_held_version_leaves_a_refresh_as_it_was(
    project_paths, auto_host, monkeypatch
) -> None:
    """The entry is a kernel found among the machine's that reads the
    payload's version; the kernels move, and a read refreshes the entry. A
    call whose payload names the version the entry holds takes nothing, so
    the refresh is no stale one, and what it finds is the entry."""
    probe = _ProbeByCommand()
    probe.identity = _IDENTITY
    probe.answering = {auto_host.local[0]}
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    backend = WolframScriptBackend(project_paths, auto_host.config)
    held = backend._selected_route()
    assert held.command == auto_host.local[0] and held.candidate_topology is not None
    assert _auto_entry(auto_host).version == "13.2.1"
    resolving: dict = {}

    def during() -> None:
        auto_host.move_the_kernels()
        probe.answering = {auto_host.local[1]}
        probe.hold(auto_host.launcher)
        resolving["thread"], resolving["outcome"] = _in_thread(
            mathematica_module._resolve_substitution_route, auto_host.config
        )
        assert probe.started[auto_host.launcher].wait(timeout=_WAIT_S)

    _serve(monkeypatch, _stream("i01_inline"), during=during)
    try:
        result = await backend.evaluate("1+1")
        with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
            flight = mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT[auto_host.signature]
        assert flight.stale is False
        assert _auto_entry(auto_host).route is held
    finally:
        probe.released[auto_host.launcher].set()
        resolving["thread"].join(timeout=_WAIT_S)
    assert not resolving["thread"].is_alive()

    assert result.kernel == "Wolfram 13.2.1"
    entry = _auto_entry(auto_host)
    assert entry.route is resolving["outcome"]["value"]
    assert entry.route.command == auto_host.local[1] and entry.source == "probe"


@pytest.mark.asyncio
@pytest.mark.parametrize("finds", ["a version", "a failure"])
async def test_an_adoption_of_another_version_while_a_refresh_runs_stands_when_it_ends(
    project_paths, auto_host, monkeypatch, finds: str
) -> None:
    """The entry is a kernel found among the machine's that reads another
    version than the payload's; the kernels move, and a read refreshes the
    entry. A call adopts while the refresh probes: the refresh is stale,
    answers its caller, and what it finds is stored nowhere."""
    probe = _ProbeByCommand()
    probe.answering = {auto_host.local[0]}
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    backend = WolframScriptBackend(project_paths, auto_host.config)
    assert backend._selected_route().command == auto_host.local[0]
    assert _auto_entry(auto_host).version == "14.0.0"
    resolving: dict = {}

    def during() -> None:
        auto_host.move_the_kernels()
        probe.answering = {auto_host.local[1]} if finds == "a version" else set()
        probe.hold(auto_host.launcher)
        resolving["thread"], resolving["outcome"] = _in_thread(
            mathematica_module._resolve_substitution_route, auto_host.config
        )
        assert probe.started[auto_host.launcher].wait(timeout=_WAIT_S)

    _serve(monkeypatch, _stream("i01_inline"), during=during)
    try:
        result = await backend.evaluate("1+1")
        with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
            flight = mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT[auto_host.signature]
        assert flight.stale is True
        adopted = _auto_entry(auto_host).route
    finally:
        probe.released[auto_host.launcher].set()
        resolving["thread"].join(timeout=_WAIT_S)
    assert not resolving["thread"].is_alive()

    assert result.kernel == "Wolfram 13.2.1"
    answered = resolving["outcome"]["value"]
    assert (answered.identity is not None) is (finds == "a version")
    entry = _auto_entry(auto_host)
    assert entry.route is adopted
    assert (entry.source, entry.version) == ("evaluation", "13.2.1")
    assert entry.route.command == auto_host.local[0]


def test_the_replacement_needs_the_entry_and_its_command(project_paths) -> None:
    backend = WolframScriptBackend(project_paths)
    identity = dict(_IDENTITY)
    replace = mathematica_module._replace_route_identity

    assert replace(_SIGNATURE, identity, "13.2.1", source="evaluation", identified_at="x") is None
    held = _install(backend)
    assert (
        replace(
            _SIGNATURE,
            identity,
            "13.2.1",
            source="evaluation",
            identified_at="2026-11-16T12:00:00Z",
            command=("/stand-in/another",),
        )
        is None
    )
    assert _entry().route is held

    replaced = replace(
        _SIGNATURE, identity, "13.2.1", source="evaluation", identified_at="2026-11-16T12:00:00Z"
    )

    assert _entry().route is replaced and replaced.identity == identity
    assert (_entry().identified_at, _entry().source) == ("2026-11-16T12:00:00Z", "evaluation")


@pytest.mark.parametrize(
    ("held", "identified_at", "taken"),
    [
        ("none", "2026-11-16T11:00:00Z", True),
        ("a version", "2026-11-16T12:00:01Z", True),
        ("a version", "2026-11-16T12:00:00Z", False),
        ("a version", "2026-11-16T11:59:59Z", False),
    ],
    ids=["no-version", "later", "same-second", "earlier"],
)
def test_a_replacement_that_must_be_later_than_the_entry(
    project_paths, held: str, identified_at: str, taken: bool
) -> None:
    """The entry was identified at noon; a replacement that has to be later
    takes an entry with no readable version whenever it was identified."""
    backend = WolframScriptBackend(project_paths)
    _install(backend, identity=dict(_PROBED_IDENTITY) if held == "a version" else None)
    with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
        mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[_SIGNATURE] = (
            mathematica_module._SubstitutionRouteCacheEntry(
                route=_entry().route,
                identified_at="2026-11-16T12:00:00Z",
                source="probe",
                version=_entry().version,
            )
        )
    before = _entry()

    route = mathematica_module._replace_route_identity(
        _SIGNATURE,
        dict(_IDENTITY),
        "13.2.1",
        source="record",
        identified_at=identified_at,
        only_if_later=True,
    )

    if taken:
        assert (_entry().source, _entry().version, _entry().identified_at) == (
            "record",
            "13.2.1",
            identified_at,
        )
        assert route is _entry().route
    else:
        assert _entry() is before and route is before.route


def test_a_replacement_for_an_entry_with_no_route_answers_none() -> None:
    """The entry of a signature for which no launcher resolves."""
    with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
        mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[_SIGNATURE] = (
            mathematica_module._SubstitutionRouteCacheEntry(
                route=None,
                identified_at="2026-11-16T12:00:00Z",
                source="probe",
            )
        )
    before = _entry()

    route = mathematica_module._replace_route_identity(
        _SIGNATURE, dict(_IDENTITY), "13.2.1", source="record", identified_at=utc_now()
    )

    assert route is None
    assert _entry() is before


def test_a_replaced_entry_keeps_its_place_in_the_store_s_order(project_paths) -> None:
    backend = WolframScriptBackend(project_paths)
    _install(backend)
    later = ("an-entry-stored-later",)
    mathematica_module._install_route_for_tests(
        backend,
        _ResolvedWolframRoute(
            command=("/stand-in/later/wolframscript",),
            identity=None,
            fallback_used=False,
            explicit=True,
        ),
        signature=later,
    )

    replaced = mathematica_module._replace_route_identity(
        _SIGNATURE, dict(_IDENTITY), "13.2.1", source="evaluation", identified_at=utc_now()
    )

    assert replaced is not None and _entry().route is replaced
    assert list(mathematica_module._SUBSTITUTION_ROUTE_COMPLETED) == [_SIGNATURE, later]


# --------------------------------------------------------------------------- #
# The recovery row                                                            #
# --------------------------------------------------------------------------- #


def _failing_probe(calls: list) -> object:
    """A stand-in identity probe that fails with an exit code, as a real one
    records it."""

    def probe(command, **kwargs):
        calls.append(tuple(command))
        mathematica_module._record_kernel_probe_failure(
            mathematica_module._KernelProbeFailure(
                kind="exit", command=tuple(command), exit_code=1, head="refused"
            )
        )
        return None

    return probe


def _server_capability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: list):
    """An MCP server's capability in a project that exists, whose probe of
    its launcher fails; the capability and its log's records of an event."""
    from openphysics.capabilities.mathematica import MathematicaCapability
    from openphysics.logging import ProjectLogger, read_log_records

    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    (root / ".openphysics" / "graph.db").touch()
    (root / ".openphysics" / "config.json").write_text("{}", encoding="utf-8")
    paths = ProjectPaths(root)
    launcher = tmp_path / "bin" / "wolframscript"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\nexit 97\n", encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _failing_probe(calls))
    capability = MathematicaCapability(
        paths,
        MathematicaConfig(
            enabled=True,
            operating_mode="binary",
            wolframscript_path=str(launcher),
            sandbox_enabled=False,
            ram_limit_mb=0,
        ),
        logger=ProjectLogger(paths, process="mcp"),
    )

    def records(event: str) -> list[dict]:
        return [record for record in read_log_records(paths) if record["event"] == event]

    return capability, launcher, records


@pytest.mark.asyncio
async def test_a_servers_evaluation_logs_the_recovery_with_its_source(
    tmp_path: Path, monkeypatch
) -> None:
    """An MCP server's capability whose probe failed: its evaluation gives the
    route the kernel's identity, and its next readiness computation is ready
    and logs the recovery, saying the identity came from an evaluation."""
    calls: list = []
    capability, launcher, records = _server_capability(tmp_path, monkeypatch, calls)

    def rows() -> dict:
        return {check.id: check for check in capability.host_readiness_checks()}

    assert rows()["capability_mathematica_kernel"].status == "warning"
    assert len(records("capability_probe_failed")) == 1
    _serve(monkeypatch, _stream("i01_inline"))

    result = await capability.evaluate("1+1")

    assert result.kernel == "Wolfram 13.2.1"
    kernel = rows()["capability_mathematica_kernel"]
    assert kernel.status == "ready"
    assert kernel.message == "Using Wolfram kernel 13.2.1."
    [recovered] = records("capability_probe_recovered")
    assert recovered["message"] == "The Mathematica kernel is identified again."
    assert recovered["context"]["kind"] == "exit"
    assert recovered["context"]["source"] == "evaluation"
    assert recovered["process"] == "mcp"
    assert mathematica_module.get_version(config=capability.config)["version"] == "13.2.1"
    assert calls == [(str(launcher),)]


@pytest.mark.asyncio
async def test_an_adoption_before_the_first_readiness_computation_logs_neither_row(
    tmp_path: Path, monkeypatch
) -> None:
    """A call that resolves the route, whose probe fails, and ends before any
    readiness computation: the route's record of the failed probe goes with
    the adoption, so the row is ready and the log holds neither a failure nor
    a recovery."""
    calls: list = []
    capability, launcher, records = _server_capability(tmp_path, monkeypatch, calls)
    _serve(monkeypatch, _stream("i01_inline"))

    result = await capability.evaluate("1+1")

    assert result.kernel == "Wolfram 13.2.1"
    kernel = {check.id: check for check in capability.host_readiness_checks()}[
        "capability_mathematica_kernel"
    ]
    assert kernel.status == "ready"
    assert kernel.message == "Using Wolfram kernel 13.2.1."
    assert records("capability_probe_failed") == []
    assert records("capability_probe_recovered") == []
    assert calls == [(str(launcher),)]


def test_a_route_the_store_does_not_hold_was_identified_by_a_probe(project_paths) -> None:
    backend = WolframScriptBackend(project_paths)
    held = _install(backend, identity=dict(_PROBED_IDENTITY))

    assert mathematica_module._route_identity_source(held) == "probe"
    assert mathematica_module._route_identity_source(SimpleNamespace(command=_LAUNCHER)) == "probe"
    replaced = mathematica_module._replace_route_identity(
        _SIGNATURE, dict(_IDENTITY), "13.2.1", source="evaluation", identified_at="x"
    )
    assert mathematica_module._route_identity_source(replaced) == "evaluation"
    assert mathematica_module._route_identity_source(held) == "probe"


# --------------------------------------------------------------------------- #
# The affected host                                                           #
# --------------------------------------------------------------------------- #


#: The real compute probe runner, taken before the suite's hermetic
#: fixture replaces it, so the stand-in launcher below is what the probe runs.
_REAL_RUN = _compute_children.run


def _refusing_launcher(directory: Path, stream: Path) -> Path:
    """A launcher that refuses the identity probe's program and answers every
    other with ``stream``, what a kernel wrote."""
    directory.mkdir(parents=True, exist_ok=True)
    launcher = directory / "wolframscript"
    launcher.write_text(
        "#!/bin/sh\n"
        'for argument in "$@"; do\n'
        '  case "$argument" in\n'
        f"    *{mathematica_module._KERNEL_IDENTITY_MARKER}*)\n"
        "      echo 'the identity program is refused' >&2; exit 1 ;;\n"
        "  esac\n"
        "done\n"
        f"exec /bin/cat '{stream}'\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    return launcher


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["binary", "script"])
async def test_the_affected_host_is_identified_by_its_first_evaluation(
    tmp_path: Path, monkeypatch, mode: str
) -> None:
    """A launcher whose kernel will not answer the identity probe and runs
    every evaluation: the row warns and the token is unknown until the first
    evaluation, after which the row is ready with the kernel's version, the
    token is the version, and the log holds the failure and the recovery once
    each. No second probe runs."""
    from openphysics.capabilities.mathematica import MathematicaCapability
    from openphysics.logging import ProjectLogger, read_log_records

    monkeypatch.setattr(_compute_children, "run", _REAL_RUN)
    monkeypatch.delenv("OPENPHYSICS_TEST_HERMETIC", raising=False)
    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    (root / ".openphysics" / "graph.db").touch()
    (root / ".openphysics" / "config.json").write_text("{}", encoding="utf-8")
    paths = ProjectPaths(root)
    launcher = _refusing_launcher(tmp_path / "bin", _STREAMS / "i01_inline.stdout")
    route = (
        {"wolframscript_path": str(launcher)}
        if mode == "binary"
        else {"wolframscript_command": [str(launcher)]}
    )
    config = MathematicaConfig(
        enabled=True, operating_mode=mode, sandbox_enabled=False, ram_limit_mb=0, **route
    )
    capability = MathematicaCapability(paths, config, logger=ProjectLogger(paths, process="mcp"))
    probes: list[tuple] = []
    real_probe = mathematica_module._probe_kernel_identity

    def counted_probe(command, **kwargs):
        probes.append(tuple(command))
        return real_probe(command, **kwargs)

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", counted_probe)
    started: list = []
    real_spawn = asyncio.create_subprocess_exec

    async def recorded_spawn(*command, **kwargs):
        process = await real_spawn(*command, **kwargs)
        started.append((command, process))
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", recorded_spawn)

    def rows() -> dict:
        return {check.id: check for check in capability.host_readiness_checks()}

    def records(event: str) -> list[dict]:
        return [record for record in read_log_records(paths) if record["event"] == event]

    try:
        before = rows()["capability_mathematica_kernel"]
        assert before.status == "warning"
        assert "the readiness probe exited with code 1" in before.message
        assert mathematica_module.get_version(config=config) is None

        result = await capability.evaluate("1+1")

        after = rows()["capability_mathematica_kernel"]
    finally:
        for _command, process in started:
            if process.returncode is None:
                try:
                    psutil.Process(process.pid).kill()
                except psutil.NoSuchProcess:
                    pass
                await process.wait()

    [(command, _process)] = started
    assert ("-file" if mode == "binary" else "-code") in command
    assert result.success is True, result.error
    assert result.output == "p\n7"
    assert result.kernel == "Wolfram 13.2.1"
    assert after.status == "ready"
    assert after.message == "Using Wolfram kernel 13.2.1."
    assert mathematica_module.get_version(config=config)["version"] == "13.2.1"
    [failed] = records("capability_probe_failed")
    assert failed["context"]["kind"] == "exit"
    [recovered] = records("capability_probe_recovered")
    assert recovered["context"]["source"] == "evaluation"
    assert probes == [(str(launcher),)]
