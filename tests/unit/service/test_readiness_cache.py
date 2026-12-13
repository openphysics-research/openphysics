"""Readiness is probed on the daemon surface and served from cache to agents.

Two surfaces read the same envelope. ``readiness()`` is the daemon's: it runs the
capability probes (subprocess spawns, HTTP reachability behind multi-second
timeouts), reconciles a stale composition, and writes the per-check log rows.
``readiness_for_agent()`` is what sits under ``comm.get_brief``,
``workflow.get_status`` and ``workflow.get_readiness``, and it never probes — a
tool call that blocked on a network timeout would charge the agent for the
daemon's work.

The compose the stale-check hash is derived from is memoized on the same footing:
recomposing is how the current hash is obtained, the compose is read-only, and
its inputs move rarely.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

import openphysics.skills._source_cache as source_cache
import openphysics.skills.compositor as compositor
from openphysics.service import (
    _COMPOSE_SIGNALS_MAX_AGE_SECONDS,
    _READINESS_CACHE_TTL_SECONDS,
    BackendService,
)


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _age_cache(service: BackendService, seconds: float) -> None:
    service._readiness_cache_at -= seconds
    with service._host_reports_lock:
        completed = service._readiness_report_state.completed
        if completed is not None:
            service._readiness_report_state.completed = replace(
                completed, completed_at=completed.completed_at - seconds
            )


def _explode(self: BackendService) -> dict:
    raise AssertionError("the agent surface must not run the readiness probes")


# The gap between readiness polls arriving at the daemon, p50 over 12 days
# and 35,051 dispatches. It runs well past the heartbeat that issues them
# because a tick's own work and timer drift add to the configured interval.
_OBSERVED_POLL_GAP_P50_SECONDS = 44.5


def _extension_heartbeat_seconds() -> float:
    """The configured cadence of the poll that refreshes the stored envelope."""
    package_json = json.loads(
        (
            Path(__file__).resolve().parents[3]
            / "openphysics-extension"
            / "package.json"
        ).read_text(encoding="utf-8")
    )
    properties = package_json["contributes"]["configuration"]["properties"]
    return float(properties["openphysics.daemon.heartbeatIntervalMs"]["default"]) / 1000


# ------------------------------------------------------------------------- ttl


def test_the_cache_outlives_the_poll_it_serves() -> None:
    """A TTL inside the poll's own cadence is not a cache.

    Every stored envelope is refreshed by the extension's readiness poll, so a
    window shorter than the interval between two of those polls expires before
    the next one arrives: the median poll misses, and re-probes every
    capability behind the envelope.
    """
    assert _READINESS_CACHE_TTL_SECONDS > _extension_heartbeat_seconds()
    assert _READINESS_CACHE_TTL_SECONDS > _OBSERVED_POLL_GAP_P50_SECONDS


# --------------------------------------------------------------- agent surface


def test_cold_agent_read_computes_inline(project_root: Path) -> None:
    """Nothing to serve yet, so the first agent-facing read fills the cache."""
    service = _service(project_root)
    assert service._readiness_cache is None
    before = time.monotonic()

    envelope = service.readiness_for_agent()

    # The envelope is the real one, not a placeholder the cache could stand in
    # for: the probed rows are present and the summary is a real verdict.
    assert envelope["project_root"] == str(service.paths.root)
    assert envelope["overall_status"] in {"ready", "warning", "unknown", "blocking"}
    assert {"id", "status"} <= set(envelope["checks"][0])
    assert "project" in {check["id"] for check in envelope["checks"]}
    # And it is the same envelope the cache now holds, stamped as of this read.
    assert service._readiness_cache == envelope
    assert service._readiness_cache_at >= before


def test_fresh_cache_is_served_without_probing(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    expected = service.readiness()
    monkeypatch.setattr(BackendService, "_readiness_uncached", _explode)

    assert service.readiness_for_agent() == expected


def test_stale_cache_is_still_served_and_a_refresh_is_scheduled(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past the TTL the agent still gets the old envelope, with its age; the
    refresh happens off its thread."""
    service = _service(project_root)
    expected = service.readiness()
    _age_cache(service, _READINESS_CACHE_TTL_SECONDS + 1)

    scheduled: list[int] = []
    monkeypatch.setattr(
        BackendService,
        "_schedule_readiness_refresh",
        lambda self: scheduled.append(1),
    )
    monkeypatch.setattr(BackendService, "_readiness_uncached", _explode)

    served = service.readiness_for_agent()
    age = served.pop("checked_seconds_ago")
    assert served == expected
    assert age >= int(_READINESS_CACHE_TTL_SECONDS) + 1
    assert scheduled == [1]


def test_refresh_is_single_flight(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refresh already in flight is not joined by the next stale read."""
    service = _service(project_root)
    service.readiness()
    _age_cache(service, _READINESS_CACHE_TTL_SECONDS + 1)

    started: list[int] = []

    class _Thread:
        def __init__(self, **_: object) -> None:
            started.append(1)

        def start(self) -> None:
            pass

    monkeypatch.setattr("openphysics.service.threading.Thread", _Thread)

    service.readiness_for_agent()
    service.readiness_for_agent()

    assert started == [1]


def _await_latch(service: BackendService, *, timeout: float = 10.0) -> None:
    """Block until the refresh worker has released the single-flight latch."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with service._readiness_cache_lock:
            if not service._readiness_refreshing:
                return
        time.sleep(0.005)
    raise AssertionError("the refresh latch was never released")


def test_the_refresh_worker_releases_the_latch_when_it_finishes(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a real thread, not a stub that never runs the body: the latch is
    released by the worker's own ``finally``, so a second stale read that
    arrives after the first refresh completed starts a second one. Held, the
    cache freezes at whatever the first refresh saw for the life of the
    process."""
    service = _service(project_root)
    service.readiness()

    refreshes: list[int] = []
    done = threading.Event()

    def _counting(self: BackendService) -> dict:
        refreshes.append(1)
        done.set()
        return {"overall_status": "ready", "checks": [], "setup_actions": []}

    monkeypatch.setattr(BackendService, "readiness_for_ui", _counting)

    service._schedule_readiness_refresh()
    assert done.wait(timeout=10)
    _await_latch(service)

    done.clear()
    service._schedule_readiness_refresh()
    assert done.wait(timeout=10)
    _await_latch(service)

    assert refreshes == [1, 1]


def test_a_refresh_still_running_is_not_joined_by_the_next_one(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other half of the latch, on a real thread: while one worker is inside
    ``readiness()``, a second schedule starts nothing."""
    service = _service(project_root)
    service.readiness()

    entered = threading.Event()
    release = threading.Event()
    refreshes: list[int] = []

    def _blocking(self: BackendService) -> dict:
        refreshes.append(1)
        entered.set()
        release.wait(timeout=10)
        return {"overall_status": "ready", "checks": [], "setup_actions": []}

    monkeypatch.setattr(BackendService, "readiness_for_ui", _blocking)

    service._schedule_readiness_refresh()
    assert entered.wait(timeout=10)
    service._schedule_readiness_refresh()

    assert refreshes == [1]
    release.set()
    _await_latch(service)


def test_a_thread_that_never_starts_releases_the_refresh_latch(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The latch is released by the worker's `finally`, so a worker that never
    runs would hold it forever and freeze the cache at whatever it last saw."""
    service = _service(project_root)
    service.readiness()

    class _RefusingThread:
        def __init__(self, **_: object) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr("openphysics.service.threading.Thread", _RefusingThread)
    service._schedule_readiness_refresh()
    assert service._readiness_refreshing is False

    started: list[int] = []

    class _Thread:
        def __init__(self, **_: object) -> None:
            started.append(1)

        def start(self) -> None:
            pass

    monkeypatch.setattr("openphysics.service.threading.Thread", _Thread)
    service._schedule_readiness_refresh()
    assert started == [1]


def test_lifecycle_wait_joins_the_published_refresh_worker(project_root: Path) -> None:
    service = _service(project_root)
    joins: list[float | None] = []

    class _FinishedWorker:
        def join(self, timeout: float | None = None) -> None:
            joins.append(timeout)

        def is_alive(self) -> bool:
            return False

    service._readiness_refresh_thread = _FinishedWorker()  # type: ignore[assignment]

    assert service.wait_for_readiness_refresh(timeout=2.5) is True
    assert joins == [2.5]


def test_readiness_subscription_reads_the_cache(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The producer behind ``comm.get_brief`` / ``workflow.get_status``: a stale
    envelope is served rather than re-probed, however old it is."""
    service = _service(project_root)
    service.readiness()
    _age_cache(service, _READINESS_CACHE_TTL_SECONDS + 1)
    monkeypatch.setattr(BackendService, "_schedule_readiness_refresh", lambda self: None)
    monkeypatch.setattr(BackendService, "_readiness_uncached", _explode)

    for subscription_id in ("readiness_summary", "readiness"):
        result = service._produce_subscription(
            subscription_id, role="orchestrator", targets=[], scope=None
        )
        assert result["status"] in ("available", "degraded")


def test_served_envelope_is_insulated_from_the_cache(project_root: Path) -> None:
    service = _service(project_root)
    served = service.readiness_for_agent()

    served["checks"].clear()
    served["overall_status"] = "tampered"

    again = service.readiness_for_agent()
    assert again["checks"]
    assert again["overall_status"] != "tampered"


# ---------------------------------------------------------------- start-up warm


def test_prewarm_fills_a_cold_cache_off_the_calling_thread(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process that will serve agent tools warms the cache as it starts, so
    the probes do not land on the agent's first ``comm.get_brief``. The caller
    is not held for them."""
    service = _service(project_root)
    assert service._readiness_cache is None

    entered = threading.Event()
    release = threading.Event()
    real = BackendService.readiness_for_ui

    def _slow(self: BackendService) -> dict:
        entered.set()
        release.wait(timeout=10)
        return real(self)

    monkeypatch.setattr(BackendService, "readiness_for_ui", _slow)

    service.prewarm_readiness()

    # Returned while the computation is still running: scheduling only.
    assert entered.wait(timeout=10)
    release.set()
    _await_latch(service)

    assert service._readiness_cache is not None
    assert service._readiness_cache["checks"]


def test_prewarm_leaves_a_warm_cache_alone(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    service.readiness()

    scheduled: list[int] = []
    monkeypatch.setattr(
        BackendService,
        "_schedule_readiness_refresh",
        lambda self: scheduled.append(1),
    )

    service.prewarm_readiness()
    assert scheduled == []

    # Past the TTL it is a cold cache again, and the prewarm does schedule.
    _age_cache(service, _READINESS_CACHE_TTL_SECONDS + 1)
    service.prewarm_readiness()
    assert scheduled == [1]


def test_prewarm_shares_the_refresh_latch(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One readiness computation in flight per process: a prewarm that lands
    while a refresh is running must not start a second set of probes."""
    service = _service(project_root)
    service.readiness()
    _age_cache(service, _READINESS_CACHE_TTL_SECONDS + 1)

    entered = threading.Event()
    release = threading.Event()
    refreshes: list[int] = []

    def _blocking(self: BackendService) -> dict:
        refreshes.append(1)
        entered.set()
        release.wait(timeout=10)
        return {"overall_status": "ready", "checks": [], "setup_actions": []}

    monkeypatch.setattr(BackendService, "readiness_for_ui", _blocking)

    service._schedule_readiness_refresh()
    assert entered.wait(timeout=10)
    service.prewarm_readiness()

    assert refreshes == [1]
    release.set()
    _await_latch(service)


# -------------------------------------------------------------- daemon surface


def test_daemon_surface_refreshes_the_cache_every_call(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    service.readiness()

    monkeypatch.setattr(
        BackendService,
        "_readiness_uncached",
        lambda self, _snapshot: {
            "overall_status": "fresh",
            "checks": [{"id": "project", "status": "ready"}],
            "setup_actions": [],
        },
    )
    service.readiness()

    assert service.readiness_for_agent()["overall_status"] == "fresh"


def test_a_pre_init_envelope_is_not_cached(tmp_path: Path) -> None:
    """An empty envelope must not outlive initialization."""
    root = tmp_path / "uninitialized"
    root.mkdir()
    service = BackendService(root)

    assert service.readiness()["checks"] == []
    assert service._readiness_cache is None


def test_daemon_surface_still_reconciles_a_stale_composition(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Caching must not disable the compose demand readiness makes as a side
    effect — the daemon path keeps requesting it."""
    from openphysics.skills.compose_coordinator import ComposeOutcome

    service = _service(project_root)
    service.compose_skills()
    config = service.get_settings()
    config["staff"][0]["effort"] = "high"
    service.store.save_config(config)
    service.invalidate_runtime_state("settings")

    triggers: list[str] = []
    monkeypatch.setattr(
        BackendService,
        "request_compose",
        lambda self, **kwargs: triggers.append(kwargs["trigger"])
        or ComposeOutcome(status="queued"),
    )

    service.readiness()

    assert triggers == ["readiness_stale_manifest"]


# ------------------------------------------------------------- compose memo


def _count_composes(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    composes: list[int] = []
    real = compositor.compose_instruction_bundles

    def _counting(*args: object, **kwargs: object) -> object:
        composes.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(compositor, "compose_instruction_bundles", _counting)
    return composes


def test_compose_signals_reuse_the_memo_while_inputs_hold(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    service.compose_skills()
    primed = service._readiness_compose_signals()

    composes = _count_composes(monkeypatch)
    again = service._readiness_compose_signals()

    assert composes == []
    assert again["current_hash"] == primed["current_hash"]
    assert again["visibility_resolutions"] == primed["visibility_resolutions"]


def test_compose_signals_recompose_when_the_source_signature_moves(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    service._readiness_compose_signals()

    composes = _count_composes(monkeypatch)
    monkeypatch.setattr(
        source_cache, "current_source_signature", lambda: (999, 999.0)
    )
    service._readiness_compose_signals()

    assert composes == [1]


def test_compose_signals_recompose_when_staffing_moves(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The memo must never mask a real input change: a staffing edit moves the
    current hash exactly as a live compose would."""
    service = _service(project_root)
    service.compose_skills()
    before = service._readiness_compose_signals()

    composes = _count_composes(monkeypatch)
    config = service.get_settings()
    config["staff"][0]["effort"] = "high"
    service.store.save_config(config)
    service.invalidate_runtime_state("settings")

    after = service._readiness_compose_signals()

    assert composes == [1]
    assert after["current_hash"] != before["current_hash"]


def test_compose_signals_recompose_past_the_memo_max_age(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The digest covers the arguments the compose is handed and the Wolfram
    kernel's version the process holds, not the other values a capability's
    ``provides_substitutions`` callables read from the environment (Maple's
    version, an installed library list). Without an age bound a Maple upgrade
    moves the rendered bundles while the memo keeps serving the pre-upgrade
    hash until some unrelated input happens to move."""
    service = _service(project_root)
    primed = service._readiness_compose_signals()
    memo = service._compose_signals_memo
    assert memo is not None

    composes = _count_composes(monkeypatch)
    digest, current_hash, resolutions, computed_at = memo
    service._compose_signals_memo = (
        digest,
        current_hash,
        resolutions,
        computed_at - _COMPOSE_SIGNALS_MAX_AGE_SECONDS - 1.0,
    )

    again = service._readiness_compose_signals()

    assert composes == [1]
    # The inputs did not move, so the answer must not either.
    assert again["current_hash"] == primed["current_hash"]
    assert service._compose_signals_memo is not None
    assert service._compose_signals_memo[3] > computed_at - 1.0


def test_memoized_visibility_resolutions_are_insulated(
    project_root: Path,
) -> None:
    service = _service(project_root)
    first = service._readiness_compose_signals()
    first["visibility_resolutions"].clear()

    second = service._readiness_compose_signals()
    assert second["visibility_resolutions"]


# ------------------------------------------- the kernel's version in the digest


_KERNEL_IDENTITY = {
    "raw": "14.0.0 for Linux x86 (64-bit)",
    "version_number": 14.0,
    "release_number": 0,
    "system_id": "Linux-x86-64",
    "kernel_command_path": "/stand-in/WolframKernel",
}


def _service_with_a_kernel(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[BackendService, list[tuple[str, ...]]]:
    """A service whose Mathematica route is a stand-in launcher, and the calls
    of a stand-in identity probe that answers 14.0.0; the store is empty."""
    from openphysics.capabilities import mathematica

    service = _service(project_root)
    launcher = tmp_path / "bin" / "wolframscript"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\nexit 97\n", encoding="utf-8")
    launcher.chmod(0o755)
    service.store.patch_config(
        "capabilities",
        {
            "mathematica": {
                "enabled": True,
                "operating_mode": "binary",
                "wolframscript_path": str(launcher),
            }
        },
    )
    service.invalidate_runtime_state("capabilities")
    service.invalidate_host_topology()
    mathematica._reset_substitution_route_cache_for_tests()
    probes: list[tuple[str, ...]] = []

    def probe(command, **kwargs):
        probes.append(tuple(command))
        return dict(_KERNEL_IDENTITY)

    monkeypatch.setattr(mathematica, "_probe_kernel_identity", probe)
    return service, probes


def _kernel_signature(service: BackendService) -> tuple:
    from openphysics.capabilities import mathematica

    config = mathematica.MathematicaConfig.from_capabilities(
        service.get_settings()["capabilities"]
    )
    return mathematica._route_inputs(config).signature


def test_a_cold_service_s_first_two_reads_compose_once_and_probe_once(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, probes = _service_with_a_kernel(project_root, tmp_path, monkeypatch)
    composes = _count_composes(monkeypatch)

    first = service._readiness_compose_signals()
    second = service._readiness_compose_signals()

    assert composes == [1]
    assert second["current_hash"] == first["current_hash"]
    assert len(probes) == 1


def test_a_capabilities_rebuild_over_a_held_version_costs_no_compose(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, probes = _service_with_a_kernel(project_root, tmp_path, monkeypatch)
    primed = service._readiness_compose_signals()
    composes = _count_composes(monkeypatch)

    service.invalidate_runtime_state("capabilities")
    service.invalidate_host_topology()
    again = service._readiness_compose_signals()

    assert composes == []
    assert again["current_hash"] == primed["current_hash"]
    assert len(probes) == 1


def test_another_version_held_moves_the_digest_and_costs_one_compose(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An evaluation, or the engine's record, gives the entry another version:
    the next read composes once, and the composed hash moves with the token."""
    from openphysics.capabilities import mathematica
    from openphysics.common import utc_now

    service, _probes = _service_with_a_kernel(project_root, tmp_path, monkeypatch)
    primed = service._readiness_compose_signals()
    composes = _count_composes(monkeypatch)

    replaced = mathematica._replace_route_identity(
        _kernel_signature(service),
        {**_KERNEL_IDENTITY, "raw": "13.2.1 for Linux x86 (64-bit)"},
        "13.2.1",
        source="evaluation",
        identified_at=utc_now(),
    )
    assert replaced is not None
    after = service._readiness_compose_signals()
    again = service._readiness_compose_signals()

    assert composes == [1]
    assert after["current_hash"] != primed["current_hash"]
    assert again["current_hash"] == after["current_hash"]


def test_the_digest_takes_the_held_version_alone(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A probe's identity holds its numbers as numbers and a payload's or a
    record's as text; the digest reads the version, which is the same."""
    from openphysics.capabilities import mathematica

    service, _probes = _service_with_a_kernel(project_root, tmp_path, monkeypatch)
    capabilities = service.get_settings()["capabilities"]
    signature = _kernel_signature(service)

    def digest_with(identity: dict) -> str:
        backend = mathematica.WolframScriptBackend(service.paths)
        mathematica._install_route_for_tests(
            backend,
            mathematica._ResolvedWolframRoute(
                command=("/stand-in/wolframscript",),
                identity=identity,
                fallback_used=False,
                explicit=True,
            ),
            signature=signature,
        )
        return service._compose_input_digest(
            staff=[],
            capabilities_config=capabilities,
            provider_capabilities=None,
            compose_state=None,
            running_server_tool_ids=None,
        )

    probed = digest_with(dict(_KERNEL_IDENTITY))
    reported = digest_with(
        {
            **_KERNEL_IDENTITY,
            "raw": "14.0.0 for Linux x86 (64-bit) (an evaluation's words)",
            "version_number": "14.0",
            "release_number": "0",
        }
    )
    other = digest_with({**_KERNEL_IDENTITY, "raw": "13.2.1 for Linux x86 (64-bit)"})

    assert reported == probed
    assert other != probed


@pytest.mark.parametrize(
    "mathematica_block",
    [{"ram_limit_mb": "abc"}, {"trusted_library_dirs": 5}],
    ids=["ram-limit-of-text", "library-dirs-a-number"],
)
def test_a_block_the_kernel_s_configuration_cannot_be_built_from_gives_one_digest(
    project_root: Path, mathematica_block: dict
) -> None:
    service = _service(project_root)

    def digest() -> str:
        return service._compose_input_digest(
            staff=[],
            capabilities_config={"mathematica": mathematica_block},
            provider_capabilities=None,
            compose_state=None,
            running_server_tool_ids=None,
        )

    assert digest() == digest()
