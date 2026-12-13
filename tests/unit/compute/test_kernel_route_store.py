"""One store of resolved Wolfram routes per process.

The readiness row, the evaluations and the skill's version token
(``{{mathematica:version}}``) read one resolution of a route signature, kept in
the process's store with no lifetime: an entry stands while its signature
stands, and a route found among the machine's kernels while the kernels found
stand. An evaluation whose kernel reports another version, and in the engine a
later record of another version, replace its identity in place; a rebuilt
capability object forgets the routes from which no version was read, and an
explicit rescan of the host forgets them too and has every other route
identified again at its next read, the entry standing as it was where that
identification reads no version. A backend object keeps no route of its own.

Every probe here is a stand-in that counts its calls; no launcher runs.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

from openphysics import common
from openphysics.capabilities import mathematica as mathematica_module
from openphysics.capabilities.mathematica import (
    MathematicaCapability,
    MathematicaConfig,
    WolframScriptBackend,
)
from openphysics.project import ProjectPaths
from openphysics.skills.compositor import ComposeContext

_IDENTITY = {
    "raw": "14.0.0 for Linux x86 (64-bit)",
    "version_number": 14.0,
    "release_number": 0,
    "system_id": "Linux-x86-64",
    "kernel_command_path": "/stand-in/WolframKernel",
}


def _stand_in_launcher(directory: Path) -> Path:
    """A launcher file the route resolves to; it refuses to run."""
    directory.mkdir(parents=True, exist_ok=True)
    launcher = directory / "wolframscript"
    launcher.write_text("#!/bin/sh\nexit 97\n", encoding="utf-8")
    launcher.chmod(0o755)
    return launcher


def _capabilities_block(launcher: Path) -> dict:
    return {
        "mathematica": {
            "enabled": True,
            "operating_mode": "binary",
            "wolframscript_path": str(launcher),
        }
    }


class _Probe:
    """A stand-in identity probe: the identity, or ``None`` while failing."""

    def __init__(self, *, answering: bool = True) -> None:
        self.answering = answering
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, command, **kwargs):
        self.calls.append(tuple(command))
        return dict(_IDENTITY) if self.answering else None


@pytest.fixture
def project(tmp_path: Path) -> tuple[ProjectPaths, Path]:
    """A project whose Mathematica settings name a stand-in launcher."""
    import json

    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    launcher = _stand_in_launcher(tmp_path / "bin")
    (root / ".openphysics" / "config.json").write_text(
        json.dumps({"capabilities": _capabilities_block(launcher)}),
        encoding="utf-8",
    )
    return ProjectPaths(root), launcher


def _kernel_row(capability: MathematicaCapability):
    return {
        check.id: check for check in capability.host_readiness_checks()
    }["capability_mathematica_kernel"]


def _compose_context(paths: ProjectPaths) -> ComposeContext:
    return ComposeContext(
        capabilities=paths.load_config()["capabilities"], paths=paths
    )


def _an_hour_later(monkeypatch: pytest.MonkeyPatch) -> None:
    """Move the process's clocks an hour ahead: the monotonic clock, and the
    wall clock as ``time.time`` and the UTC stamps of ``utc_now`` read it."""
    hour = timedelta(hours=1)
    real_monotonic, real_time = time.monotonic, time.time
    monkeypatch.setattr(time, "monotonic", lambda: real_monotonic() + hour.total_seconds())
    monkeypatch.setattr(time, "time", lambda: real_time() + hour.total_seconds())

    class _Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + hour

    monkeypatch.setattr(common, "datetime", _Later)


def test_a_readiness_computation_and_a_compose_start_one_probe(
    project, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, _ = project
    probe = _Probe()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    capability = MathematicaCapability(paths)

    assert _kernel_row(capability).status == "ready"
    assert mathematica_module.get_version(_compose_context(paths))["version"] == "14.0.0"
    assert len(probe.calls) == 1

    # A second of each.
    assert _kernel_row(capability).status == "ready"
    assert mathematica_module.get_version(_compose_context(paths))["version"] == "14.0.0"
    assert len(probe.calls) == 1

    # An hour later.
    _an_hour_later(monkeypatch)
    assert mathematica_module.get_version(_compose_context(paths))["version"] == "14.0.0"
    assert _kernel_row(capability).status == "ready"
    assert len(probe.calls) == 1

    # A new backend object reads the same entry.
    assert WolframScriptBackend(paths)._selected_route().identity == _IDENTITY
    assert len(probe.calls) == 1


def test_a_failed_identification_is_not_probed_again_by_reads_or_time(
    project, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, _ = project
    probe = _Probe(answering=False)
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    capability = MathematicaCapability(paths)

    assert _kernel_row(capability).status == "warning"
    assert mathematica_module.get_version(_compose_context(paths)) is None
    _an_hour_later(monkeypatch)
    assert mathematica_module.get_version(_compose_context(paths)) is None
    assert _kernel_row(capability).status == "warning"
    assert WolframScriptBackend(paths)._selected_route().identity is None

    assert len(probe.calls) == 1


@pytest.mark.parametrize(
    ("answering", "probes"), [(True, 1), (False, 2)], ids=["identified", "failed"]
)
def test_a_new_capability_object_probes_again_only_where_no_version_was_read(
    project, monkeypatch: pytest.MonkeyPatch, answering: bool, probes: int
) -> None:
    paths, _ = project
    probe = _Probe(answering=answering)
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    _kernel_row(MathematicaCapability(paths))

    probe.answering = True
    rebuilt = MathematicaCapability(paths)
    assert _kernel_row(rebuilt).status == "ready"
    assert mathematica_module.get_version(_compose_context(paths))["version"] == "14.0.0"

    assert len(probe.calls) == probes


def test_a_service_readiness_read_and_its_compose_start_one_probe(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A cold service's first readiness read takes the host rows and composes
    the skills; the kernel is identified once for both."""
    from openphysics.service import BackendService

    initializer = BackendService(project_root)
    initializer.initialize_project()
    launcher = _stand_in_launcher(tmp_path / "service-bin")
    initializer.store.patch_config("capabilities", _capabilities_block(launcher))

    mathematica_module._reset_substitution_route_cache_for_tests()
    probe = _Probe()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    service = BackendService(project_root)

    readiness = service.readiness_for_ui()
    kernel = {check["id"]: check for check in readiness["checks"]}[
        "capability_mathematica_kernel"
    ]
    assert kernel["status"] == "ready"
    service.readiness_for_ui()

    assert probe.calls == [(str(launcher),)]


def test_the_store_keeps_the_route_it_was_handed_with_its_signature_time_and_how(
    project, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, _ = project
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    backend = WolframScriptBackend(paths)
    before = datetime.now(timezone.utc).replace(microsecond=0)

    route = backend._selected_route()

    signature = mathematica_module._route_inputs(backend.config).signature
    assert route.signature == signature
    entry = mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[signature]
    assert entry.route is route
    assert entry.usable_version is True
    assert entry.source == "probe"
    assert entry.identified_at.endswith("Z")
    identified_at = datetime.fromisoformat(entry.identified_at.replace("Z", "+00:00"))
    assert identified_at.utcoffset() == timedelta(0)
    assert before <= identified_at <= datetime.now(timezone.utc)


_WAIT_S = 10.0


class _HeldProbe(_Probe):
    """A stand-in probe that waits to be released, once released answers
    as ``answering`` says, or raises ``error``."""

    def __init__(self, *, answering: bool = True) -> None:
        super().__init__(answering=answering)
        self.started = threading.Event()
        self.release = threading.Event()
        self.error: BaseException | None = None

    def __call__(self, command, **kwargs):
        self.calls.append(tuple(command))
        self.started.set()
        assert self.release.wait(timeout=_WAIT_S)
        if self.error is not None:
            raise self.error
        return dict(_IDENTITY) if self.answering else None


class _JoinedEvent:
    """The flight's event, which says when a caller has begun to wait on it."""

    def __init__(self, event: threading.Event) -> None:
        self._event = event
        self.waiting = threading.Event()

    def wait(self, timeout=None) -> bool:
        self.waiting.set()
        return self._event.wait(timeout=_WAIT_S)

    def set(self) -> None:
        self._event.set()


def _watch_the_flight(signature: tuple) -> _JoinedEvent:
    with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
        flight = mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT[signature]
        joined = _JoinedEvent(flight.event)
        flight.event = joined
    return joined


def _in_thread(function, *args):
    """Run ``function`` on a thread of its own; its outcome lands in the dict."""
    outcome: dict = {}

    def run() -> None:
        try:
            outcome["value"] = function(*args)
        except BaseException as exc:  # noqa: BLE001 — handed to the test
            outcome["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, outcome


def _signature(config: MathematicaConfig) -> tuple:
    return mathematica_module._route_inputs(config).signature


@pytest.mark.parametrize("answering", [False, True], ids=["fails", "succeeds"])
def test_a_flight_in_progress_when_the_unidentified_routes_are_forgotten(
    project, monkeypatch: pytest.MonkeyPatch, answering: bool
) -> None:
    """A failure the flight finds is stored nowhere and the next read probes;
    a route with a version is kept. The flight answers its owner and a caller
    who joins it after the forgetting alike, and the test reset refuses while
    it is open."""
    paths, _ = project
    config = MathematicaConfig.from_project(paths)
    probe = _HeldProbe(answering=answering)
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    owner, owned = _in_thread(mathematica_module._resolve_substitution_route, config)
    try:
        assert probe.started.wait(timeout=_WAIT_S)
        mathematica_module.forget_unidentified_kernel_routes()
        watched = _watch_the_flight(_signature(config))
        joiner, joined = _in_thread(
            mathematica_module._resolve_substitution_route, config
        )
        assert watched.waiting.wait(timeout=_WAIT_S)
        with pytest.raises(RuntimeError, match="in flight"):
            mathematica_module._reset_substitution_route_cache_for_tests()
    finally:
        probe.release.set()
        owner.join(timeout=_WAIT_S)
    joiner.join(timeout=_WAIT_S)
    assert not owner.is_alive() and not joiner.is_alive()

    assert owned["value"] is joined["value"]
    assert (owned["value"].identity is not None) is answering
    entry = mathematica_module._SUBSTITUTION_ROUTE_COMPLETED.get(_signature(config))
    if answering:
        assert entry.route is owned["value"]
    else:
        assert entry is None
    mathematica_module._resolve_substitution_route(config)
    assert len(probe.calls) == (1 if answering else 2)


class _SettableProbe:
    """A stand-in identity probe that answers ``identity``, raises ``error``
    where one is set, and with no identity fails, recording what it met as a
    real probe does where ``records`` says so."""

    def __init__(self, identity: dict | None = _IDENTITY) -> None:
        self.identity = identity
        self.records = True
        self.error: BaseException | None = None
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, command, **kwargs):
        self.calls.append(tuple(command))
        if self.error is not None:
            raise self.error
        if self.identity is None:
            if self.records:
                mathematica_module._record_kernel_probe_failure(
                    mathematica_module._KernelProbeFailure(
                        kind="exit", command=tuple(command), exit_code=1, head="refused"
                    )
                )
            return None
        return dict(self.identity)


def _completed() -> dict:
    return mathematica_module._SUBSTITUTION_ROUTE_COMPLETED


def _probe_log_rows(paths: ProjectPaths) -> list[dict]:
    from openphysics.logging import read_log_records

    if not paths.log_path.exists():
        return []
    return [
        record
        for record in read_log_records(paths)
        if record["event"] in ("capability_probe_failed", "capability_probe_recovered")
    ]


def test_a_rescan_over_an_identified_kernel_reads_its_version_again_at_one_probe(
    project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the probe reads another version, the entry is the new
    resolution's, and the row and the token name it."""
    paths, _ = project
    probe = _SettableProbe()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    capability = MathematicaCapability(paths)
    assert _kernel_row(capability).message == "Using Wolfram kernel 14.0.0."
    signature = capability.backend._last_route_signature
    before = _completed()[signature]

    _an_hour_later(monkeypatch)
    probe.identity = _OTHER_IDENTITY
    mathematica_module.identify_kernel_routes_again()
    assert _completed()[signature].identify_again is True

    assert _kernel_row(capability).message == "Using Wolfram kernel 13.2.1."
    assert mathematica_module.get_version(_compose_context(paths))["version"] == "13.2.1"
    after = _completed()[signature]
    assert after.route is not before.route
    assert (after.source, after.version, after.identify_again) == ("probe", "13.2.1", False)
    assert after.identified_at > before.identified_at
    assert len(probe.calls) == 2


@pytest.mark.parametrize("records", [True, False], ids=["a-failure-recorded", "none-recorded"])
def test_a_rescan_whose_probe_reads_no_version_keeps_the_entry_as_it_was(
    project, monkeypatch: pytest.MonkeyPatch, records: bool
) -> None:
    """The entry stands, its place in the store's order with it, and is no
    longer marked; the row is the ready row with the version held, the held
    version never moves, and the log gains neither a failure nor a recovery.
    The next read starts no probe, and a second rescan one."""
    paths, launcher = project
    (paths.openphysics_dir / "graph.db").touch()  # a project that exists: the capability logs
    probe = _SettableProbe()
    probe.records = records
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    capability = MathematicaCapability(paths)
    block = _capabilities_block(launcher)
    assert _kernel_row(capability).message == "Using Wolfram kernel 14.0.0."
    signature = capability.backend._last_route_signature
    before = _completed()[signature]
    mathematica_module._install_route_for_tests(
        WolframScriptBackend(paths),
        mathematica_module._ResolvedWolframRoute(
            command=("/stand-in/other",),
            identity=dict(_IDENTITY),
            fallback_used=False,
            explicit=True,
        ),
        signature=("other",),
    )
    assert mathematica_module.held_kernel_version(block) == "14.0.0"

    probe.identity = None
    mathematica_module.identify_kernel_routes_again()
    assert mathematica_module.held_kernel_version(block) == "14.0.0"

    row = _kernel_row(capability)

    assert (row.status, row.message) == ("ready", "Using Wolfram kernel 14.0.0.")
    after = _completed()[signature]
    assert after.route is before.route
    assert (after.version, after.identified_at, after.source, after.identify_again) == (
        before.version,
        before.identified_at,
        before.source,
        False,
    )
    assert list(_completed()) == [signature, ("other",)]
    assert mathematica_module.held_kernel_version(block) == "14.0.0"
    assert mathematica_module.get_version(_compose_context(paths))["version"] == "14.0.0"
    assert _probe_log_rows(paths) == []
    assert len(probe.calls) == 2

    _kernel_row(capability)
    assert len(probe.calls) == 2
    mathematica_module.identify_kernel_routes_again()
    assert _kernel_row(capability).message == "Using Wolfram kernel 14.0.0."
    assert len(probe.calls) == 3


def test_a_rescan_takes_out_an_entry_without_a_version_and_marks_one_with_a_version(
    project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The entry without a version goes, and its signature resolves as a
    first use; the one with a version stays, marked, the same entry."""
    paths, _ = project
    config = MathematicaConfig.from_project(paths)
    probe = _SettableProbe(identity=None)
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    unidentified = mathematica_module._resolve_substitution_route(config)
    identified = mathematica_module._install_route_for_tests(
        WolframScriptBackend(paths),
        mathematica_module._ResolvedWolframRoute(
            command=("/stand-in/identified",),
            identity=dict(_IDENTITY),
            fallback_used=False,
            explicit=True,
        ),
        signature=("identified",),
    )

    mathematica_module.identify_kernel_routes_again()

    assert list(_completed()) == [("identified",)]
    entry = _completed()[("identified",)]
    assert entry.route is identified and entry.identify_again is True
    probe.identity = _IDENTITY
    second = mathematica_module._resolve_substitution_route(config)
    assert second is not unidentified and second.identity == _IDENTITY
    entry = _completed()[_signature(config)]
    assert (entry.route, entry.source, entry.identify_again) == (second, "probe", False)
    assert len(probe.calls) == 2


def test_a_capability_object_built_after_a_rescan_leaves_the_mark(
    project, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, _ = project
    probe = _SettableProbe()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    _kernel_row(MathematicaCapability(paths))
    mathematica_module.identify_kernel_routes_again()

    rebuilt = MathematicaCapability(paths)

    signature = _signature(MathematicaConfig.from_project(paths))
    assert _completed()[signature].identify_again is True
    assert len(probe.calls) == 1
    _kernel_row(rebuilt)
    assert len(probe.calls) == 2
    assert _completed()[signature].identify_again is False


def test_a_re_read_that_raises_leaves_the_entry_marked_and_the_next_read_resolves_again(
    project, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, _ = project
    config = MathematicaConfig.from_project(paths)
    probe = _SettableProbe()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    first = mathematica_module._resolve_substitution_route(config)
    mathematica_module.identify_kernel_routes_again()
    probe.error = RuntimeError("probe broke")

    with pytest.raises(RuntimeError, match="probe broke"):
        mathematica_module._resolve_substitution_route(config)

    entry = _completed()[_signature(config)]
    assert entry.route is first and entry.identify_again is True
    probe.error = None
    probe.identity = _OTHER_IDENTITY
    second = mathematica_module._resolve_substitution_route(config)
    assert second.identity == _OTHER_IDENTITY
    assert _completed()[_signature(config)].identify_again is False
    assert len(probe.calls) == 3


@pytest.mark.parametrize("finds", ["a version", "no version"])
def test_an_adoption_of_another_version_while_the_re_read_runs_stands(
    project, monkeypatch: pytest.MonkeyPatch, finds: str
) -> None:
    """A rescan marks the entry; while the read after it probes, an evaluation
    gives the entry another version. The resolution is stale: the adoption's
    entry stands, not marked, whatever the probe reads."""
    paths, _ = project
    config = MathematicaConfig.from_project(paths)
    probe = _HeldProbe()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    probe.release.set()
    mathematica_module._resolve_substitution_route(config)
    probe.release.clear()
    probe.started.clear()
    probe.answering = finds == "a version"
    mathematica_module.identify_kernel_routes_again()
    owner, owned = _in_thread(mathematica_module._resolve_substitution_route, config)
    try:
        assert probe.started.wait(timeout=_WAIT_S)
        adopted = mathematica_module._replace_route_identity(
            _signature(config),
            dict(_OTHER_IDENTITY),
            "13.2.1",
            source="evaluation",
            identified_at=common.utc_now(),
        )
        assert adopted is not None
    finally:
        probe.release.set()
        owner.join(timeout=_WAIT_S)
    assert not owner.is_alive()

    entry = _completed()[_signature(config)]
    assert (entry.route, entry.version, entry.source, entry.identify_again) == (
        adopted,
        "13.2.1",
        "evaluation",
        False,
    )
    calls = len(probe.calls)
    mathematica_module._resolve_substitution_route(config)
    assert len(probe.calls) == calls


@pytest.mark.parametrize("answering", [False, True], ids=["fails", "succeeds"])
def test_a_resolution_in_progress_at_a_rescan_is_stale(
    project, monkeypatch: pytest.MonkeyPatch, answering: bool
) -> None:
    """A first resolution, whose signature has no entry for the rescan to
    keep: a failure it finds is stored nowhere and the next read probes; a
    route with a version is kept."""
    paths, _ = project
    config = MathematicaConfig.from_project(paths)
    probe = _HeldProbe(answering=answering)
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    owner, owned = _in_thread(mathematica_module._resolve_substitution_route, config)
    try:
        assert probe.started.wait(timeout=_WAIT_S)
        mathematica_module.identify_kernel_routes_again()
        with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
            flight = mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT[_signature(config)]
        assert flight.stale is True
    finally:
        probe.release.set()
        owner.join(timeout=_WAIT_S)
    assert not owner.is_alive()

    entry = mathematica_module._SUBSTITUTION_ROUTE_COMPLETED.get(_signature(config))
    if answering:
        assert entry.route is owned["value"]
    else:
        assert entry is None
    mathematica_module._resolve_substitution_route(config)
    assert len(probe.calls) == (1 if answering else 2)


def test_a_stale_flight_that_raises_leaves_the_entry_stored_after_it_began(
    project, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, _ = project
    config = MathematicaConfig.from_project(paths)
    probe = _HeldProbe()
    probe.error = RuntimeError("probe broke")
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    owner, owned = _in_thread(mathematica_module._resolve_substitution_route, config)
    try:
        assert probe.started.wait(timeout=_WAIT_S)
        mathematica_module.forget_unidentified_kernel_routes()
        stored = mathematica_module._install_route_for_tests(
            WolframScriptBackend(paths),
            mathematica_module._ResolvedWolframRoute(
                command=("/stand-in/wolframscript",),
                identity=dict(_IDENTITY),
                fallback_used=False,
                explicit=True,
            ),
            signature=_signature(config),
        )
    finally:
        probe.release.set()
        owner.join(timeout=_WAIT_S)
    assert not owner.is_alive()

    assert str(owned["error"]) == "probe broke"
    entry = mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[_signature(config)]
    assert entry.route is stored


def test_the_forgetting_keeps_a_route_with_a_version_and_never_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each entry's answer is the one taken when it was stored: an identity the
    version reader would raise on is not read again."""
    backend = WolframScriptBackend(ProjectPaths(Path("/stand-in/project")))
    readable = mathematica_module._install_route_for_tests(
        backend,
        mathematica_module._ResolvedWolframRoute(
            command=("/stand-in/a",), identity=dict(_IDENTITY),
            fallback_used=False, explicit=True,
        ),
        signature=("readable",),
    )
    mathematica_module._install_route_for_tests(
        backend,
        mathematica_module._ResolvedWolframRoute(
            command=("/stand-in/b",), identity=None,
            fallback_used=False, explicit=True,
        ),
        signature=("unidentified",),
    )

    def raising(identity):
        raise KeyError("raw")

    monkeypatch.setattr(mathematica_module, "_kernel_version_from_identity", raising)
    mathematica_module.forget_unidentified_kernel_routes()

    completed = mathematica_module._SUBSTITUTION_ROUTE_COMPLETED
    assert list(completed) == [("readable",)]
    assert completed[("readable",)].route is readable


_OTHER_IDENTITY = {
    **_IDENTITY,
    "raw": "13.2.1 for Linux x86 (64-bit)",
    "version_number": 13.2,
    "release_number": 1,
}


class _ProbeByCommand:
    """A stand-in identity probe that answers the commands in ``answering``,
    fails every other, and waits to be released on a command it holds."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.answering: set[tuple[str, ...]] = set()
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
        return dict(_IDENTITY) if command in self.answering else None


class _HeldTopology:
    """The read of the machine's kernels, which waits to be released once
    ``held`` is set."""

    def __init__(self, read) -> None:
        self._read = read
        self.held = False
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self):
        if self.held:
            self.started.set()
            assert self.release.wait(timeout=_WAIT_S)
        return self._read()


@pytest.fixture
def auto_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """An unpinned ``auto`` route: a stand-in launcher where the process looks
    for one, and two stand-in kernels, of which the machine shows the first
    until the test moves it to the second."""
    launcher = _stand_in_launcher(tmp_path / "auto-bin")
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
        mathematica_module,
        "discover_wolfram_kernel_candidates",
        lambda **kwargs: list(shown),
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
    config = MathematicaConfig(operating_mode="auto")

    def move_the_kernels() -> None:
        shown[:] = [kernels[1]]

    return SimpleNamespace(
        config=config,
        signature=_signature(config),
        launcher=(str(launcher),),
        local=[(str(launcher), "-local", str(kernel.path)) for kernel in kernels],
        move_the_kernels=move_the_kernels,
    )


def test_a_forgetting_while_a_failed_route_is_resolved_again_for_moved_kernels(
    auto_host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The entry is a failure found among the machine's kernels; they move, and
    a read resolves the signature again. A forgetting while it does takes the
    entry out, so the resolution is stale: the failure it finds is stored
    nowhere, and the next read probes."""
    probe = _ProbeByCommand()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    config = auto_host.config
    first = mathematica_module._resolve_substitution_route(config)
    assert first.identity is None and first.candidate_topology is not None

    auto_host.move_the_kernels()
    probe.hold(auto_host.launcher)
    owner, owned = _in_thread(mathematica_module._resolve_substitution_route, config)
    try:
        assert probe.started[auto_host.launcher].wait(timeout=_WAIT_S)
        mathematica_module.forget_unidentified_kernel_routes()
    finally:
        probe.released[auto_host.launcher].set()
        owner.join(timeout=_WAIT_S)
    assert not owner.is_alive()

    assert owned["value"].identity is None
    assert auto_host.signature not in mathematica_module._SUBSTITUTION_ROUTE_COMPLETED
    mathematica_module._resolve_substitution_route(config)
    assert probe.calls == [
        auto_host.launcher,
        auto_host.local[0],
        auto_host.launcher,
        auto_host.local[1],
        auto_host.launcher,
        auto_host.local[1],
    ]


def test_a_forgetting_while_a_failed_route_is_revalidated_leaves_it_no_entry(
    auto_host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kernels stand, so the read that revalidates the failed entry answers
    the route the entry holds. A forgetting while it reads the kernels takes the
    entry out, and the resolution puts nothing back: the next read probes."""
    probe = _ProbeByCommand()
    topology = _HeldTopology(mathematica_module._candidate_topology)
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    monkeypatch.setattr(mathematica_module, "_candidate_topology", topology)
    config = auto_host.config
    first = mathematica_module._resolve_substitution_route(config)
    assert first.identity is None and first.candidate_topology is not None

    topology.held = True
    owner, owned = _in_thread(mathematica_module._resolve_substitution_route, config)
    try:
        assert topology.started.wait(timeout=_WAIT_S)
        mathematica_module.forget_unidentified_kernel_routes()
    finally:
        topology.release.set()
        owner.join(timeout=_WAIT_S)
    assert not owner.is_alive()

    assert owned["value"] is first
    assert auto_host.signature not in mathematica_module._SUBSTITUTION_ROUTE_COMPLETED
    mathematica_module._resolve_substitution_route(config)
    assert probe.calls == [auto_host.launcher, auto_host.local[0]] * 2


@pytest.mark.parametrize("finds", ["a version", "a failure"])
def test_a_forgetting_leaves_a_resolution_of_an_entry_it_keeps_as_it_was(
    auto_host, monkeypatch: pytest.MonkeyPatch, finds: str
) -> None:
    """The entry is a kernel with a version found among the machine's; they
    move, and a read resolves the signature again. The forgetting keeps the
    entry, so the resolution is no stale one, and what it finds replaces the
    entry, a failure among them."""
    probe = _ProbeByCommand()
    probe.answering = {auto_host.local[0]}
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    config = auto_host.config
    first = mathematica_module._resolve_substitution_route(config)
    assert first.identity is not None and first.fallback_used

    auto_host.move_the_kernels()
    probe.answering = {auto_host.local[1]} if finds == "a version" else set()
    probe.hold(auto_host.launcher)
    owner, owned = _in_thread(mathematica_module._resolve_substitution_route, config)
    try:
        assert probe.started[auto_host.launcher].wait(timeout=_WAIT_S)
        with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
            flight = mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT[
                auto_host.signature
            ]
        mathematica_module.forget_unidentified_kernel_routes()
        assert flight.stale is False
        assert (
            mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[auto_host.signature].route
            is first
        )
    finally:
        probe.released[auto_host.launcher].set()
        owner.join(timeout=_WAIT_S)
    assert not owner.is_alive()

    entry = mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[auto_host.signature]
    assert entry.route is owned["value"]
    assert entry.usable_version is (finds == "a version")


@pytest.mark.parametrize("finds", ["a version", "a failure"])
def test_a_rescan_while_an_entry_with_a_version_is_resolved_again(
    auto_host, monkeypatch: pytest.MonkeyPatch, finds: str
) -> None:
    """The entry is a kernel with a version found among the machine's; they
    move, and a read resolves the signature again. A rescan while it does
    marks the entry and leaves the resolution as it is, at its one run of
    probes: a version it finds is stored, not marked; where it finds none the
    entry stands, no longer marked, and answers."""
    probe = _ProbeByCommand()
    probe.answering = {auto_host.local[0]}
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    config = auto_host.config
    first = mathematica_module._resolve_substitution_route(config)
    assert first.identity is not None and first.fallback_used

    auto_host.move_the_kernels()
    probe.answering = {auto_host.local[1]} if finds == "a version" else set()
    probe.hold(auto_host.launcher)
    owner, owned = _in_thread(mathematica_module._resolve_substitution_route, config)
    try:
        assert probe.started[auto_host.launcher].wait(timeout=_WAIT_S)
        with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
            flight = mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT[
                auto_host.signature
            ]
        mathematica_module.identify_kernel_routes_again()
        assert flight.stale is False
        marked = _completed()[auto_host.signature]
        assert marked.route is first and marked.identify_again is True
    finally:
        probe.released[auto_host.launcher].set()
        owner.join(timeout=_WAIT_S)
    assert not owner.is_alive()

    entry = _completed()[auto_host.signature]
    assert entry.identify_again is False
    if finds == "a version":
        assert entry.route is owned["value"] and entry.usable_version is True
        assert probe.calls == [
            auto_host.launcher,
            auto_host.local[0],
            auto_host.launcher,
            auto_host.local[1],
        ]
        mathematica_module._resolve_substitution_route(config)
        assert len(probe.calls) == 4
    else:
        assert owned["value"] is first
        assert entry.route is first and entry.version == marked.version
        assert entry.identified_at == marked.identified_at
        assert probe.calls == [
            auto_host.launcher,
            auto_host.local[0],
            auto_host.launcher,
            auto_host.local[1],
        ]


def test_a_route_found_among_the_machine_s_kernels_is_resolved_again_where_they_stand(
    auto_host, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = _ProbeByCommand()
    probe.answering = {auto_host.local[0]}
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    config = auto_host.config
    first = mathematica_module._resolve_substitution_route(config)
    assert first.identity is not None and first.fallback_used

    mathematica_module.identify_kernel_routes_again()
    second = mathematica_module._resolve_substitution_route(config)

    assert second is not first and second.identity == _IDENTITY
    entry = _completed()[auto_host.signature]
    assert entry.route is second and entry.identify_again is False
    assert probe.calls == [auto_host.launcher, auto_host.local[0]] * 2


@pytest.mark.parametrize("meanwhile", ["with a version", "without one"])
def test_a_stale_resolution_that_reads_a_version_leaves_an_entry_that_holds_one(
    project, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    """A forgetting marks a first resolution stale, and an entry is stored for
    its signature before the resolution ends with a version: an entry with a
    version stays, and one without is replaced by the route found."""
    paths, launcher = project
    config = MathematicaConfig.from_project(paths)
    probe = _HeldProbe()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    owner, owned = _in_thread(mathematica_module._resolve_substitution_route, config)
    try:
        assert probe.started.wait(timeout=_WAIT_S)
        mathematica_module.forget_unidentified_kernel_routes()
        stored = mathematica_module._install_route_for_tests(
            WolframScriptBackend(paths),
            mathematica_module._ResolvedWolframRoute(
                command=(str(launcher),),
                identity=dict(_OTHER_IDENTITY) if meanwhile == "with a version" else None,
                fallback_used=False,
                explicit=True,
            ),
            signature=_signature(config),
        )
    finally:
        probe.release.set()
        owner.join(timeout=_WAIT_S)
    assert not owner.is_alive()

    assert owned["value"].identity == _IDENTITY
    entry = mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[_signature(config)]
    assert entry.usable_version is True
    assert entry.route is (stored if meanwhile == "with a version" else owned["value"])


def _peeks(backend: WolframScriptBackend) -> tuple:
    return (
        backend._kernel_identity(),
        backend._command_tail(),
        backend._license_route_key(),
    )


def test_a_read_that_starts_no_kernel_does_not_wait_for_a_resolution(
    project, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, launcher = project
    backend = WolframScriptBackend(paths)
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    backend._selected_route()
    probe = _HeldProbe()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    # The launcher's path moves, so the next resolution probes.
    moved = _stand_in_launcher(launcher.parent.parent / "moved")
    config = MathematicaConfig(operating_mode="binary", wolframscript_path=str(moved))
    backend._config_override = config
    resolver, _ = _in_thread(backend._selected_route)
    try:
        assert probe.started.wait(timeout=_WAIT_S)
        reader, read = _in_thread(_peeks, backend)
        reader.join(timeout=2.0)
        assert not reader.is_alive()
    finally:
        probe.release.set()
        resolver.join(timeout=_WAIT_S)
    assert not resolver.is_alive()

    kernel, route_display = read["value"][0]
    assert kernel == "Wolfram 14.0.0"
    assert read["value"][1:] == ([], (str(launcher),))


def test_a_read_that_starts_no_kernel_does_not_raise_where_no_route_resolves(
    project, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, _ = project
    backend = WolframScriptBackend(paths)
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    backend._selected_route()

    def unresolvable(config):
        raise RuntimeError("the route's settings cannot be read")

    monkeypatch.setattr(mathematica_module, "_route_inputs", unresolvable)

    kernel, _ = backend._kernel_identity()
    assert kernel == "Wolfram 14.0.0"
    assert backend._command_tail() == []
    assert backend._license_route_key() is not None
    assert _peeks(WolframScriptBackend(paths)) == ((None, None), [], None)


def test_a_route_resolved_outside_a_call_changes_no_later_read(
    project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``resolve_executable`` leaves the route it resolved in the caller's
    context; outside a call no read takes it from there."""
    paths, launcher = project
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    backend = WolframScriptBackend(paths)
    backend._selected_route()
    other = WolframScriptBackend(
        ProjectPaths(tmp_path / "other"),
        MathematicaConfig(
            operating_mode="script",
            wolframscript_command=[str(launcher), "remote-host", "--kernel"],
        ),
    )

    assert other.resolve_executable() == str(launcher)

    assert _peeks(backend) == (
        ("Wolfram 14.0.0", "wolframscript, binary mode"),
        [],
        (str(launcher),),
    )


def test_a_route_no_probe_of_which_succeeded_names_its_launcher(
    auto_host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unpinned ``auto`` route whose launcher and kernels all fail their
    probe keeps the launcher's route, with its signature; outside a call the
    kernel line and the licence verdict's route name the launcher."""
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _ProbeByCommand())
    backend = WolframScriptBackend(
        ProjectPaths(Path("/stand-in/project")), auto_host.config
    )

    route = backend._selected_route()

    assert route.command == auto_host.launcher
    assert route.identity is None and route.candidate_topology is not None
    assert route.signature == auto_host.signature
    assert _peeks(backend) == (
        ("Wolfram", "wolframscript, auto mode"),
        [],
        auto_host.launcher,
    )
    assert (
        backend._new_verdict(status="license_error", detail=None).route_key
        == auto_host.launcher
    )


def test_a_launcher_that_stops_resolving_leaves_the_backend_no_route(
    project, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, launcher = project
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", _Probe())
    backend = WolframScriptBackend(paths)
    assert backend._selected_route() is not None
    assert _peeks(backend)[2] == (str(launcher),)

    launcher.unlink()

    assert backend._selected_route() is None
    assert _peeks(backend) == ((None, None), [], None)


def test_an_entry_evicted_at_the_bound_is_resolved_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolutions: list[tuple] = []
    monkeypatch.setattr(
        mathematica_module,
        "_route_inputs",
        lambda config: mathematica_module._WolframRouteInputs(
            launcher_command=("/stand-in/wolframscript",),
            signature=(config.wolframscript_path,),
            explicit=True,
        ),
    )

    def resolve(config, *, inputs):
        resolutions.append(inputs.signature)
        return mathematica_module._ResolvedWolframRoute(
            command=("/stand-in/wolframscript",),
            identity=dict(_IDENTITY),
            fallback_used=False,
            explicit=True,
            signature=inputs.signature,
        )

    monkeypatch.setattr(mathematica_module, "_resolve_wolfram_route", resolve)
    bound = mathematica_module._SUBSTITUTION_ROUTE_CACHE_MAX
    configs = [
        MathematicaConfig(wolframscript_path=str(index)) for index in range(bound + 1)
    ]
    for config in configs:
        mathematica_module._resolve_substitution_route(config)
    assert len(mathematica_module._SUBSTITUTION_ROUTE_COMPLETED) == bound
    assert ("0",) not in mathematica_module._SUBSTITUTION_ROUTE_COMPLETED

    mathematica_module._resolve_substitution_route(configs[0])

    assert resolutions.count(("0",)) == 2
    assert len(resolutions) == bound + 2


def test_a_caller_that_joins_a_re_read_that_reads_none_is_answered_with_the_entry_s_route(
    project, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, _ = project
    config = MathematicaConfig.from_project(paths)
    probe = _HeldProbe()
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    probe.release.set()
    first = mathematica_module._resolve_substitution_route(config)
    probe.release.clear()
    probe.started.clear()
    probe.answering = False
    mathematica_module.identify_kernel_routes_again()
    owner, owned = _in_thread(mathematica_module._resolve_substitution_route, config)
    try:
        assert probe.started.wait(timeout=_WAIT_S)
        watched = _watch_the_flight(_signature(config))
        joiner, joined = _in_thread(mathematica_module._resolve_substitution_route, config)
        assert watched.waiting.wait(timeout=_WAIT_S)
    finally:
        probe.release.set()
        owner.join(timeout=_WAIT_S)
    joiner.join(timeout=_WAIT_S)
    assert not owner.is_alive() and not joiner.is_alive()

    assert owned["value"] is first
    assert joined["value"] is first


def test_a_read_of_unmoved_kernels_in_progress_at_a_rescan_leaves_the_mark(
    auto_host, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = _ProbeByCommand()
    probe.answering = {auto_host.local[0]}
    topology = _HeldTopology(mathematica_module._candidate_topology)
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    monkeypatch.setattr(mathematica_module, "_candidate_topology", topology)
    config = auto_host.config
    first = mathematica_module._resolve_substitution_route(config)
    assert first.identity is not None and first.fallback_used
    topology.held = True
    owner, owned = _in_thread(mathematica_module._resolve_substitution_route, config)
    try:
        assert topology.started.wait(timeout=_WAIT_S)
        mathematica_module.identify_kernel_routes_again()
    finally:
        topology.release.set()
        owner.join(timeout=_WAIT_S)
    assert not owner.is_alive()

    assert owned["value"] is first
    entry = _completed()[auto_host.signature]
    assert entry.route is first and entry.identify_again is True
    calls = len(probe.calls)
    topology.held = False
    second = mathematica_module._resolve_substitution_route(config)
    assert second is not first and len(probe.calls) == calls + 2
    assert _completed()[auto_host.signature].identify_again is False


def test_a_read_that_starts_no_kernel_takes_a_marked_entry_as_it_is(
    project, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, _ = project
    config = MathematicaConfig.from_project(paths)
    probe = _Probe(answering=False)
    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    mathematica_module._resolve_substitution_route(config)
    adopted = mathematica_module._replace_route_identity(
        _signature(config),
        dict(_IDENTITY),
        "14.0.0",
        source="evaluation",
        identified_at=common.utc_now(),
    )
    backend = WolframScriptBackend(paths)
    backend._last_route_signature = _signature(config)
    mathematica_module.identify_kernel_routes_again()
    assert _completed()[_signature(config)].identify_again is True

    assert backend._stored_route() is adopted
    assert backend._kernel_identity()[0] == "Wolfram 14.0.0"
    assert mathematica_module._route_identity_source(adopted) == "evaluation"
    assert len(probe.calls) == 1
