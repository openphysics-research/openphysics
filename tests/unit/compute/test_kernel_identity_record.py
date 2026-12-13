"""The record of the Wolfram kernel's identity, between an MCP server and the
engine.

An MCP server writes the identity its store holds for its route to the
project's database, as ``cas_kernel_identity:mathematica`` in
``project_state_values``: at its readiness computation, where the record the
database holds is not its entry's, and after a call whose end payload gave the
entry the kernel's identity, once the call has left the kernel's slot, on a
worker thread. It writes where the capability is enabled, the project's
database carries this build's schema stamp, and the store's entry has a
readable version. A write that fails leaves one row in the log and fails
nothing; the next readiness computation tries again.

Every probe here is a stand-in, and every call runs on a stand-in process that
writes what a Wolfram 13.2.1 kernel wrote; no launcher runs.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from openphysics.capabilities import mathematica as mathematica_module
from openphysics.capabilities.base import kernel_identity_state_key
from openphysics.capabilities.mathematica import MathematicaCapability, MathematicaConfig
from openphysics.logging import ProjectLogger, read_log_records
from openphysics.project import ProjectPaths
from openphysics.service import BackendService
from openphysics.store.migration import SCHEMA_VERSION

_KEY = kernel_identity_state_key("mathematica")

#: What a Wolfram 13.2.1 kernel wrote for an inline call.
_STREAM = (
    Path(__file__).resolve().parent / "capture_streams" / "i01_inline.stdout"
).read_bytes().decode("utf-8", errors="replace")

#: An identity a probe read: its numbers are numbers.
_PROBED = {
    "raw": "14.0.0 for Linux x86 (64-bit)",
    "version_number": 14.0,
    "release_number": 0,
    "system_id": "Linux-x86-64",
    "kernel_command_path": "/stand-in/WolframKernel",
}
#: The same identity as a record holds it: every value is text.
_PROBED_AS_RECORDED = {
    **_PROBED,
    "version_number": "14.0",
    "release_number": "0",
}


class _Probe:
    """A stand-in identity probe: ``identity``, or, while failing, ``None``
    with a non-zero exit recorded as a real probe records it."""

    def __init__(self, identity: dict | None = None) -> None:
        self.identity = identity
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, command, **kwargs):
        self.calls.append(tuple(command))
        if self.identity is None:
            mathematica_module._record_kernel_probe_failure(
                mathematica_module._KernelProbeFailure(
                    kind="exit", command=tuple(command), exit_code=1, head="refused"
                )
            )
            return None
        return dict(self.identity)


class _Store:
    """The project's store, with the writes of the record counted and, where
    ``raises``, refused."""

    def __init__(self, store, *, raises: bool = False) -> None:
        self._store = store
        self.raises = raises
        self.writes: list[dict] = []
        self.threads: list[threading.Thread] = []
        self.on_write = None

    def set_state_value(self, key, value, *, source="system"):
        if key == _KEY:
            self.writes.append(value)
            self.threads.append(threading.current_thread())
            if self.on_write is not None:
                self.on_write()
            if self.raises:
                raise sqlite3.OperationalError("database is locked")
        return self._store.set_state_value(key, value, source=source)

    def __getattr__(self, name):
        return getattr(self._store, name)


def _launcher(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    launcher = directory / "wolframscript"
    launcher.write_text("#!/bin/sh\nexit 97\n", encoding="utf-8")
    launcher.chmod(0o755)
    return launcher


def _initialized(root: Path) -> SimpleNamespace:
    root.mkdir(parents=True, exist_ok=True)
    service = BackendService(root)
    service.initialize_project()
    # The host screen of the initialization resolved routes of its own.
    mathematica_module._reset_substitution_route_cache_for_tests()
    return SimpleNamespace(paths=service.paths, store=service.store, service=service)


@pytest.fixture
def launcher(tmp_path: Path) -> Path:
    return _launcher(tmp_path / "bin")


@pytest.fixture
def project(project_root: Path) -> SimpleNamespace:
    return _initialized(project_root)


def _config(launcher: Path, **settings) -> MathematicaConfig:
    settings.setdefault("enabled", True)
    return MathematicaConfig(
        operating_mode="binary",
        wolframscript_path=str(launcher),
        sandbox_enabled=False,
        restricted_symbols=[],
        trusted_library_dirs=[],
        ram_limit_mb=0,
        **settings,
    )


def _capability(
    project: SimpleNamespace,
    launcher: Path,
    *,
    process: str | None = "mcp",
    store=None,
    **settings,
) -> MathematicaCapability:
    return MathematicaCapability(
        project.paths,
        _config(launcher, **settings),
        store=store if store is not None else project.store,
        logger=ProjectLogger(project.paths, process=process) if process else None,
    )


def _kernel_row(capability: MathematicaCapability):
    return {check.id: check for check in capability.host_readiness_checks()}[
        "capability_mathematica_kernel"
    ]


def _entry(capability: MathematicaCapability):
    signature = capability.backend._last_route_signature
    return mathematica_module._SUBSTITUTION_ROUTE_COMPLETED.get(signature)


def _records(paths: ProjectPaths, event: str) -> list[dict]:
    if not paths.log_path.exists():
        return []
    return [record for record in read_log_records(paths) if record["event"] == event]


class _Process:
    """A stand-in child that writes ``stdout`` and exits 0."""

    class _Stream:
        def __init__(self, data: bytes) -> None:
            self._chunks = [data] if data else []

        async def read(self, _size: int = -1) -> bytes:
            await asyncio.sleep(0)
            return self._chunks.pop(0) if self._chunks else b""

    def __init__(self, stdout: str) -> None:
        self.stdout = self._Stream(stdout.encode("utf-8"))
        self.stderr = self._Stream(b"")
        self.stdin = None
        self.returncode = 0
        self.pid = None

    async def wait(self) -> int:
        await asyncio.sleep(0)
        return self.returncode

    def kill(self) -> None:
        self.returncode = -9


def _serve(monkeypatch: pytest.MonkeyPatch, stdout: str = _STREAM) -> list[tuple]:
    spawned: list[tuple] = []

    async def spawn(*command, **_kwargs):
        spawned.append(command)
        return _Process(stdout)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    return spawned


# --------------------------------------------------------------------------- #
# The write                                                                   #
# --------------------------------------------------------------------------- #


def test_an_mcp_server_records_what_its_probe_identified_once(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    store = _Store(project.store)
    capability = _capability(project, launcher, store=store)

    assert _kernel_row(capability).status == "ready"

    entry = _entry(capability)
    assert project.store.get_state_value(_KEY) == {
        "identity": _PROBED_AS_RECORDED,
        "version": "14.0.0",
        "route_settings": {
            "operating_mode": "binary",
            "wolframscript_path": str(launcher),
            "wolframscript_command": None,
        },
        "launcher": [str(launcher)],
        "identified_at": entry.identified_at,
        "source": "probe",
    }

    # A second readiness computation, and a second capability object for the
    # same entry, write nothing.
    _kernel_row(capability)
    _kernel_row(_capability(project, launcher, store=store))
    assert len(store.writes) == 1


def test_a_routing_command_is_recorded_with_the_route_s_settings(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    capability = MathematicaCapability(
        project.paths,
        MathematicaConfig(
            enabled=True,
            operating_mode="script",
            wolframscript_command=[str(launcher), "remote-host"],
        ),
        store=project.store,
        logger=ProjectLogger(project.paths, process="mcp"),
    )

    _kernel_row(capability)

    record = project.store.get_state_value(_KEY)
    assert record["route_settings"] == {
        "operating_mode": "script",
        "wolframscript_path": None,
        "wolframscript_command": [str(launcher), "remote-host"],
    }
    assert record["launcher"] == [str(launcher), "remote-host"]


@pytest.mark.parametrize("process", ["daemon", None], ids=["daemon", "no-logger"])
def test_a_process_that_is_no_mcp_server_writes_nothing(
    project, launcher, monkeypatch: pytest.MonkeyPatch, process: str | None
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    store = _Store(project.store)

    assert _kernel_row(_capability(project, launcher, process=process, store=store)).status == "ready"

    assert store.writes == []
    assert project.store.get_state_value(_KEY) is None


def test_a_disabled_capability_writes_nothing(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    store = _Store(project.store)

    _kernel_row(_capability(project, launcher, store=store, enabled=False))

    assert store.writes == []


def test_a_failed_identification_writes_nothing(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    store = _Store(project.store)

    assert _kernel_row(_capability(project, launcher, store=store)).status == "warning"

    assert store.writes == []


def test_a_route_with_no_signature_writes_nothing(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _Store(project.store)
    capability = _capability(project, launcher, store=store)
    route = SimpleNamespace(
        command=(str(launcher),),
        identity=dict(_PROBED),
        fallback_used=False,
        probe_failure=None,
    )
    monkeypatch.setattr(capability.backend, "_selected_route", lambda: route)

    assert _kernel_row(capability).status == "ready"

    assert store.writes == []


def test_a_folder_that_is_no_project_gets_no_record_and_no_log(
    tmp_path: Path, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    folder = tmp_path / "folder"
    folder.mkdir()
    writes: list = []
    store = SimpleNamespace(
        set_state_value=lambda *args, **kwargs: writes.append(args),
        get_state_value=lambda *args, **kwargs: None,
        get_revision=lambda *args: 0,
    )
    paths = ProjectPaths(folder)
    capability = MathematicaCapability(
        paths, _config(launcher), store=store, logger=ProjectLogger(paths, process="mcp")
    )

    assert _kernel_row(capability).status == "ready"

    assert writes == []
    assert not (folder / ".openphysics").exists()


def _stamp(paths: ProjectPaths, version: int) -> None:
    with sqlite3.connect(paths.db_path) as conn:
        conn.execute(f"PRAGMA user_version = {int(version)}")


def test_a_write_skipped_for_another_schema_stamp_is_made_once_the_stamp_is_this_builds(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    store = _Store(project.store)
    capability = _capability(project, launcher, store=store)
    _stamp(project.paths, SCHEMA_VERSION - 1)
    try:
        _kernel_row(capability)
        assert store.writes == []
    finally:
        _stamp(project.paths, SCHEMA_VERSION)

    _kernel_row(capability)

    assert len(store.writes) == 1
    assert project.store.get_state_value(_KEY)["version"] == "14.0.0"


def test_two_projects_in_one_process_each_write_their_record_once(
    tmp_path: Path, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _initialized(tmp_path / "first")
    second = _initialized(tmp_path / "second")
    probe = _Probe(_PROBED)
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    stores = [_Store(first.store), _Store(second.store)]
    capabilities = [
        _capability(project, launcher, store=store)
        for project, store in zip((first, second), stores)
    ]

    for _ in range(2):
        for capability in capabilities:
            _kernel_row(capability)

    assert [len(store.writes) for store in stores] == [1, 1]
    assert len(probe.calls) == 1
    for project in (first, second):
        assert project.store.get_state_value(_KEY)["version"] == "14.0.0"


def test_a_store_that_raises_fails_no_row_and_logs_once(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    store = _Store(project.store, raises=True)
    capability = _capability(project, launcher, store=store)

    assert _kernel_row(capability).status == "ready"
    assert _kernel_row(capability).status == "ready"

    # The database holds no record of the entry: each computation tries again,
    # and the log holds the failure once.
    assert len(store.writes) == 2
    [failed] = _records(project.paths, "capability_execution_failed")
    assert failed["level"] == "warning"
    assert failed["message"] == "Could not publish the Wolfram kernel identity for the engine."
    assert failed["context"]["failure_kind"] == "kernel_identity_visibility"
    assert failed["process"] == "mcp"


def test_a_record_that_cannot_be_read_is_not_written_over(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A readiness computation whose read of the record fails writes nothing
    and logs nothing; the next one, whose read answers, writes."""
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    store = _Store(project.store)
    capability = _capability(project, launcher, store=store)
    answered = project.store.get_state_value

    def locked(key):
        if key == _KEY:
            raise sqlite3.OperationalError("database is locked")
        return answered(key)

    store.get_state_value = locked
    assert _kernel_row(capability).status == "ready"
    assert store.writes == []
    assert _records(project.paths, "capability_execution_failed") == []

    del store.get_state_value
    assert _kernel_row(capability).status == "ready"
    assert len(store.writes) == 1
    assert project.store.get_state_value(_KEY)["version"] == "14.0.0"


def test_a_probe_s_value_of_600_characters_is_recorded_cut_at_512(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = "14.0.0 for Linux " + "y" * 583
    assert len(raw) == 600
    monkeypatch.setattr(
        mathematica_module, "_probe_kernel_identity", _Probe({**_PROBED, "raw": raw})
    )

    _kernel_row(_capability(project, launcher))

    record = project.store.get_state_value(_KEY)
    assert record["identity"]["raw"] == raw[:512]
    assert record["version"] == "14.0.0"


@pytest.mark.asyncio
async def test_an_evaluation_s_identity_is_recorded_once_the_call_has_left_the_slot(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server whose probe failed: its evaluation gives the route the
    kernel's identity, which is written for the engine on a thread other than
    the loop's, with the kernel's slot free, and with the entry's time."""
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    store = _Store(project.store)
    capability = _capability(project, launcher, store=store, max_concurrent=1)
    assert _kernel_row(capability).status == "warning"
    assert store.writes == []
    slot_held: list[bool] = []
    store.on_write = lambda: slot_held.append(capability.backend._kernel_semaphore.locked())
    _serve(monkeypatch)

    result = await capability.evaluate("1+1")

    assert result.kernel == "Wolfram 13.2.1"
    entry = _entry(capability)
    assert project.store.get_state_value(_KEY) == {
        "identity": {
            "raw": "13.2.1 for Linux x86 (64-bit) (January 28, 2023)",
            "version_number": "13.2",
            "release_number": "1",
            "system_id": "Linux-x86-64",
            "kernel_command_path": (
                "/usr/local/Wolfram/Mathematica/13.2/SystemFiles/Kernel/Binaries/"
                "Linux-x86-64/WolframKernel"
            ),
        },
        "version": "13.2.1",
        "route_settings": {
            "operating_mode": "binary",
            "wolframscript_path": str(launcher),
            "wolframscript_command": None,
        },
        "launcher": [str(launcher)],
        "identified_at": entry.identified_at,
        "source": "evaluation",
    }
    assert store.threads[0] is not threading.current_thread()
    assert slot_held == [False]

    # A second call of the same version, and the next readiness computation,
    # write nothing more.
    await capability.evaluate("1+1")
    assert _kernel_row(capability).status == "ready"
    assert len(store.writes) == 1


@pytest.mark.asyncio
async def test_an_evaluation_in_a_process_that_is_no_mcp_server_writes_nothing(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    store = _Store(project.store)
    capability = _capability(project, launcher, process="daemon", store=store)
    _serve(monkeypatch)

    result = await capability.evaluate("1+1")

    assert result.kernel == "Wolfram 13.2.1"
    assert _entry(capability).source == "evaluation"
    assert store.writes == []


@pytest.mark.asyncio
async def test_an_evaluation_whose_record_cannot_be_written_succeeds(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    store = _Store(project.store, raises=True)
    capability = _capability(project, launcher, store=store)
    _kernel_row(capability)
    _serve(monkeypatch)

    result = await capability.evaluate("1+1")

    assert result.success is True and result.kernel == "Wolfram 13.2.1"
    assert len(store.writes) == 1
    assert len(_records(project.paths, "capability_execution_failed")) == 1


@pytest.mark.asyncio
async def test_an_evaluation_of_another_version_replaces_the_record(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A probe identified 14.0.0 and it was recorded; an evaluation names
    13.2.1, and the record follows it."""
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    store = _Store(project.store)
    capability = _capability(project, launcher, store=store)
    _kernel_row(capability)
    assert project.store.get_state_value(_KEY)["version"] == "14.0.0"
    _serve(monkeypatch)

    await capability.evaluate("1+1")

    record = project.store.get_state_value(_KEY)
    assert (record["version"], record["source"]) == ("13.2.1", "evaluation")
    assert len(store.writes) == 2


#: An identity a probe read of the recorded streams' kernel: a call through
#: the route names the version the entry holds.
_PROBED_AS_THE_STREAM = {
    **_PROBED,
    "raw": "13.2.1 for Linux x86 (64-bit) (January 28, 2023)",
    "version_number": 13.2,
    "release_number": 1,
}


def _serve_route(project: SimpleNamespace, launcher: Path) -> None:
    """The project's settings name ``launcher`` as the route's."""
    project.store.patch_config(
        "capabilities",
        {
            "mathematica": {
                "enabled": True,
                "operating_mode": "binary",
                "wolframscript_path": str(launcher),
                "sandbox_enabled": False,
                "ram_limit_mb": 0,
            }
        },
    )


def test_a_route_served_again_after_another_is_recorded_again(
    project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server on the project's live settings serves one route, another, and
    the first again: each readiness computation leaves the record of the
    route it serves."""
    first, second = _launcher(tmp_path / "first"), _launcher(tmp_path / "second")
    identities = {str(first): _PROBED_AS_THE_STREAM, str(second): _PROBED}
    calls: list[tuple[str, ...]] = []

    def probe(command, **kwargs):
        calls.append(tuple(command))
        return dict(identities[command[0]])

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    server = MathematicaCapability(
        project.paths, store=project.store, logger=ProjectLogger(project.paths, process="mcp")
    )

    for launcher, version in ((first, "13.2.1"), (second, "14.0.0"), (first, "13.2.1")):
        _serve_route(project, launcher)
        assert _kernel_row(server).message == f"Using Wolfram kernel {version}."
        record = project.store.get_state_value(_KEY)
        assert record["route_settings"]["wolframscript_path"] == str(launcher)
        assert record["version"] == version

    assert calls == [(str(first),), (str(second),)]


def test_a_record_another_server_wrote_is_written_over_at_the_next_readiness_computation(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    capability = _capability(project, launcher)
    _kernel_row(capability)
    _write_record(project, launcher, identified_at="2099-01-01T00:00:00Z")

    _kernel_row(capability)

    record = project.store.get_state_value(_KEY)
    assert (record["version"], record["source"]) == ("14.0.0", "probe")
    assert record["identified_at"] == _entry(capability).identified_at


class _HeldFirstWrite:
    """The project's store, whose first write of the record waits, as on a
    busy database, until a second write of it has been made."""

    def __init__(self, store) -> None:
        self._store = store
        self._lock = threading.Lock()
        self.writes: list[dict] = []
        self.first_waiting = threading.Event()
        self.second_made = threading.Event()

    def set_state_value(self, key, value, *, source="system"):
        if key != _KEY:
            return self._store.set_state_value(key, value, source=source)
        with self._lock:
            self.writes.append(value)
            first = len(self.writes) == 1
        if first:
            self.first_waiting.set()
            assert self.second_made.wait(timeout=10)
            return self._store.set_state_value(key, value, source=source)
        self._store.set_state_value(key, value, source=source)
        self.second_made.set()
        return None

    def __getattr__(self, name):
        return getattr(self._store, name)


@pytest.mark.asyncio
async def test_a_first_write_that_lands_after_a_second_is_put_right_at_the_next_readiness_computation(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A readiness computation writes the probe's 14.0.0 and its write waits;
    meanwhile an evaluation reports 13.2.1, and its write lands first. The
    database holds the older identity until the server's next readiness
    computation, which writes the entry's."""
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    store = _HeldFirstWrite(project.store)
    capability = _capability(project, launcher, store=store, max_concurrent=1)
    _serve(monkeypatch)

    readiness = asyncio.ensure_future(asyncio.to_thread(_kernel_row, capability))
    while not store.first_waiting.is_set():
        await asyncio.sleep(0.01)
    await capability.evaluate("1+1")
    await readiness

    assert _entry(capability).version == "13.2.1"
    assert project.store.get_state_value(_KEY)["version"] == "14.0.0"

    _kernel_row(capability)

    record = project.store.get_state_value(_KEY)
    assert (record["version"], record["source"]) == ("13.2.1", "evaluation")
    assert len(store.writes) == 3


@pytest.mark.asyncio
async def test_a_call_whose_payload_names_the_version_the_entry_holds_writes_nothing(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A probe identified the kernel and no readiness computation has run: the
    call's payload names the version the entry holds, and the call writes
    nothing; the next readiness computation writes the probe's entry."""
    monkeypatch.setattr(
        mathematica_module, "_probe_kernel_identity", _Probe(_PROBED_AS_THE_STREAM)
    )
    store = _Store(project.store)
    capability = _capability(project, launcher, store=store)
    capability.backend._selected_route()
    _serve(monkeypatch)

    result = await capability.evaluate("1+1")

    assert result.success is True and result.kernel == "Wolfram 13.2.1"
    assert store.writes == []
    _kernel_row(capability)
    [record] = store.writes
    assert (record["version"], record["source"]) == ("13.2.1", "probe")


@pytest.mark.asyncio
async def test_a_failed_write_is_tried_again_at_the_next_readiness_computation_and_at_no_call_between(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        mathematica_module, "_probe_kernel_identity", _Probe(_PROBED_AS_THE_STREAM)
    )
    store = _Store(project.store, raises=True)
    capability = _capability(project, launcher, store=store)
    _kernel_row(capability)
    assert len(store.writes) == 1
    _serve(monkeypatch)

    result = await capability.evaluate("1+1")
    await capability.evaluate("1+1")

    assert result.success is True
    assert len(store.writes) == 1
    _kernel_row(capability)
    assert len(store.writes) == 2
    assert len(_records(project.paths, "capability_execution_failed")) == 1


def test_the_record_s_key_is_the_one_the_data_model_names(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))

    _kernel_row(_capability(project, launcher))

    assert kernel_identity_state_key("mathematica") == "cas_kernel_identity:mathematica"
    record = project.store.get_state_value("cas_kernel_identity:mathematica")
    assert record["version"] == "14.0.0"


def test_the_record_s_time_is_the_entry_s_and_not_the_write_s(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    capability = _capability(project, launcher)
    capability.backend._selected_route()
    _set_identified_at(capability, "2000-01-01T00:00:00Z")

    _kernel_row(capability)

    assert project.store.get_state_value(_KEY)["identified_at"] == "2000-01-01T00:00:00Z"


def test_a_database_stamped_by_a_newer_build_gets_no_record(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    store = _Store(project.store)
    capability = _capability(project, launcher, store=store)
    _stamp(project.paths, SCHEMA_VERSION + 1)
    try:
        _kernel_row(capability)
    finally:
        _stamp(project.paths, SCHEMA_VERSION)

    assert store.writes == []


def test_a_folder_whose_stamped_database_has_no_configuration_gets_no_record_and_no_log(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folder's database carries this build's stamp and its configuration
    is gone: it is no project, and a store that would read and write there
    regardless is handed nothing."""
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))

    class _ReadsNothing(_Store):
        def get_state_value(self, key, **kwargs):
            return None

    store = _ReadsNothing(project.store)
    project.paths.config_path.unlink()

    assert _kernel_row(_capability(project, launcher, store=store)).status == "ready"

    assert store.writes == []
    assert _records(project.paths, "capability_execution_failed") == []


def test_a_route_resolved_again_for_moved_kernels_is_recorded_again(
    project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unpinned ``auto`` route found among the machine's kernels: they
    move, the route is resolved again with another version, and the next
    readiness computation records it."""
    launcher = _launcher(tmp_path / "auto-bin")
    kernels = []
    for version in ("14.0", "13.2"):
        path = tmp_path / f"kernel-{version}" / "WolframKernel"
        path.parent.mkdir()
        path.write_text("#!/bin/sh\nexit 97\n", encoding="utf-8")
        path.chmod(0o755)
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
    identities = {
        (str(launcher), "-local", str(kernels[0].path)): dict(_PROBED),
        (str(launcher), "-local", str(kernels[1].path)): {
            **_PROBED,
            "raw": "13.2.0 for Linux x86 (64-bit)",
            "version_number": 13.2,
            "release_number": 0,
        },
    }

    def probe(command, **kwargs):
        identity = identities.get(tuple(command))
        if identity is None:
            mathematica_module._record_kernel_probe_failure(
                mathematica_module._KernelProbeFailure(
                    kind="exit", command=tuple(command), exit_code=1
                )
            )
            return None
        return dict(identity)

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    capability = MathematicaCapability(
        project.paths,
        MathematicaConfig(enabled=True, operating_mode="auto"),
        store=project.store,
        logger=ProjectLogger(project.paths, process="mcp"),
    )
    assert _kernel_row(capability).message.startswith("Using Wolfram kernel 14.0.0")
    assert project.store.get_state_value(_KEY)["version"] == "14.0.0"

    shown[:] = [kernels[1]]

    assert _kernel_row(capability).message.startswith("Using Wolfram kernel 13.2.0")
    record = project.store.get_state_value(_KEY)
    assert (record["version"], record["launcher"]) == (
        "13.2.0",
        [str(launcher), "-local", str(kernels[1].path)],
    )


@pytest.mark.asyncio
async def test_a_failed_call_that_reported_the_kernel_records_it(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An aborted evaluation fails and its payload names the kernel: the
    adoption gives the entry the identity, and the call records it."""
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    store = _Store(project.store)
    capability = _capability(project, launcher, store=store)
    assert _kernel_row(capability).status == "warning"
    abort = (
        Path(__file__).resolve().parent / "capture_streams" / "i06_abort.stdout"
    ).read_bytes().decode("utf-8", errors="replace")
    _serve(monkeypatch, abort)

    result = await capability.evaluate("Abort[]")

    assert result.success is False and result.kernel == "Wolfram 13.2.1"
    [record] = store.writes
    assert (record["version"], record["source"]) == ("13.2.1", "evaluation")


def test_a_failed_write_s_row_is_kept_apart_from_the_licence_verdict_s(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both writes fail: each leaves its own row."""
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))

    def refused(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(project.store, "set_state_value", refused)
    capability = _capability(project, launcher)

    capability.backend._persist_license_verdict(
        capability.backend._new_verdict(status="ok", detail=None)
    )
    _kernel_row(capability)

    failed = _records(project.paths, "capability_execution_failed")
    assert sorted(row["context"]["failure_kind"] for row in failed) == [
        "kernel_identity_visibility",
        "license_visibility",
    ]


# --------------------------------------------------------------------------- #
# The read                                                                    #
# --------------------------------------------------------------------------- #


#: The identity of the recorded streams' kernel, as a record holds it.
_RECORDED = {
    "raw": "13.2.1 for Linux x86 (64-bit) (January 28, 2023)",
    "version_number": "13.2",
    "release_number": "1",
    "system_id": "Linux-x86-64",
    "kernel_command_path": "/stand-in/13.2/WolframKernel",
}


def _settings(launcher: Path) -> dict:
    return {
        "operating_mode": "binary",
        "wolframscript_path": str(launcher),
        "wolframscript_command": None,
    }


def _write_record(project, launcher: Path, **fields) -> dict:
    record = {
        "identity": dict(_RECORDED),
        "version": "13.2.1",
        "route_settings": _settings(launcher),
        "launcher": [str(launcher)],
        "identified_at": "2026-11-17T12:00:00Z",
        "source": "evaluation",
        **fields,
    }
    project.store.set_state_value(_KEY, record)
    return record


def _set_identified_at(capability: MathematicaCapability, identified_at: str) -> None:
    signature = capability.backend._last_route_signature
    with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
        entry = mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[signature]
        mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[signature] = (
            mathematica_module._SubstitutionRouteCacheEntry(
                route=entry.route,
                identified_at=identified_at,
                source=entry.source,
                version=entry.version,
            )
        )


def test_an_engine_whose_probe_failed_takes_the_record(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row is ready with the record's version, the token is the version,
    and the log holds the probe's failure and a recovery whose source is the
    record, once each."""
    probe = _Probe()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    _write_record(project, launcher, identified_at="2000-01-01T00:00:00Z")
    engine = _capability(project, launcher, process="daemon")

    row = _kernel_row(engine)
    _kernel_row(engine)

    assert row.status == "ready"
    assert row.message == "Using Wolfram kernel 13.2.1."
    assert mathematica_module.get_version(config=engine.config)["version"] == "13.2.1"
    entry = _entry(engine)
    assert (entry.source, entry.version, entry.identified_at) == (
        "record",
        "13.2.1",
        "2000-01-01T00:00:00Z",
    )
    assert entry.route.identity == _RECORDED
    assert entry.route.command == (str(launcher),)
    [failed] = _records(project.paths, "capability_probe_failed")
    assert failed["process"] == "daemon" and failed["context"]["kind"] == "exit"
    [recovered] = _records(project.paths, "capability_probe_recovered")
    assert recovered["context"]["source"] == "record"
    assert recovered["context"]["kind"] == "exit"
    assert len(probe.calls) == 1


@pytest.mark.parametrize(
    ("identified_at", "taken"),
    [
        ("2026-11-17T12:00:01Z", True),
        ("2026-11-17T12:00:00Z", False),
        ("2026-11-17T11:59:59Z", False),
    ],
    ids=["later", "same-second", "earlier"],
)
def test_an_engine_whose_probe_answered_takes_a_later_record_of_another_version(
    project, launcher, monkeypatch: pytest.MonkeyPatch, identified_at: str, taken: bool
) -> None:
    """The engine's probe identified 14.0.0 at noon; a record of 13.2.1 is
    taken where it was identified later, and not in the same second or
    before."""
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    engine = _capability(project, launcher, process="daemon")
    assert _kernel_row(engine).message == "Using Wolfram kernel 14.0.0."
    _set_identified_at(engine, "2026-11-17T12:00:00Z")
    _write_record(project, launcher, identified_at=identified_at)

    row = _kernel_row(engine)

    version = "13.2.1" if taken else "14.0.0"
    assert row.message == f"Using Wolfram kernel {version}."
    assert mathematica_module.get_version(config=engine.config)["version"] == version
    assert _entry(engine).source == ("record" if taken else "probe")


def test_a_record_of_the_version_the_engine_holds_changes_nothing(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    engine = _capability(project, launcher, process="daemon")
    _kernel_row(engine)
    before = _entry(engine)
    _write_record(
        project,
        launcher,
        identity=dict(_PROBED_AS_RECORDED),
        version="14.0.0",
        identified_at="2099-01-01T00:00:00Z",
    )

    _kernel_row(engine)

    assert _entry(engine) is before


@pytest.mark.parametrize(
    "settings",
    [
        {"operating_mode": "auto", "wolframscript_path": None, "wolframscript_command": None},
        {"operating_mode": "binary", "wolframscript_path": "/elsewhere/wolframscript",
         "wolframscript_command": None},
        {"operating_mode": "script", "wolframscript_path": None,
         "wolframscript_command": ["/stand-in/route"]},
    ],
    ids=["another-mode", "another-path", "another-command"],
)
def test_a_record_of_other_route_settings_is_left_alone(
    project, launcher, monkeypatch: pytest.MonkeyPatch, settings: dict
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    _write_record(project, launcher, route_settings=settings)
    engine = _capability(project, launcher, process="daemon")

    assert _kernel_row(engine).status == "warning"
    assert mathematica_module.get_version(config=engine.config) is None
    assert _entry(engine).source == "probe"


def test_a_record_of_another_operating_mode_alone_is_left_alone(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record names the engine's launcher and routing command under
    ``auto``; the engine's route is ``binary``."""
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    _write_record(
        project, launcher, route_settings={**_settings(launcher), "operating_mode": "auto"}
    )
    engine = _capability(project, launcher, process="daemon")

    assert _kernel_row(engine).status == "warning"
    assert _entry(engine).source == "probe"


@pytest.mark.parametrize(
    "fields",
    [
        {"identified_at": "garbage"},
        {"identified_at": 5},
        {"identified_at": None},
        {"identified_at": "2026-13-01T00:00:00Z"},
        {"identified_at": "2026-11-17T12:00:00.5Z"},
        {"identity": {"raw": "Wolfram", "version_number": "x"}},
        {"identity": "13.2.1"},
        {"route_settings": None},
        {"route_settings": ["binary"]},
    ],
    ids=[
        "time-of-text",
        "time-a-number",
        "time-missing",
        "time-of-no-month",
        "time-with-a-fraction",
        "no-version",
        "identity-of-text",
        "no-route-settings",
        "route-settings-of-a-list",
    ],
)
def test_a_misshapen_record_is_left_alone_and_raises_nothing(
    project, launcher, monkeypatch: pytest.MonkeyPatch, fields: dict
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    record = _write_record(project, launcher)
    for key, value in fields.items():
        if value is None:
            record.pop(key)
        else:
            record[key] = value
    project.store.set_state_value(_KEY, record)
    engine = _capability(project, launcher, process="daemon")

    assert _kernel_row(engine).status == "warning"
    assert _entry(engine).source == "probe"


@pytest.mark.parametrize("value", [["13.2.1"], "13.2.1", 7], ids=["list", "text", "number"])
def test_a_record_that_is_no_mapping_is_left_alone(
    project, launcher, monkeypatch: pytest.MonkeyPatch, value
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    project.store.set_state_value(_KEY, value)
    engine = _capability(project, launcher, process="daemon")

    assert _kernel_row(engine).status == "warning"


def test_a_record_for_an_engine_whose_launcher_does_not_resolve_changes_nothing(
    project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = _Probe()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    missing = tmp_path / "missing" / "wolframscript"
    _write_record(project, missing)
    engine = _capability(project, missing, process="daemon")

    rows = {check.id: check for check in engine.host_readiness_checks()}

    assert rows["capability_mathematica_executable"].status == "blocking"
    assert "capability_mathematica_kernel" not in rows
    assert probe.calls == []


def test_a_store_whose_read_raises_leaves_the_row_as_its_probe_left_it(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    _write_record(project, launcher)

    class _Raising(_Store):
        def get_state_value(self, key, **kwargs):
            raise sqlite3.OperationalError("database is locked")

    engine = _capability(project, launcher, process="daemon", store=_Raising(project.store))

    assert _kernel_row(engine).status == "warning"


def test_an_mcp_server_never_takes_the_record(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    _write_record(project, launcher)
    server = _capability(project, launcher, process="mcp")

    assert _kernel_row(server).status == "warning"
    assert _entry(server).source == "probe"
    assert mathematica_module.get_version(config=server.config) is None


def test_a_record_s_value_of_600_characters_is_taken_cut_at_512(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    raw = "13.2.1 for Linux " + "y" * 583
    _write_record(project, launcher, identity={**_RECORDED, "raw": raw})
    engine = _capability(project, launcher, process="daemon")

    assert _kernel_row(engine).message == "Using Wolfram kernel 13.2.1."
    assert _entry(engine).route.identity["raw"] == raw[:512]


def test_an_engine_whose_re_read_reads_no_version_keeps_the_record_s_identity(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine took a server's record where its probe failed; a rescan's
    probe fails as well, and the entry keeps the record's identity, its time
    and its source, at two probes in all, with no row more in the log."""
    probe = _Probe()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    _write_record(project, launcher)
    engine = _capability(project, launcher, process="daemon")
    assert _kernel_row(engine).message == "Using Wolfram kernel 13.2.1."
    before = _entry(engine)

    mathematica_module.identify_kernel_routes_again()

    row = _kernel_row(engine)
    assert (row.status, row.message) == ("ready", "Using Wolfram kernel 13.2.1.")
    after = _entry(engine)
    assert after.route is before.route
    assert (after.source, after.identified_at, after.identify_again) == (
        "record",
        "2026-11-17T12:00:00Z",
        False,
    )
    assert len(probe.calls) == 2
    assert len(_records(project.paths, "capability_probe_failed")) == 1
    [recovered] = _records(project.paths, "capability_probe_recovered")
    assert recovered["context"]["source"] == "record"


def test_an_engine_whose_re_read_reads_no_version_takes_a_later_record_in_that_computation(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine's probe identified 14.0.0 at noon of a day long past; a
    rescan's probe fails, and a record of 13.2.1 identified a second later is
    taken in the readiness computation the rescan starts."""
    probe = _Probe(_PROBED)
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    engine = _capability(project, launcher, process="daemon")
    assert _kernel_row(engine).message == "Using Wolfram kernel 14.0.0."
    _set_identified_at(engine, "2000-01-01T12:00:00Z")
    probe.identity = None
    mathematica_module.identify_kernel_routes_again()
    _write_record(project, launcher, identified_at="2000-01-01T12:00:01Z")

    assert _kernel_row(engine).message == "Using Wolfram kernel 13.2.1."

    entry = _entry(engine)
    assert (entry.source, entry.identified_at) == ("record", "2000-01-01T12:00:01Z")
    assert mathematica_module.get_version(config=engine.config)["version"] == "13.2.1"
    assert len(probe.calls) == 2


# --------------------------------------------------------------------------- #
# The version the compose signals' digest takes                               #
# --------------------------------------------------------------------------- #


def _block(launcher: Path, **settings) -> dict:
    return {
        "mathematica": {
            "enabled": True,
            "operating_mode": "binary",
            "wolframscript_path": str(launcher),
            **settings,
        }
    }


def test_the_held_version_is_the_store_s_entry_s_and_starts_no_probe(
    launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = _Probe(_PROBED)
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)

    assert mathematica_module.held_kernel_version(_block(launcher)) is None
    assert probe.calls == []

    mathematica_module._resolve_substitution_route(
        MathematicaConfig.from_capabilities(_block(launcher))
    )

    assert mathematica_module.held_kernel_version(_block(launcher)) == "14.0.0"
    assert mathematica_module.held_kernel_version(_block(launcher, enabled=False)) is None
    assert len(probe.calls) == 1


def test_a_failed_identification_holds_no_version(
    launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    mathematica_module._resolve_substitution_route(
        MathematicaConfig.from_capabilities(_block(launcher))
    )

    assert mathematica_module.held_kernel_version(_block(launcher)) is None


@pytest.mark.parametrize(
    "block",
    [
        {"mathematica": {"ram_limit_mb": "abc"}},
        {"mathematica": {"trusted_library_dirs": 5}},
        "not a block",
    ],
    ids=["ram-limit-of-text", "library-dirs-a-number", "text"],
)
def test_a_block_the_configuration_cannot_be_built_from_holds_no_version(block) -> None:
    assert mathematica_module.held_kernel_version(block) is None


def test_a_signature_that_cannot_be_computed_holds_no_version(
    launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unresolvable(config):
        raise RuntimeError("the route's settings cannot be read")

    monkeypatch.setattr(mathematica_module, "_route_inputs", unresolvable)

    assert mathematica_module.held_kernel_version(_block(launcher)) is None


def test_the_held_version_does_not_wait_for_a_resolution_in_progress(
    launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, release = threading.Event(), threading.Event()

    def held(command, **kwargs):
        started.set()
        assert release.wait(timeout=10)
        return dict(_PROBED)

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", held)
    config = MathematicaConfig.from_capabilities(_block(launcher))
    resolver = threading.Thread(
        target=mathematica_module._resolve_substitution_route, args=(config,), daemon=True
    )
    resolver.start()
    try:
        assert started.wait(timeout=10)
        answers: list = []
        reader = threading.Thread(
            target=lambda: answers.append(
                mathematica_module.held_kernel_version(_block(launcher))
            ),
            daemon=True,
        )
        reader.start()
        reader.join(timeout=2.0)
        assert not reader.is_alive()
        assert answers == [None]
    finally:
        release.set()
        resolver.join(timeout=10)
    assert not resolver.is_alive()
    assert mathematica_module.held_kernel_version(_block(launcher)) == "14.0.0"


# --------------------------------------------------------------------------- #
# Two services on one database                                                #
# --------------------------------------------------------------------------- #


class _ProcessStore:
    """The store of resolved routes one process holds; installed in the module
    while that process has the turn, as a second process holds its own."""

    def __init__(self) -> None:
        from collections import OrderedDict

        self.completed: OrderedDict = OrderedDict()
        self.in_flight: dict = {}


class _TwoProcesses:
    """An engine and an MCP server on one project, each with its own store of
    routes, and the compose passes each asked for."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from openphysics.skills.compose_coordinator import ComposeOutcome

        self.engine = BackendService(root, process="daemon")
        self.server = BackendService(root, process="mcp")
        self._stores = {id(self.engine): _ProcessStore(), id(self.server): _ProcessStore()}
        self.passes: list[tuple[str, str]] = []
        passes = self.passes

        def request_compose(service, **kwargs):
            passes.append((service.logger.process, kwargs["trigger"]))
            return ComposeOutcome(status="queued")

        # The compose seam runs no pass on a thread of its own here: every
        # compose is the test's, under the store of the process whose turn it is.
        monkeypatch.setattr(BackendService, "request_compose", request_compose)
        self._saved = (
            mathematica_module._SUBSTITUTION_ROUTE_COMPLETED,
            mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT,
        )

    def turn(self, service: BackendService) -> None:
        store = self._stores[id(service)]
        mathematica_module._SUBSTITUTION_ROUTE_COMPLETED = store.completed
        mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT = store.in_flight

    def close(self) -> None:
        for store in self._stores.values():
            assert store.in_flight == {}
        (
            mathematica_module._SUBSTITUTION_ROUTE_COMPLETED,
            mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT,
        ) = self._saved


def _checks(envelope: dict) -> dict:
    return {check["id"]: check for check in envelope["checks"]}


def _stale_rows(paths: ProjectPaths) -> list[dict]:
    if not paths.log_path.exists():
        return []
    return [
        record
        for record in read_log_records(paths)
        if str(record.get("event", "")).startswith("skill_manifest_stale")
    ]


@pytest.mark.asyncio
async def test_an_engine_whose_probe_fails_follows_a_server_s_evaluation_without_a_run_of_composes(
    project_root: Path, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine's probe fails, and so does the server's. After the server's
    evaluation the engine's row is ready, its token is the version, and at its
    next read its compose signals' hash is the server's manifest's, with no
    compose pass asked for and no stale-manifest row; a read with a warm memo
    composes nothing; and the same after a staffing write."""
    project = _initialized(project_root)
    project.store.patch_config(
        "capabilities",
        {
            "mathematica": {
                "enabled": True,
                "operating_mode": "binary",
                "wolframscript_path": str(launcher),
                "sandbox_enabled": False,
                "ram_limit_mb": 0,
            }
        },
    )
    probe = _Probe()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    import openphysics.skills.compositor as compositor

    composes: list[int] = []
    real_compose = compositor.compose_instruction_bundles

    def counted(*args, **kwargs):
        composes.append(1)
        return real_compose(*args, **kwargs)

    monkeypatch.setattr(compositor, "compose_instruction_bundles", counted)
    processes = _TwoProcesses(project_root, monkeypatch)
    engine, server = processes.engine, processes.server
    try:
        processes.turn(engine)
        engine.compose_skills()
        before = engine.readiness()
        assert _checks(before)["capability_mathematica_kernel"]["status"] == "warning"
        assert _checks(before)["skills"]["status"] == "ready"

        processes.turn(server)
        assert _checks(server.readiness())["capability_mathematica_kernel"]["status"] == "warning"
        _serve(monkeypatch)
        result = await server.capabilities.get("mathematica").evaluate("1+1")
        assert result.kernel == "Wolfram 13.2.1"
        assert project.store.get_state_value(_KEY)["version"] == "13.2.1"
        server.compose_skills()
        manifest_hash = server._readiness_compose_signals()["latest_manifest_hash"]
        assert _checks(server.readiness())["skills"]["status"] == "ready"

        processes.turn(engine)
        composes.clear()
        after = engine.readiness()
        kernel = _checks(after)["capability_mathematica_kernel"]
        assert (kernel["status"], kernel["message"]) == (
            "ready",
            "Using Wolfram kernel 13.2.1.",
        )
        engine_config = MathematicaConfig.from_capabilities(
            engine.get_settings()["capabilities"]
        )
        assert mathematica_module.get_version(config=engine_config)["version"] == "13.2.1"
        assert _checks(after)["skills"]["status"] == "ready"
        signals = engine._readiness_compose_signals()
        assert signals["current_hash"] == manifest_hash
        assert composes == [1]
        assert _checks(engine.readiness())["skills"]["status"] == "ready"
        assert composes == [1]

        # A staffing write, which the engine composes for.
        config = engine.get_settings()
        config["staff"][0]["effort"] = "high"
        engine.store.save_config(config)
        engine.invalidate_runtime_state("settings")
        engine.compose_skills()
        staffed_hash = engine._readiness_compose_signals()["latest_manifest_hash"]
        assert staffed_hash != manifest_hash
        assert _checks(engine.readiness())["skills"]["status"] == "ready"

        processes.turn(server)
        server.invalidate_runtime_state("settings")
        assert _checks(server.readiness())["skills"]["status"] == "ready"
        assert server._readiness_compose_signals()["current_hash"] == staffed_hash

        processes.turn(engine)
        assert _checks(engine.readiness())["skills"]["status"] == "ready"
        assert engine._readiness_compose_signals()["current_hash"] == staffed_hash
    finally:
        processes.close()

    assert processes.passes == []
    assert _stale_rows(project.paths) == []
    assert len(probe.calls) == 2
    failed = _records(project.paths, "capability_probe_failed")
    assert sorted(row["process"] for row in failed) == ["daemon", "mcp"]
    recovered = _records(project.paths, "capability_probe_recovered")
    assert sorted((row["process"], row["context"]["source"]) for row in recovered) == [
        ("daemon", "record"),
        ("mcp", "evaluation"),
    ]


# --------------------------------------------------------------------------- #
# What the compare takes for another record                                   #
# --------------------------------------------------------------------------- #


def test_a_record_of_the_same_kernel_at_another_time_is_written_over(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    store = _Store(project.store)
    capability = _capability(project, launcher, store=store)
    capability.backend._selected_route()
    _write_record(
        project,
        launcher,
        identity=dict(_PROBED_AS_RECORDED),
        version="14.0.0",
        identified_at="2000-01-01T00:00:00Z",
        source="probe",
    )

    _kernel_row(capability)

    held = project.store.get_state_value(_KEY)
    assert held["identified_at"] == _entry(capability).identified_at
    assert len(store.writes) == 1


def test_a_record_of_other_route_settings_alone_is_written_over_by_the_server(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    store = _Store(project.store)
    capability = _capability(project, launcher, store=store)
    capability.backend._selected_route()
    _write_record(
        project,
        launcher,
        identity=dict(_PROBED_AS_RECORDED),
        version="14.0.0",
        identified_at=_entry(capability).identified_at,
        source="probe",
        route_settings={**_settings(launcher), "operating_mode": "auto"},
    )

    _kernel_row(capability)

    assert project.store.get_state_value(_KEY)["route_settings"] == _settings(launcher)
    assert len(store.writes) == 1


@pytest.mark.parametrize(
    ("field", "other", "own"),
    [
        ("source", "evaluation", "probe"),
        ("launcher", ["/elsewhere/wolframscript"], None),
    ],
    ids=["source", "launcher"],
)
def test_a_record_that_differs_in_its_source_or_its_launcher_alone_is_written_over(
    project, launcher, monkeypatch: pytest.MonkeyPatch, field: str, other, own
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    store = _Store(project.store)
    capability = _capability(project, launcher, store=store)
    capability.backend._selected_route()
    fields = {
        "identity": dict(_PROBED_AS_RECORDED),
        "version": "14.0.0",
        "identified_at": _entry(capability).identified_at,
        "source": "probe",
    }
    record = _write_record(project, launcher, **fields)
    project.store.set_state_value(_KEY, {**record, field: other})

    _kernel_row(capability)

    expected = own if own is not None else [str(launcher)]
    assert project.store.get_state_value(_KEY)[field] == expected
    assert len(store.writes) == 1


def test_a_record_that_is_the_entry_s_is_read_and_not_written(
    project, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe(_PROBED))
    store = _Store(project.store)
    capability = _capability(project, launcher, store=store)
    capability.backend._selected_route()
    _write_record(
        project,
        launcher,
        identity=dict(_PROBED_AS_RECORDED),
        version="14.0.0",
        identified_at=_entry(capability).identified_at,
        source="probe",
    )

    _kernel_row(capability)

    assert store.writes == []
