"""Per-service reachability probe in literature ``readiness_checks`` (#42).

The Orchestrator gates Scout dispatch on whether INSPIRE / arXiv are reachable;
the probe is per-service (they fail independently — arXiv is INSPIRE's fallback)
and cached-on-demand (a fresh cached result is reused; only the first refresh
after expiry runs a live bounded request), so live external I/O stays off the
ordinary refresh path. The probe bypasses the shared rate-limiter and never
raises.

The two verdicts cache for different windows (C93): a reachable result holds for
``reachability_ttl_s``, an unreachable one only for
``reachability_failure_ttl_s``, so a transient outage does not keep the
capability degraded after the service recovers. A transport failure keeps the
detail that separates "no network" from "service down" from "DNS failure".
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from openphysics.capabilities.literature.capability import (
    LiteratureCapability,
    LiteratureConfig,
)
from openphysics.common import ReadyCheck
from openphysics.project import ProjectPaths
from openphysics.service import BackendService
from openphysics.store import ensure_project


def _capability(config: LiteratureConfig) -> LiteratureCapability:
    """A capability instance with only what the probe path touches wired up."""
    cap = LiteratureCapability.__new__(LiteratureCapability)
    cap._config_override = config
    cap._reachability_cache = {}
    cap.user_agent = lambda: "openphysics/test"  # type: ignore[method-assign]
    return cap


def test_probe_reports_reachable_on_2xx() -> None:
    cap = _capability(LiteratureConfig(enabled=True))
    with patch("httpx.head", return_value=MagicMock(status_code=200)) as head:
        checks = cap._reachability_checks()
    by_id = {c.id: c for c in checks}
    assert set(by_id) == {
        "capability_literature_inspire_reachable",
        "capability_literature_arxiv_reachable",
    }
    assert all(c.status == "ready" for c in checks)
    assert head.call_count == 2  # one probe per service


def test_probe_treats_4xx_as_reachable() -> None:
    # A 4xx (e.g. HEAD not allowed on the API root) still proves the service
    # answers; only 5xx / transport failure is "unreachable".
    cap = _capability(LiteratureConfig(enabled=True))
    with patch("httpx.head", return_value=MagicMock(status_code=405)):
        checks = cap._reachability_checks()
    assert all(c.status == "ready" for c in checks)


def test_probe_reports_unreachable_on_5xx() -> None:
    cap = _capability(LiteratureConfig(enabled=True))
    with patch("httpx.head", return_value=MagicMock(status_code=503)):
        checks = cap._reachability_checks()
    assert all(c.status == "warning" for c in checks)


def test_probe_reports_unreachable_on_transport_error() -> None:
    cap = _capability(LiteratureConfig(enabled=True))
    with patch("httpx.head", side_effect=OSError("connect timeout")):
        checks = cap._reachability_checks()
    assert all(c.status == "warning" for c in checks)


def test_probe_result_is_cached_within_ttl() -> None:
    cap = _capability(LiteratureConfig(enabled=True, reachability_ttl_s=60.0))
    with patch("httpx.head", return_value=MagicMock(status_code=200)) as head:
        cap._reachability_checks()
        assert head.call_count == 2
        # Second refresh inside the TTL reuses the cache — no live call.
        cap._reachability_checks()
        assert head.call_count == 2


def test_probe_reprobes_after_ttl_expiry() -> None:
    # TTL 0 → every refresh is past expiry → re-probes each time.
    cap = _capability(LiteratureConfig(enabled=True, reachability_ttl_s=0.0))
    with patch("httpx.head", return_value=MagicMock(status_code=200)) as head:
        cap._reachability_checks()
        cap._reachability_checks()
        assert head.call_count == 4  # 2 services × 2 refreshes


def test_failed_probe_uses_the_shorter_failure_ttl() -> None:
    """The bug: a failure cached like a success keeps the capability degraded for
    the whole reachable window after the service came back."""
    cap = _capability(
        LiteratureConfig(
            enabled=True, reachability_ttl_s=600.0, reachability_failure_ttl_s=0.0
        )
    )
    with patch("httpx.head", side_effect=OSError("connect timeout")) as head:
        cap._reachability_checks()
        assert head.call_count == 2
        # Failure TTL elapsed → the next refresh re-probes rather than serving
        # the stale unreachable verdict out of the 600s success window.
        cap._reachability_checks()
        assert head.call_count == 4


def test_failed_probe_is_still_cached_within_its_own_ttl() -> None:
    """Shorter is not zero: a down service must not be re-probed every refresh."""
    cap = _capability(
        LiteratureConfig(
            enabled=True, reachability_ttl_s=600.0, reachability_failure_ttl_s=600.0
        )
    )
    with patch("httpx.head", side_effect=OSError("connect timeout")) as head:
        cap._reachability_checks()
        cap._reachability_checks()
        assert head.call_count == 2


def test_recovery_is_picked_up_after_the_failure_ttl() -> None:
    cap = _capability(
        LiteratureConfig(
            enabled=True, reachability_ttl_s=600.0, reachability_failure_ttl_s=0.0
        )
    )
    with patch("httpx.head", side_effect=OSError("down")):
        assert all(c.status == "warning" for c in cap._reachability_checks())
    with patch("httpx.head", return_value=MagicMock(status_code=200)):
        assert all(c.status == "ready" for c in cap._reachability_checks())


def test_successful_probe_keeps_the_long_ttl() -> None:
    """The asymmetry runs one way — a success is stable and is not re-confirmed
    on the failure window."""
    cap = _capability(
        LiteratureConfig(
            enabled=True, reachability_ttl_s=600.0, reachability_failure_ttl_s=0.0
        )
    )
    with patch("httpx.head", return_value=MagicMock(status_code=200)) as head:
        cap._reachability_checks()
        cap._reachability_checks()
        assert head.call_count == 2


def test_transport_failure_message_keeps_host_and_cause() -> None:
    """A bare ``ConnectError`` cannot separate no-network from service-down from
    DNS failure; the underlying message can, and the host says which endpoint."""
    import httpx

    cap = _capability(LiteratureConfig(enabled=True))
    with patch(
        "httpx.head",
        side_effect=httpx.ConnectError("[Errno -3] Temporary failure in name resolution"),
    ):
        checks = cap._reachability_checks()
    by_id = {c.id: c for c in checks}
    message = by_id["capability_literature_inspire_reachable"].message
    assert "ConnectError" in message
    assert "Temporary failure in name resolution" in message
    assert "inspirehep.net" in message


def test_transport_failure_message_is_one_bounded_line() -> None:
    """A long or multi-line chain must not swamp the readiness row."""
    cap = _capability(LiteratureConfig(enabled=True))
    with patch("httpx.head", side_effect=OSError("first line.\nsecond " + "x" * 400)):
        checks = cap._reachability_checks()
    message = checks[0].message
    assert "\n" not in message
    assert "second" not in message
    assert len(message) < 300


def test_message_degrades_to_the_type_when_the_exception_is_bare() -> None:
    cap = _capability(LiteratureConfig(enabled=True))
    with patch("httpx.head", side_effect=RuntimeError()):
        checks = cap._reachability_checks()
    assert "RuntimeError" in checks[0].message


REACHABILITY_IDS = [
    "capability_literature_inspire_reachable",
    "capability_literature_arxiv_reachable",
]


def test_a_double_miss_probes_the_two_services_concurrently() -> None:
    """Each probe is a blocking round trip bounded at ``reachability_timeout_s``,
    so a serial double miss costs two bounds on one worker — the shape of the
    readiness p75/p90. One thread per pending service pays one bound.

    The barrier is the overlap proof and needs no wall clock: a serial loop
    would never assemble both parties and would break it instead."""
    cap = _capability(LiteratureConfig(enabled=True))
    barrier = threading.Barrier(2, timeout=5.0)
    probe_seconds = 0.25

    def _slow_probe(service_id: str, label: str, url: str) -> ReadyCheck:
        barrier.wait()
        time.sleep(probe_seconds)
        return ReadyCheck(
            id=f"capability_literature_{service_id}_reachable",
            label=f"{label} reachability",
            status="ready",
            message=f"{label} is reachable (HTTP 200).",
        )

    cap._probe_service = _slow_probe  # type: ignore[method-assign]
    started = time.monotonic()
    checks = cap._reachability_checks()
    elapsed = time.monotonic() - started

    assert [check.id for check in checks] == REACHABILITY_IDS, "service order"
    assert elapsed < 2 * probe_seconds, "one probe bound for the tick, not two"
    assert set(cap._reachability_cache) == {"inspire", "arxiv"}


def test_an_all_cached_tick_builds_no_executor() -> None:
    """Nothing to probe, no thread to spawn: the hot readiness path costs what
    it did before when every entry is fresh."""
    cap = _capability(LiteratureConfig(enabled=True, reachability_ttl_s=60.0))
    with patch("httpx.head", return_value=MagicMock(status_code=200)):
        cap._reachability_checks()

    with patch(
        "openphysics.capabilities.literature.capability.ThreadPoolExecutor"
    ) as pool, patch("httpx.head") as head:
        checks = cap._reachability_checks()

    assert pool.call_count == 0
    assert head.call_count == 0
    assert [check.id for check in checks] == REACHABILITY_IDS
    assert all(check.status == "ready" for check in checks)


def test_a_single_miss_probes_only_the_expired_service() -> None:
    """The executor is sized to the pending set, and a fresh entry is served
    from cache beside the probe of the expired one, in service order."""
    cap = _capability(LiteratureConfig(enabled=True, reachability_ttl_s=60.0))
    with patch("httpx.head", return_value=MagicMock(status_code=200)):
        cap._reachability_checks()
    cap._reachability_cache.pop("arxiv")

    probed: list[str] = []
    real_probe = cap._probe_service

    def _recording_probe(service_id: str, label: str, url: str) -> ReadyCheck:
        probed.append(service_id)
        return real_probe(service_id, label, url)

    cap._probe_service = _recording_probe  # type: ignore[method-assign]
    with patch("httpx.head", return_value=MagicMock(status_code=200)) as head:
        checks = cap._reachability_checks()

    assert probed == ["arxiv"]
    assert head.call_count == 1
    assert [check.id for check in checks] == REACHABILITY_IDS


def test_probe_uses_configured_timeout() -> None:
    cap = _capability(LiteratureConfig(enabled=True, reachability_timeout_s=1.5))
    with patch("httpx.head", return_value=MagicMock(status_code=200)) as head:
        cap._reachability_checks()
    assert all(call.kwargs["timeout"] == 1.5 for call in head.call_args_list)


def test_disabled_capability_runs_no_probe(tmp_path: Path) -> None:
    # readiness_checks() returns early when disabled — the probe never fires, so a
    # network-less project pays no reachability cost (literature is toggle_only).
    ensure_project(tmp_path)
    paths = ProjectPaths(tmp_path)
    cap = LiteratureCapability(paths, store=MagicMock(), config=LiteratureConfig(enabled=False))
    with patch("httpx.head") as head:
        checks = cap.readiness_checks()
    assert head.call_count == 0
    assert not any("reachable" in c.id for c in checks)


def test_enabled_readiness_checks_include_reachability(tmp_path: Path) -> None:
    ensure_project(tmp_path)
    paths = ProjectPaths(tmp_path)
    cap = LiteratureCapability(paths, store=MagicMock(), config=LiteratureConfig(enabled=True))
    with patch("httpx.head", return_value=MagicMock(status_code=200)):
        checks = cap.readiness_checks()
    ids = {c.id for c in checks}
    assert "capability_literature_inspire_reachable" in ids
    assert "capability_literature_arxiv_reachable" in ids


@pytest.mark.parametrize(
    ("enabled", "expected_requests", "expected_status"),
    [(False, 0, "unknown"), (True, 2, "ready")],
)
def test_host_snapshot_rebuild_probes_reachability_only_while_enabled(
    tmp_path: Path,
    advisory_probe_stubs,
    enabled: bool,
    expected_requests: int,
    expected_status: str,
) -> None:
    """The host snapshot takes every capability's probes as-if-enabled, which is
    what lets a toggle re-render from cache. Reachability is the exception: it
    spends a request on a third party, so a project with literature switched off
    sends none. The rows are still there, carrying the non-verdict."""
    ensure_project(tmp_path)
    service = BackendService(tmp_path)
    service.paths.update_config(
        lambda config: {
            **config,
            "capabilities": {
                **config.get("capabilities", {}),
                "literature": {
                    **config.get("capabilities", {}).get("literature", {}),
                    "enabled": enabled,
                },
            },
        }
    )
    service.invalidate_runtime_state("capabilities")
    advisory_probe_stubs.http_head.reset_mock()

    snapshot = service._capability_host_snapshot_uncached()

    assert advisory_probe_stubs.http_head.call_count == expected_requests
    rows = {
        check.id: check
        for check in snapshot["capabilities"]["literature"]["readiness_checks"]
        if check.id.endswith("_reachable")
    }
    assert set(rows) == {
        "capability_literature_inspire_reachable",
        "capability_literature_arxiv_reachable",
    }
    assert all(check.status == expected_status for check in rows.values())
    # A non-verdict never screens the capability out; only `blocking` does.
    assert snapshot["capabilities"]["literature"]["available"] is True
    cache = service.capabilities.get("literature")._reachability_cache
    assert bool(cache) is enabled


def _literature_row(report: list) -> dict:
    return next(row for row in report if row["capability_id"] == "literature")


def test_the_inert_row_still_reads_true_after_a_re_enable(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-enabling literature is a reports-only write: it rebuilds the registry
    and refreshes the reports, but does not re-probe the machine. The inert
    reachability rows taken while the capability was off are therefore served
    beside ``enabled: true`` for the rest of the snapshot's life, so what they
    say has to stay true once that happens."""
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(
        path="capabilities.literature.enabled", value=False, actor="human"
    )
    # One topology rebuild with literature off, which freezes the inert rows
    # into the retained snapshot.
    service.invalidate_host_topology()
    assert _literature_row(service.capabilities_for_ui())["enabled"] is False

    probes: list[int] = []
    original = service._capability_host_snapshot_uncached
    monkeypatch.setattr(
        service,
        "_capability_host_snapshot_uncached",
        lambda: (probes.append(1), original())[1],
    )
    service.patch_config_setting(
        path="capabilities.literature.enabled", value=True, actor="human"
    )

    row = _literature_row(service.capabilities_for_ui())
    readiness = {
        check.id: check.message for check in service._capability_readiness_checks()
    }

    assert probes == [], "a toggle must not re-probe the machine"
    assert row["enabled"] is True
    reachability = {
        check["id"]: check["message"]
        for check in row["readiness_checks"]
        if check["id"].endswith("_reachable")
    }
    assert set(reachability) == {
        "capability_literature_inspire_reachable",
        "capability_literature_arxiv_reachable",
    }
    for check_id, message in reachability.items():
        assert message == readiness[check_id], "both surfaces read the same row"
        assert "is disabled" not in message
        assert "is not probed" not in message
        assert message.endswith(
            "was not probed while the Literature capability was disabled."
        )
