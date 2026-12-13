"""Deterministic service-level host snapshot/report cache invariants."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from openphysics.capabilities.base import (
    CapabilityDefinition,
    CapabilityRegistry,
    PackagePresence,
)
from openphysics.common import ReadyCheck
from openphysics.service import (
    _READINESS_CACHE_TTL_SECONDS,
    BackendService,
    _CompletedHostReport,
    _HostReportFlight,
)


def _snapshot(tag: int = 1) -> dict[str, Any]:
    return {"tag": tag, "capabilities": {}, "availability": {}}


def _readiness(tag: int) -> dict[str, Any]:
    return {
        "project_root": "/project",
        "provider": "test",
        "overall_status": "ready",
        "checks": [{"id": "project", "status": "ready", "tag": tag}],
        "setup_actions": [],
    }


def _probe_snapshot(*, error: bool) -> dict[str, Any]:
    return {
        "capabilities": {
            "broken": {
                "readiness_checks": (
                    []
                    if error
                    else [
                        ReadyCheck(
                            id="capability_broken",
                            label="Broken",
                            status="ready",
                            message="recovered",
                        )
                    ]
                ),
                "available": True,
                "unavailable_reason": "",
                "error": (
                    {"exception_type": "RuntimeError", "exception": "probe failed"}
                    if error
                    else None
                ),
            },
            # A capability standing beside the broken one, so the assertions can
            # tell "this row degraded" from "the report collapsed".
            "intact": {
                "readiness_checks": [
                    ReadyCheck(
                        id="capability_intact",
                        label="Intact",
                        status="ready",
                        message="fine",
                    )
                ],
                "available": True,
                "unavailable_reason": "",
                "error": None,
            },
        },
        "availability": {
            "broken": {
                "available": True,
                "venv_available": False,
                "is_child": False,
                "parent_id": None,
            },
            "intact": {
                "available": True,
                "venv_available": False,
                "is_child": False,
                "parent_id": None,
            },
        },
    }


def _bare_service(tmp_path: Path) -> BackendService:
    root = tmp_path / "project"
    root.mkdir()
    return BackendService(root)


def test_old_readiness_completion_cannot_overwrite_newer_agent_mirror(
    tmp_path: Path,
) -> None:
    service = _bare_service(tmp_path)
    old_cache_publication_entered = threading.Event()
    release_old_cache_publication = threading.Event()

    class _DelayOldPublicationLock:
        def __init__(self) -> None:
            self._lock = threading.Lock()

        def __enter__(self) -> None:
            if threading.current_thread().name == "old-readiness-owner":
                old_cache_publication_entered.set()
                assert release_old_cache_publication.wait(timeout=10)
            self._lock.acquire()

        def __exit__(self, *args: Any) -> None:
            del args
            self._lock.release()

    service._readiness_cache_lock = _DelayOldPublicationLock()  # type: ignore[assignment]
    with service._host_reports_lock:
        host_epoch = service._host_snapshot_state.epoch
        service._host_snapshot_state.completed = _CompletedHostReport(
            epoch=host_epoch,
            completed_at=time.monotonic(),
            value=_snapshot(1),
            host_epoch=host_epoch,
        )
        old_epoch = service._readiness_report_state.epoch
        old_flight = _HostReportFlight(old_epoch, threading.Event())
        service._readiness_report_state.flight = old_flight

    old_owner = threading.Thread(
        target=lambda: service._finish_host_report_flight(
            "readiness",
            old_flight,
            value=_readiness(1),
            host_epoch=host_epoch,
        ),
        name="old-readiness-owner",
    )
    old_owner.start()
    assert old_cache_publication_entered.wait(timeout=10)

    # Correct code still owns the host-report lock while the old mirror is
    # delayed. The alternate branch deterministically recreates the former bug:
    # N+1 publishes first, then delayed N overwrites it after release.
    host_lock_was_free = service._host_reports_lock.acquire(blocking=False)
    if host_lock_was_free:
        service._host_reports_lock.release()
        new_epoch = service.invalidate_readiness_report()
        new_flight = _HostReportFlight(new_epoch, threading.Event())
        with service._host_reports_lock:
            service._readiness_report_state.flight = new_flight
        service._finish_host_report_flight(
            "readiness",
            new_flight,
            value=_readiness(2),
            host_epoch=host_epoch,
        )
        release_old_cache_publication.set()
        old_owner.join(timeout=10)
    else:
        release_old_cache_publication.set()
        old_owner.join(timeout=10)
        new_epoch = service.invalidate_readiness_report()
        new_flight = _HostReportFlight(new_epoch, threading.Event())
        with service._host_reports_lock:
            service._readiness_report_state.flight = new_flight
        service._finish_host_report_flight(
            "readiness",
            new_flight,
            value=_readiness(2),
            host_epoch=host_epoch,
        )

    assert not old_owner.is_alive()
    assert host_lock_was_free is False
    assert service._readiness_cache_epoch == new_epoch
    assert service._readiness_cache is not None
    assert service._readiness_cache["checks"][0]["tag"] == 2


def test_repeated_compose_state_reads_share_snapshot_without_advancing_epochs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _bare_service(tmp_path)
    owners = 0
    settings = {"provider": "claude_code", "staff": [], "capabilities": {}}
    monkeypatch.setattr(service, "get_settings", lambda: settings)

    def build_snapshot() -> dict[str, Any]:
        nonlocal owners
        owners += 1
        return _snapshot(owners)

    monkeypatch.setattr(service, "_capability_host_snapshot_uncached", build_snapshot)
    before = (service.readiness_epoch(), service.capabilities_epoch())

    service.compose_state_snapshot()
    service.compose_state_snapshot()

    assert owners == 1
    assert (service.readiness_epoch(), service.capabilities_epoch()) == before


def test_repeated_skill_diagnostics_share_snapshot_without_advancing_epochs(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.invalidate_host_topology()
    owners = 0

    def build_snapshot() -> dict[str, Any]:
        nonlocal owners
        owners += 1
        return _snapshot(owners)

    monkeypatch.setattr(service, "_capability_host_snapshot_uncached", build_snapshot)
    before = (service.readiness_epoch(), service.capabilities_epoch())

    service.get_skill_diagnostics()
    service.get_skill_diagnostics()

    assert owners == 1
    assert (service.readiness_epoch(), service.capabilities_epoch()) == before


def test_skill_diagnostics_injects_one_snapshot_across_current_and_fixtures(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    # Init takes one real snapshot; drop it so the counted builder below is the
    # owner every read joins.
    service.invalidate_host_topology()
    owners = 0
    observed_snapshot_tags: list[int] = []

    def build_snapshot() -> dict[str, Any]:
        nonlocal owners
        owners += 1
        return _snapshot(owners)

    monkeypatch.setattr(service, "_capability_host_snapshot_uncached", build_snapshot)
    original_compose_state = service.compose_state_snapshot

    def compose_state(
        *,
        settings: dict[str, Any] | None = None,
        _host_snapshot: dict[str, Any] | None = None,
        provider: Any = None,
    ) -> Any:
        assert _host_snapshot is not None
        observed_snapshot_tags.append(_host_snapshot["tag"])
        return original_compose_state(
            settings=settings,
            _host_snapshot=_host_snapshot,
            provider=provider,
        )

    monkeypatch.setattr(service, "compose_state_snapshot", compose_state)
    original_fixtures = service._skill_diagnostic_fixture_matrix

    def fixtures(
        settings: dict[str, Any],
        provider_capabilities: Any,
        *,
        _host_snapshot: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        # This lands exactly between the current-project composition and the
        # fixture half. The endpoint-owned immutable snapshot must cross it.
        service.invalidate_host_topology()
        return original_fixtures(
            settings,
            provider_capabilities,
            _host_snapshot=_host_snapshot,
        )

    monkeypatch.setattr(service, "_skill_diagnostic_fixture_matrix", fixtures)

    diagnostics = service.get_skill_diagnostics(include_fixture_matrix=True)

    assert diagnostics["current"]["bundles"]
    assert diagnostics["fixture_matrix"]
    assert owners == 1
    assert observed_snapshot_tags == [1, 1]


@pytest.mark.parametrize("kind", ["readiness", "capabilities"])
def test_simultaneous_cold_ui_calls_have_one_outer_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    service = _bare_service(tmp_path)
    host_owners = 0
    outer_owners = 0
    entered = threading.Event()
    release = threading.Event()
    start = threading.Barrier(9)
    count_lock = threading.Lock()

    def build_snapshot() -> dict[str, Any]:
        nonlocal host_owners
        with count_lock:
            host_owners += 1
        return _snapshot()

    def assemble(_host: object) -> Any:
        nonlocal outer_owners
        with count_lock:
            outer_owners += 1
            tag = outer_owners
        entered.set()
        assert release.wait(timeout=10)
        return _readiness(tag) if kind == "readiness" else [{"tag": tag}]

    monkeypatch.setattr(service, "_capability_host_snapshot_uncached", build_snapshot)
    if kind == "readiness":
        monkeypatch.setattr(service, "_readiness_uncached", assemble)
        call = service.readiness_for_ui
    else:
        monkeypatch.setattr(service, "_capabilities_report_uncached", assemble)
        call = service.capabilities_for_ui

    def worker() -> Any:
        start.wait(timeout=10)
        return call()

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(worker) for _ in range(8)]
        start.wait(timeout=10)
        assert entered.wait(timeout=10)
        release.set()
        results = [future.result(timeout=10) for future in futures]

    assert host_owners == 1
    assert outer_owners == 1
    assert all(result == results[0] for result in results)
    # Owner, waiters and cache hits receive independent copies.
    if kind == "readiness":
        results[0]["checks"].clear()
        assert call()["checks"]
    else:
        results[0].clear()
        assert call() == [{"tag": 1}]


def test_readiness_then_capabilities_probe_each_plugin_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _bare_service(tmp_path)
    probes: dict[str, int] = {"python": 0, "latex": 0}
    child_probes = {"system": 0, "venv": 0}

    class _Capability:
        def __init__(self, capability_id: str) -> None:
            self.definition = CapabilityDefinition(
                capability_id=capability_id,
                display_name=capability_id.title(),
                description=f"{capability_id} test capability",
                tool_surface=(),
                instruction_blocks=(),
            )

        @property
        def capability_id(self) -> str:
            return self.definition.capability_id

        @property
        def display_name(self) -> str:
            return self.definition.display_name

        def enabled(self) -> bool:
            return True

        def host_readiness_checks(self) -> list[ReadyCheck]:
            probes[self.capability_id] += 1
            return [
                ReadyCheck(
                    id=f"capability_{self.capability_id}",
                    label=self.display_name,
                    status="ready",
                    message="ready",
                )
            ]

        def resolve_venv_interpreter(self) -> str | None:
            return (
                "/project/.venv/bin/python" if self.capability_id == "python" else None
            )

        def package_present(self, package: str) -> PackagePresence:
            assert package == "sympy"
            child_probes["system"] += 1
            return PackagePresence.PRESENT

        def venv_package_present(self, package: str) -> PackagePresence:
            assert package == "sympy"
            child_probes["venv"] += 1
            return PackagePresence.PRESENT

    registry = CapabilityRegistry()
    registry.register(_Capability("python"))  # type: ignore[arg-type]
    registry.register(_Capability("latex"))  # type: ignore[arg-type]
    service._capabilities = registry
    monkeypatch.setattr(
        service,
        "_composed_children_info",
        lambda: {"sympy": {"parent_id": "python", "package_name": "sympy"}},
    )
    monkeypatch.setattr(service, "_running_server_tool_ids", lambda: frozenset())

    settings = {
        "capabilities": {
            "python": {"enabled": True},
            "latex": {"enabled": True},
            "sympy": {"enabled": True},
        }
    }

    def children(host_snapshot: object) -> dict[str, list[dict[str, Any]]]:
        service._capability_availability(settings, host_snapshot)  # type: ignore[arg-type]
        return {}

    def readiness(host_snapshot: object) -> dict[str, Any]:
        service._derive_capability_active(  # type: ignore[arg-type]
            settings, _host_snapshot=host_snapshot
        )
        checks = service._capability_readiness_checks(host_snapshot)  # type: ignore[arg-type]
        service._mcp_tool_list_readiness_checks(host_snapshot)  # type: ignore[arg-type]
        return {
            **_readiness(1),
            "checks": [
                {
                    "id": check.id,
                    "label": check.label,
                    "status": check.status,
                    "message": check.message,
                }
                for check in checks
            ],
        }

    monkeypatch.setattr(service, "_capability_children_report", children)
    monkeypatch.setattr(service, "_readiness_uncached", readiness)

    service.readiness_for_ui()
    report = service.capabilities_for_ui()

    assert probes == {"python": 1, "latex": 1}
    assert child_probes == {"system": 1, "venv": 1}
    assert [row["capability_id"] for row in report] == ["python", "latex"]


def test_completion_ttl_expires_snapshot_and_both_outers_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _bare_service(tmp_path)
    now = [100.0]
    owners = {"host": 0, "readiness": 0, "capabilities": 0}

    monkeypatch.setattr("openphysics.service.time.monotonic", lambda: now[0])

    def build_snapshot() -> dict[str, Any]:
        owners["host"] += 1
        return _snapshot(owners["host"])

    def readiness(host: dict[str, Any]) -> dict[str, Any]:
        owners["readiness"] += 1
        return _readiness(host["tag"])

    def capabilities(host: dict[str, Any]) -> list[dict[str, int]]:
        owners["capabilities"] += 1
        return [{"tag": host["tag"]}]

    monkeypatch.setattr(service, "_capability_host_snapshot_uncached", build_snapshot)
    monkeypatch.setattr(service, "_readiness_uncached", readiness)
    monkeypatch.setattr(service, "_capabilities_report_uncached", capabilities)

    assert service.readiness_for_ui()["checks"][0]["tag"] == 1
    assert service.capabilities_for_ui() == [{"tag": 1}]
    now[0] += _READINESS_CACHE_TTL_SECONDS - 1
    service.readiness_for_ui()
    service.capabilities_for_ui()
    assert owners == {"host": 1, "readiness": 1, "capabilities": 1}

    # The hit one second short of the TTL did not extend completion age. One
    # caller advances the shared epoch; the second outer reuses that one newly
    # completed snapshot.
    now[0] += 2
    assert service.readiness_for_ui()["checks"][0]["tag"] == 2
    assert service.capabilities_for_ui() == [{"tag": 2}]
    assert owners == {"host": 2, "readiness": 2, "capabilities": 2}


def test_host_report_for_ui_reports_which_serves_cost_a_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The HTTP surface logs a poll answered from the envelope differently from
    one that ran the probes, and only this layer can tell them apart."""
    service = _bare_service(tmp_path)
    now = [100.0]
    owners = {"host": 0, "readiness": 0}

    monkeypatch.setattr("openphysics.service.time.monotonic", lambda: now[0])

    def build_snapshot() -> dict[str, Any]:
        owners["host"] += 1
        return _snapshot(owners["host"])

    def readiness(host: dict[str, Any]) -> dict[str, Any]:
        owners["readiness"] += 1
        return _readiness(host["tag"])

    monkeypatch.setattr(service, "_capability_host_snapshot_uncached", build_snapshot)
    monkeypatch.setattr(service, "_readiness_uncached", readiness)

    assert service.host_report_for_ui("readiness")[1] is False
    assert service.host_report_for_ui("readiness")[1] is True
    assert owners == {"host": 1, "readiness": 1}

    now[0] += _READINESS_CACHE_TTL_SECONDS
    value, from_cache = service.host_report_for_ui("readiness")
    assert from_cache is False
    assert value["checks"][0]["tag"] == 2


def test_invalidation_during_readiness_flight_keeps_one_latest_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _bare_service(tmp_path)
    monkeypatch.setattr(
        service, "_capability_host_snapshot_uncached", lambda: _snapshot()
    )
    entered = threading.Event()
    release = threading.Event()
    rerun_done = threading.Event()
    lock = threading.Lock()
    owners = 0
    active = 0
    max_active = 0

    def assemble(_host: object) -> dict[str, Any]:
        nonlocal owners, active, max_active
        with lock:
            owners += 1
            tag = owners
            active += 1
            max_active = max(max_active, active)
        if tag == 1:
            entered.set()
            assert release.wait(timeout=10)
        else:
            rerun_done.set()
        with lock:
            active -= 1
        return _readiness(tag)

    monkeypatch.setattr(service, "_readiness_uncached", assemble)
    old_result: list[dict[str, Any]] = []
    new_result: list[dict[str, Any]] = []
    old = threading.Thread(target=lambda: old_result.append(service.readiness_for_ui()))
    old.start()
    assert entered.wait(timeout=10)

    service.invalidate_readiness_report()
    service.invalidate_readiness_report()
    service.invalidate_readiness_report()
    new = threading.Thread(target=lambda: new_result.append(service.readiness_for_ui()))
    new.start()
    with lock:
        assert owners == 1
        assert max_active == 1
    release.set()
    assert rerun_done.wait(timeout=10)
    old.join(timeout=10)
    new.join(timeout=10)

    assert old_result[0]["checks"][0]["tag"] == 1
    assert new_result[0]["checks"][0]["tag"] == 2
    assert owners == 2
    assert max_active == 1


class _CountingEvent:
    def __init__(self, delegate: threading.Event, target: int) -> None:
        self._delegate = delegate
        self._target = target
        self._count = 0
        self._lock = threading.Lock()
        self.all_waiting = threading.Event()

    def wait(self, timeout: float | None = None) -> bool:
        with self._lock:
            self._count += 1
            if self._count == self._target:
                self.all_waiting.set()
        return self._delegate.wait(timeout)

    def set(self) -> None:
        self._delegate.set()


@pytest.mark.parametrize("kind", ["readiness", "capabilities"])
def test_captured_probe_error_fans_out_but_next_independent_call_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    service = _bare_service(tmp_path)
    entered = threading.Event()
    release = threading.Event()
    attempts = 0
    outer_owners = 0

    def build_snapshot() -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            entered.set()
            assert release.wait(timeout=10)
            return _probe_snapshot(error=True)
        return _probe_snapshot(error=False)

    def assemble_readiness(host: dict[str, Any]) -> dict[str, Any]:
        nonlocal outer_owners
        outer_owners += 1
        checks = service._capability_readiness_checks(host)
        return {
            **_readiness(outer_owners),
            "overall_status": (
                "blocking"
                if any(check.status == "blocking" for check in checks)
                else "ready"
            ),
            "checks": [
                {
                    "id": check.id,
                    "status": check.status,
                    "message": check.message,
                }
                for check in checks
            ],
        }

    def assemble_capabilities(host: dict[str, Any]) -> list[dict[str, Any]]:
        nonlocal outer_owners
        outer_owners += 1
        # The per-row shape the real assembler produces: a captured probe error
        # degrades its own row and leaves the rest of the report standing.
        rows: list[dict[str, Any]] = []
        for cap_id, record in host["capabilities"].items():
            error = record.get("error")
            rows.append(
                {
                    "capability_id": cap_id,
                    "available": record["available"],
                    "readiness_checks": (
                        [{"id": f"capability_{cap_id}_probe_error", "status": "warning"}]
                        if error
                        else [
                            {"id": check.id, "status": check.status}
                            for check in record["readiness_checks"]
                        ]
                    ),
                }
            )
        return rows

    monkeypatch.setattr(service, "_capability_host_snapshot_uncached", build_snapshot)
    if kind == "readiness":
        monkeypatch.setattr(service, "_readiness_uncached", assemble_readiness)
        call = service.readiness_for_ui
    else:
        monkeypatch.setattr(
            service, "_capabilities_report_uncached", assemble_capabilities
        )
        call = service.capabilities_for_ui

    results: list[Any] = []
    errors: list[str] = []

    def invoke() -> None:
        try:
            results.append(call())
        except RuntimeError as exc:
            errors.append(str(exc))

    owner = threading.Thread(target=invoke)
    owner.start()
    assert entered.wait(timeout=10)
    state = (
        service._readiness_report_state
        if kind == "readiness"
        else service._capabilities_report_state
    )
    with service._host_reports_lock:
        flight = state.flight
        assert flight is not None
        waiting = _CountingEvent(flight.done, target=4)
        flight.done = waiting  # type: ignore[assignment]

    waiters = [threading.Thread(target=invoke) for _ in range(4)]
    for waiter in waiters:
        waiter.start()
    assert waiting.all_waiting.wait(timeout=10)
    release.set()
    owner.join(timeout=10)
    for waiter in waiters:
        waiter.join(timeout=10)

    assert attempts == 1
    assert outer_owners == 1
    assert service._host_snapshot_state.completed is None
    assert service._host_snapshot_state.flight is None
    assert state.completed is None
    # The captured error degrades the row it belongs to. Every consumer of the
    # flight gets a real report; none of them gets an exception.
    assert len(results) == 5
    assert errors == []
    if kind == "readiness":
        assert all(
            [check["id"] for check in result["checks"]]
            == ["capability_broken_probe_error", "capability_intact"]
            and result["overall_status"] != "blocking"
            for result in results
        )
    else:
        assert all(
            [
                (row["capability_id"], row["readiness_checks"][0]["id"])
                for row in result
            ]
            == [
                ("broken", "capability_broken_probe_error"),
                ("intact", "capability_intact"),
            ]
            for result in results
        )

    # The captured error was broadcast only to its registered same-flight
    # consumers. It scheduled no self-retry (which would spin on persistence),
    # while this next independent call owns attempt two and installs success.
    recovered = call()
    assert attempts == 2
    assert outer_owners == 2
    assert service._host_snapshot_state.completed is not None
    assert state.completed is not None
    if kind == "readiness":
        assert recovered["overall_status"] == "ready"
        assert recovered["checks"][0]["id"] == "capability_broken"
    else:
        assert [row["capability_id"] for row in recovered] == ["broken", "intact"]
        assert recovered[0]["readiness_checks"] == [
            {"id": "capability_broken", "status": "ready"}
        ]


def test_invalidated_persistent_probe_error_retains_only_one_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _bare_service(tmp_path)
    first_entered = threading.Event()
    first_release = threading.Event()
    second_entered = threading.Event()
    second_release = threading.Event()
    second_finished = threading.Event()
    lock = threading.Lock()
    attempts = 0
    active = 0
    max_active = 0

    def build_snapshot() -> dict[str, Any]:
        nonlocal attempts, active, max_active
        with lock:
            attempts += 1
            attempt = attempts
            active += 1
            max_active = max(max_active, active)
        if attempt == 1:
            first_entered.set()
            assert first_release.wait(timeout=10)
        elif attempt == 2:
            second_entered.set()
            assert second_release.wait(timeout=10)
        else:  # pragma: no cover - an error-spin is the defect under test
            raise AssertionError("captured probe errors scheduled an unbounded rerun")
        with lock:
            active -= 1
        return _probe_snapshot(error=True)

    real_finish = service._finish_host_report_flight

    def finish(kind: str, flight: object, **kwargs: Any) -> bool:
        result = real_finish(kind, flight, **kwargs)  # type: ignore[arg-type]
        if kind == "host" and attempts == 2:
            second_finished.set()
        return result

    monkeypatch.setattr(service, "_capability_host_snapshot_uncached", build_snapshot)
    monkeypatch.setattr(service, "_finish_host_report_flight", finish)
    first: list[dict[str, Any]] = []
    owner = threading.Thread(
        target=lambda: first.append(service._capability_host_snapshot_for_ui())
    )
    owner.start()
    assert first_entered.wait(timeout=10)

    service.invalidate_host_topology()
    service.invalidate_host_topology()
    service.invalidate_host_topology()
    first_release.set()
    assert second_entered.wait(timeout=10)
    with lock:
        assert attempts == 2
        assert max_active == 1
    second_release.set()
    assert second_finished.wait(timeout=10)
    owner.join(timeout=10)

    assert first == [_probe_snapshot(error=True)]
    assert attempts == 2
    assert max_active == 1
    assert service._host_snapshot_state.completed is None
    assert service._host_snapshot_state.flight is None


def test_owner_exception_wakes_cold_waiters_and_later_call_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _bare_service(tmp_path)
    monkeypatch.setattr(
        service, "_capability_host_snapshot_uncached", lambda: _snapshot()
    )
    entered = threading.Event()
    release = threading.Event()
    attempts = 0

    def assemble(_host: object) -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            entered.set()
            assert release.wait(timeout=10)
            raise RuntimeError("probe failed")
        return _readiness(attempts)

    monkeypatch.setattr(service, "_readiness_uncached", assemble)
    errors: list[str] = []

    def call() -> None:
        try:
            service.readiness_for_ui()
        except RuntimeError as exc:
            errors.append(str(exc))

    owner = threading.Thread(target=call)
    owner.start()
    assert entered.wait(timeout=10)
    with service._host_reports_lock:
        flight = service._readiness_report_state.flight
        assert flight is not None
        waiting = _CountingEvent(flight.done, target=4)
        flight.done = waiting  # type: ignore[assignment]

    waiters = [threading.Thread(target=call) for _ in range(4)]
    for waiter in waiters:
        waiter.start()
    assert waiting.all_waiting.wait(timeout=10)
    release.set()
    owner.join(timeout=10)
    for waiter in waiters:
        waiter.join(timeout=10)

    assert errors == ["probe failed"] * 5
    assert service._readiness_report_state.completed is None
    assert service.readiness_for_ui()["checks"][0]["tag"] == 2
    assert attempts == 2


def test_host_invalidation_does_not_hold_lock_or_overlap_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _bare_service(tmp_path)
    entered = threading.Event()
    release = threading.Event()
    rerun_done = threading.Event()
    lock = threading.Lock()
    owners = 0
    active = 0
    max_active = 0

    def build_snapshot() -> dict[str, Any]:
        nonlocal owners, active, max_active
        with lock:
            owners += 1
            tag = owners
            active += 1
            max_active = max(max_active, active)
        if tag == 1:
            entered.set()
            assert release.wait(timeout=10)
        else:
            rerun_done.set()
        with lock:
            active -= 1
        return _snapshot(tag)

    monkeypatch.setattr(service, "_capability_host_snapshot_uncached", build_snapshot)
    result: list[dict[str, Any]] = []
    caller = threading.Thread(
        target=lambda: result.append(service._capability_host_snapshot_for_ui())
    )
    caller.start()
    assert entered.wait(timeout=10)

    invalidated = threading.Event()

    def invalidate() -> None:
        service.invalidate_host_topology()
        invalidated.set()

    invalidator = threading.Thread(target=invalidate)
    invalidator.start()
    assert invalidated.wait(timeout=10), "a probe held the report lock"
    with lock:
        assert owners == 1
        assert max_active == 1
    release.set()
    assert rerun_done.wait(timeout=10)
    caller.join(timeout=10)
    invalidator.join(timeout=10)

    assert result == [_snapshot(1)]
    assert owners == 2
    assert max_active == 1


def test_agent_keeps_last_good_while_current_epoch_refreshes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _bare_service(tmp_path)
    monkeypatch.setattr(
        service, "_capability_host_snapshot_uncached", lambda: _snapshot()
    )
    entered = threading.Event()
    release = threading.Event()
    owners = 0

    def assemble(_host: object) -> dict[str, Any]:
        nonlocal owners
        owners += 1
        if owners == 2:
            entered.set()
            assert release.wait(timeout=10)
        return _readiness(owners)

    monkeypatch.setattr(service, "_readiness_uncached", assemble)
    assert service.readiness_for_ui()["checks"][0]["tag"] == 1
    service.invalidate_readiness_report()

    stale = service.readiness_for_agent()
    assert stale["checks"][0]["tag"] == 1
    assert entered.wait(timeout=10)
    # The agent call returned before the current owner was released.
    assert service._readiness_refreshing is True
    release.set()
    # Joining the registered owner is deterministic and avoids a timing sleep.
    assert service.readiness_for_ui()["checks"][0]["tag"] == 2
    assert owners == 2


def test_sequential_force_calls_probe_but_ui_hits_do_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _bare_service(tmp_path)
    owners = {"host": 0, "readiness": 0, "capabilities": 0}

    def build_snapshot() -> dict[str, Any]:
        owners["host"] += 1
        return _snapshot(owners["host"])

    def readiness(host: dict[str, Any]) -> dict[str, Any]:
        owners["readiness"] += 1
        return _readiness(host["tag"])

    def capabilities(host: dict[str, Any]) -> list[dict[str, int]]:
        owners["capabilities"] += 1
        return [{"tag": host["tag"]}]

    monkeypatch.setattr(service, "_capability_host_snapshot_uncached", build_snapshot)
    monkeypatch.setattr(service, "_readiness_uncached", readiness)
    monkeypatch.setattr(service, "_capabilities_report_uncached", capabilities)

    service.readiness()
    service.readiness()
    service.readiness_for_ui()
    assert owners == {"host": 2, "readiness": 2, "capabilities": 0}

    service.capabilities_report()
    service.capabilities_report()
    service.capabilities_for_ui()
    assert owners == {"host": 4, "readiness": 2, "capabilities": 2}
