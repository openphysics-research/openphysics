"""The license verdict's two failures of reach, and their fixes (DR-13, DR-14).

The verdict was keyed on nothing but time, so no settings change could clear it
and the fast-fail meant no successful run could either; and it lived in the
memory of the process that runs kernels, which is never the process that serves
the inbox or the dashboard's readiness rows.

These tests need a real store, which is what makes the two-process seam
expressible at all: the recording side writes through one handle and the reading
side is built fresh against the same database, exactly as the MCP process and
the daemon relate.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from openphysics.capabilities.base import (
    LICENSE_VERDICT_TTL_S,
    license_verdict_state_key,
)
from openphysics.capabilities.maple import (
    MapleCapability,
    MapleConfig,
    MapleKernelBackend,
)
from openphysics.capabilities.mathematica import (
    MathematicaCapability,
    MathematicaConfig,
    WolframScriptBackend,
    _ResolvedWolframRoute,
    _install_route_for_tests,
)
from openphysics.capabilities.maple_paths import MapleKernel
from openphysics.common import utc_now
from openphysics.service import BackendService


def _fake_kernel() -> MapleKernel:
    """A resolved Maple install, so the route key is a real value on a host
    that has none."""
    return MapleKernel(
        cmaple="/opt/maple/bin.X86_64_LINUX/cmaple",
        root="/opt/maple",
        bindir="/opt/maple/bin.X86_64_LINUX",
    )


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _backend(service: BackendService) -> WolframScriptBackend:
    return WolframScriptBackend(
        service.paths,
        MathematicaConfig(ram_limit_mb=0, sandbox_enabled=False),
        store=service.store,
    )


def _maple_backend(service: BackendService) -> MapleKernelBackend:
    return MapleKernelBackend(
        service.paths,
        MapleConfig(ram_limit_mb=0, sandbox_enabled=False),
        store=service.store,
    )


#: Both CAS key their verdict the same way, so the DR-13 rules are asserted
#: against both rather than against Wolfram alone. The plan's premise that Maple
#: had no verdict cache to key was false: it has the same one, and until this
#: was ported a settings fix left every Maple call fast-failing on the stale
#: verdict for the rest of its TTL — the exact bug DR-13 exists for.
_BOTH_CAS = [
    pytest.param(_backend, "mathematica", id="mathematica"),
    pytest.param(_maple_backend, "maple", id="maple"),
]


def _record_error(backend: WolframScriptBackend, detail: str = "not activated") -> None:
    backend._record_license_error(detail, command=["wolframscript"], duration_ms=3)


def _route(command: tuple[str, ...]) -> _ResolvedWolframRoute:
    return _ResolvedWolframRoute(
        command=command, identity=None, fallback_used=False, explicit=True
    )


def _enable(service: BackendService, capability_id: str) -> None:
    """Hold the capability enabled. A fresh init runs the host screen and
    disables what it cannot locate, and this machine's CAS installs are not the
    subject under test."""
    service.store.patch_config("capabilities", {capability_id: {"enabled": True}})


def _forget_polled_verdicts(service: BackendService) -> None:
    """Drop the read-coalescing window so a just-written verdict is visible.

    The window keeps the per-SSE-tick attention cache key off a per-tick SQLite
    connection; it is not a staleness bound, and in a test it is only latency.
    """
    for capability_id in ("mathematica", "maple"):
        capability = service.capabilities.get(capability_id)
        capability._persisted_license._cached_at = None


# --------------------------------------------------------------------------- #
# DR-13 — the verdict is keyed on the configuration it was taken under         #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("make_backend, capability_id", _BOTH_CAS)
def test_a_settings_write_retires_the_cached_verdict(
    project_root: Path, make_backend, capability_id
) -> None:
    """The papercut: a stale "installed but not licensed" verdict survived every
    config change, including the one that fixed the problem, and the Wolfram
    backend refused every call before it could launch a kernel — so no
    successful call could clear it either, and the user's only recourse was to
    restart the MCP server or wait out the TTL.

    Any settings write now retires it, so the toggle gesture a user reaches
    for actually works."""
    service = _service(project_root)
    backend = make_backend(service)

    _record_error(backend)
    assert backend.license_health()["status"] == "license_error"

    service.store.patch_config("workflow.max_rounds", 7)

    assert backend.license_health()["status"] == "unknown"


@pytest.mark.parametrize(
    "make_backend, capability_id, path_key, install",
    [
        pytest.param(
            _backend,
            "mathematica",
            "wolframscript_path",
            "/opt/wolfram/bin/wolframscript",
            id="mathematica",
        ),
        pytest.param(
            _maple_backend, "maple", "maple_path", "/opt/maple2026", id="maple"
        ),
    ],
)
def test_a_capability_settings_write_retires_it_too(
    project_root: Path, make_backend, capability_id, path_key, install
) -> None:
    """The write the user actually makes when fixing a license problem is on the
    capability itself — pointing the path at a renewed install, or toggling it
    off and on."""
    service = _service(project_root)
    backend = make_backend(service)

    _record_error(backend)
    assert backend.license_health()["status"] == "license_error"

    service.store.patch_config("capabilities", {capability_id: {path_key: install}})

    assert backend.license_health()["status"] == "unknown"


@pytest.mark.parametrize("make_backend, capability_id", _BOTH_CAS)
def test_an_unchanged_configuration_keeps_the_verdict(
    project_root: Path, make_backend, capability_id
) -> None:
    """The verdict still earns its keep: with nothing changed it stands, and
    what stands on it — the dashboard's license row, and the kernel pool
    declining to warm-start against an install that cannot license one —
    keeps standing with it."""
    service = _service(project_root)
    backend = make_backend(service)

    _record_error(backend)

    assert backend.license_health()["status"] == "license_error"
    assert backend.license_health()["status"] == "license_error"  # not one-shot


def test_the_verdict_still_expires_on_the_ttl(project_root: Path) -> None:
    """Keying is additional to the TTL, not a replacement: an install activated
    with no settings write at all is picked up within the window."""
    service = _service(project_root)
    backend = _backend(service)

    _record_error(backend)
    verdict = backend._license_verdict
    assert verdict is not None
    backend._license_verdict = type(verdict)(
        status=verdict.status,
        detail=verdict.detail,
        checked_at=verdict.checked_at,
        recorded_monotonic=verdict.recorded_monotonic - LICENSE_VERDICT_TTL_S - 1,
        route_key=verdict.route_key,
        config_key=verdict.config_key,
    )

    assert backend.license_health()["status"] == "unknown"


def test_a_verdict_taken_through_another_route_does_not_stand(
    project_root: Path,
) -> None:
    """The second half of the key: the resolved route. A verdict recorded
    against one install says nothing about the one now selected — the route can
    move without the config, through the kernel-pin environment variables."""
    service = _service(project_root)
    backend = _backend(service)

    _install_route_for_tests(
        backend, _route(("/opt/a/wolframscript",)), signature=("route-a",)
    )
    _record_error(backend)
    assert backend.license_health()["status"] == "license_error"

    _install_route_for_tests(
        backend, _route(("/opt/b/wolframscript",)), signature=("route-b",)
    )

    assert backend.license_health()["status"] == "unknown"


def test_a_maple_verdict_taken_through_another_kernel_does_not_stand(
    project_root: Path,
) -> None:
    """Maple's route cache is the resolved ``cmaple``, recorded where a call
    resolves it anyway. It holds the launcher alone, without the call's own
    ``-T`` limits, so a per-call timeout does not retire a verdict."""
    service = _service(project_root)
    backend = _maple_backend(service)

    backend._route_cache = ("/opt/maple2025/bin/cmaple",)
    _record_error(backend)
    assert backend.license_health()["status"] == "license_error"

    backend._route_cache = ("/opt/maple2026/bin/cmaple",)

    assert backend.license_health()["status"] == "unknown"


def test_maples_route_key_ignores_the_calls_own_resource_flags(
    project_root: Path, monkeypatch
) -> None:
    """A tighter per-call timeout changes the kernel argv (``-T`` carries the CPU
    bound), and must not read as a different install.

    The kernel is mocked because an unmocked ``resolve_kernel`` answers ``None``
    on a machine with no Maple, which would leave both route keys ``None`` and
    the assertion comparing nothing to nothing on most hosts.
    """
    service = _service(project_root)
    backend = _maple_backend(service)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())

    backend._kernel_invocation(sandboxed=False, secure_read_paths=[], timeout_s=60)
    wide = backend._license_route_key()
    backend._kernel_invocation(sandboxed=False, secure_read_paths=[], timeout_s=5)
    narrow = backend._license_route_key()

    assert wide == (_fake_kernel().cmaple,)  # a real key, not None
    assert narrow == wide


def test_maples_persisted_record_names_the_launcher_it_ran_through(
    project_root: Path, monkeypatch
) -> None:
    """The stored ``route_signature`` is the diagnostic naming which install
    produced the verdict — it was hardcoded ``None`` on this side while the
    in-process key was already real."""
    service = _service(project_root)
    backend = _maple_backend(service)
    monkeypatch.setattr(backend, "resolve_kernel", lambda: _fake_kernel())
    backend._kernel_invocation(sandboxed=False, secure_read_paths=[], timeout_s=60)

    _record_error(backend)

    record = service.store.get_state_value(license_verdict_state_key("maple"))
    assert record["route_signature"] == [_fake_kernel().cmaple]


def test_a_verdict_taken_before_any_route_resolved_persists_no_signature(
    project_root: Path,
) -> None:
    """``None`` stays meaningful: no route was resolved, rather than a route
    this side declines to record."""
    service = _service(project_root)
    backend = _maple_backend(service)

    _record_error(backend)

    record = service.store.get_state_value(license_verdict_state_key("maple"))
    assert record["route_signature"] is None


# --------------------------------------------------------------------------- #
# DR-14 — the verdict reaches the process that reports it                      #
# --------------------------------------------------------------------------- #


def test_recording_a_verdict_publishes_it_to_the_store(project_root: Path) -> None:
    service = _service(project_root)
    backend = _backend(service)

    _record_error(backend, detail="Wolfram product is not activated.")

    record = service.store.get_state_value(license_verdict_state_key("mathematica"))
    assert record["status"] == "license_error"
    assert record["detail"] == "Wolfram product is not activated."
    assert record["recorded_at"]
    assert "config_revision" in record


def test_a_successful_call_publishes_the_clearing_verdict(project_root: Path) -> None:
    """The item resolves by action: the record the daemon reads has to move to
    ``ok`` the moment a kernel actually runs, or the inbox keeps a fixed
    problem standing."""
    service = _service(project_root)
    backend = _backend(service)

    _record_error(backend)
    backend._clear_license_error()

    record = service.store.get_state_value(license_verdict_state_key("mathematica"))
    assert record["status"] == "ok"


def test_the_daemon_reads_a_verdict_it_never_observed(project_root: Path) -> None:
    """The two-process seam, faked through the store. Compute runs in the MCP
    process; ``GET /attention`` and the readiness rows are served by the daemon,
    and the two share only SQLite — so before this, the daemon's verdict was
    permanently ``unknown`` and the tier-1 item the contract describes could
    never appear."""
    service = _service(project_root)
    _record_error(_backend(service), detail="Feature has expired.")

    # A capability built fresh against the same database, holding no verdict of
    # its own: the daemon's side of the seam.
    daemon_side = MathematicaCapability(
        service.paths,
        MathematicaConfig(ram_limit_mb=0, sandbox_enabled=False),
        store=service.store,
    )
    health = daemon_side.license_health()

    assert health["status"] == "license_error"
    assert health["detail"] == "Feature has expired."


def test_a_verdict_older_than_the_shared_ttl_reads_as_nothing(
    project_root: Path,
) -> None:
    """One TTL for writer and readers. A record the recording process would no
    longer act on must not still be raising an inbox item."""
    service = _service(project_root)
    stale = time.gmtime(time.time() - LICENSE_VERDICT_TTL_S - 60)
    service.store.set_state_value(
        license_verdict_state_key("mathematica"),
        {
            "status": "license_error",
            "detail": "expired verdict",
            "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", stale),
            "route_signature": None,
            "config_revision": 0,
            "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", stale),
        },
    )

    daemon_side = MathematicaCapability(
        service.paths,
        MathematicaConfig(ram_limit_mb=0, sandbox_enabled=False),
        store=service.store,
    )

    assert daemon_side.license_health()["status"] == "unknown"


def _persist_license_error(service: BackendService, capability_id: str) -> None:
    service.store.set_state_value(
        license_verdict_state_key(capability_id),
        {
            "status": "license_error",
            "detail": "Feature has expired.",
            "checked_at": utc_now(),
            "route_signature": None,
            "config_revision": service.store.get_revision("settings"),
            "recorded_at": utc_now(),
        },
    )


def test_the_cas_license_attention_item_fires_from_the_persisted_verdict(
    project_root: Path,
) -> None:
    """The contract's tier-1 item, reachable at last."""
    service = _service(project_root)
    _enable(service, "mathematica")
    _persist_license_error(service, "mathematica")
    _forget_polled_verdicts(service)

    items = service.get_attention()["items"]
    licence_items = [item for item in items if item["type"] == "cas_license"]

    assert [item["id"] for item in licence_items] == ["cas_license:mathematica"]
    item = licence_items[0]
    assert item["tier"] == 1
    assert item["ackable"] is False
    assert "Feature has expired." in item["body"]


def test_the_item_clears_when_a_call_runs(project_root: Path) -> None:
    """Resolves by action, not dismissal."""
    service = _service(project_root)
    _enable(service, "mathematica")
    _persist_license_error(service, "mathematica")
    _forget_polled_verdicts(service)
    assert any(
        item["type"] == "cas_license" for item in service.get_attention()["items"]
    )

    _backend(service)._clear_license_error()
    _forget_polled_verdicts(service)

    assert not any(
        item["type"] == "cas_license" for item in service.get_attention()["items"]
    )


def test_the_item_covers_maple_too(project_root: Path) -> None:
    """Both compute capabilities classify a licensing refusal, and the inbox
    speaks for both."""
    service = _service(project_root)
    _enable(service, "maple")
    _persist_license_error(service, "maple")
    _forget_polled_verdicts(service)

    ids = [
        item["id"]
        for item in service.get_attention()["items"]
        if item["type"] == "cas_license"
    ]

    assert ids == ["cas_license:maple"]


def test_the_attention_cache_key_moves_with_the_persisted_verdict(
    project_root: Path,
) -> None:
    """The derivation has no revision counter behind it, so it rides the cache
    key directly — a fresh failure has to re-derive the list rather than serve a
    cached one that predates it."""
    service = _service(project_root)
    _enable(service, "mathematica")
    before = service._attention_cache_key()

    _persist_license_error(service, "mathematica")
    _forget_polled_verdicts(service)

    assert service._attention_cache_key() != before


@pytest.mark.parametrize(
    "capability_factory, config, check_id",
    [
        pytest.param(
            MathematicaCapability,
            MathematicaConfig(ram_limit_mb=0, sandbox_enabled=False),
            "capability_mathematica_license",
            id="mathematica",
        ),
        pytest.param(
            MapleCapability,
            MapleConfig(ram_limit_mb=0, sandbox_enabled=False),
            "capability_maple_license",
            id="maple",
        ),
    ],
)
def test_the_readiness_row_reaches_the_dashboard(
    project_root: Path, capability_factory, config, check_id
) -> None:
    """The same split hid the license readiness row from the user's readiness
    panel — it reached only the agent, through the in-process
    ``workflow.get_readiness``."""
    service = _service(project_root)
    capability_id = check_id.split("_")[1]
    _enable(service, capability_id)
    _persist_license_error(service, capability_id)

    daemon_side = capability_factory(service.paths, config, store=service.store)
    ids = [check.id for check in daemon_side.host_readiness_checks()]

    assert check_id in ids


@pytest.mark.parametrize("capability_id", ["mathematica", "maple"])
def test_a_settings_change_retires_the_persisted_verdict(
    project_root: Path, capability_id
) -> None:
    """The daemon-side half of DR-13, and a binding clause of the amended
    contract: the item "resolves by action rather than dismissal — a call the
    kernel actually runs, any capability settings change, or the verdict's
    expiry (60 s) clears it".

    Without this the record's own ``config_revision`` went unread, so a user who
    fixed a license by changing a setting kept the tier-1 item and the readiness
    row for the rest of the TTL — the very wait DR-13 exists to remove, moved
    from the agent's side of the seam to the user's."""
    service = _service(project_root)
    _enable(service, capability_id)
    _persist_license_error(service, capability_id)
    _forget_polled_verdicts(service)
    assert any(
        item["type"] == "cas_license" for item in service.get_attention()["items"]
    )

    service.store.patch_config("workflow.max_rounds", 9)
    _forget_polled_verdicts(service)

    assert not any(
        item["type"] == "cas_license" for item in service.get_attention()["items"]
    )


@pytest.mark.parametrize("capability_id", ["mathematica", "maple"])
def test_a_record_from_the_settings_in_force_still_stands(
    project_root: Path, capability_id
) -> None:
    """The retirement is keyed, not blanket: an untouched configuration keeps
    the item raised, or an unlicensed install would report itself fixed."""
    service = _service(project_root)
    _enable(service, capability_id)
    _persist_license_error(service, capability_id)
    _forget_polled_verdicts(service)

    assert any(
        item["type"] == "cas_license" for item in service.get_attention()["items"]
    )


def test_a_record_written_without_a_store_is_read_on_its_ttl_alone(
    project_root: Path,
) -> None:
    """A record whose writer had no store to read a revision from carries
    ``config_revision: null``. There is nothing to compare, so the TTL is the
    whole rule rather than the record being discarded outright."""
    service = _service(project_root)
    _enable(service, "mathematica")
    service.store.set_state_value(
        license_verdict_state_key("mathematica"),
        {
            "status": "license_error",
            "detail": "Feature has expired.",
            "checked_at": utc_now(),
            "route_signature": None,
            "config_revision": None,
            "recorded_at": utc_now(),
        },
    )
    _forget_polled_verdicts(service)

    assert any(
        item["type"] == "cas_license" for item in service.get_attention()["items"]
    )


def test_the_persisted_record_carries_the_revision_its_verdict_was_keyed_at(
    project_root: Path,
) -> None:
    """The stored ``config_revision`` is the one the in-process verdict's own key
    holds, not a second reading: a settings write landing between the two would
    otherwise leave the daemon honouring a record this process has retired."""
    service = _service(project_root)
    backend = _backend(service)

    _record_error(backend)

    record = service.store.get_state_value(license_verdict_state_key("mathematica"))
    verdict = backend._license_verdict
    assert verdict is not None
    assert record["config_revision"] == verdict.config_key[0]


@pytest.mark.parametrize(
    "capability_factory, config",
    [
        (MathematicaCapability, MathematicaConfig(ram_limit_mb=0, sandbox_enabled=False)),
        (MapleCapability, MapleConfig(ram_limit_mb=0, sandbox_enabled=False)),
    ],
)
def test_a_capability_with_no_store_reports_unknown(
    project_root: Path, capability_factory, config
) -> None:
    """A bare capability built outside the service keeps working: no store means
    no persisted verdict to read, not an error."""
    service = _service(project_root)
    capability = capability_factory(service.paths, config)

    assert capability.license_health()["status"] == "unknown"


def test_the_revision_check_rides_the_same_coalescing_window(
    project_root: Path,
) -> None:
    """With a record standing, the daemon pays for two store reads per window —
    the record and the settings revision that qualifies it — not two per SSE
    tick of every connected client."""
    service = _service(project_root)
    _enable(service, "mathematica")
    _persist_license_error(service, "mathematica")
    _forget_polled_verdicts(service)

    reads: list[str] = []
    original_value = service.store.get_state_value
    original_revision = service.store.get_revision

    def counting_get_state_value(key: str):
        reads.append(f"value:{key}")
        return original_value(key)

    def counting_get_revision(key: str):
        reads.append(f"revision:{key}")
        return original_revision(key)

    service.store.get_state_value = counting_get_state_value  # type: ignore[method-assign]
    service.store.get_revision = counting_get_revision  # type: ignore[method-assign]
    for _ in range(50):
        service._attention_cache_key()

    verdict_reads = [k for k in reads if k.startswith("value:cas_license_verdict:")]
    revision_reads = [k for k in reads if k == "revision:settings"]
    assert len(verdict_reads) <= 2  # at most one per capability
    assert len(revision_reads) <= 2  # and one qualifying read beside each
