"""Readiness reconciles a stale composition instead of advising a recompose.

Two failures compounded into a permanent "bundle stale" warning that no
auto-compose could clear:

1. ``compose_skills`` stamped the manifest while passing the running MCP
   server's tool ids, so the handshake-derived
   ``mcp_tool_unavailable_until_restart`` diagnostic entered the stale-check
   hash. The readiness recompute passed no tool ids, could not reproduce that
   diagnostic, and so could never reproduce the hash.
2. The readiness recompute also passed neither ``project_paths`` nor the tool
   ids that ``compose_skills`` passes, so its inputs differed regardless.

The hash now excludes the volatile diagnostic and readiness composes over the
same inputs ``compose_skills`` does. A genuine mismatch is reconciled by
*requesting* a pass on the compose seam and reporting the ``skills`` row as
recomposing: a readiness read is not a writer, and the seam coalesces the
demand with the reconcile loop's and memoizes a pass that failed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.logging import read_log_records
from openphysics.service import BackendService
from openphysics.skills.compose_coordinator import ComposeOutcome


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _skills_check(readiness: dict) -> dict:
    checks = [c for c in readiness["checks"] if c.get("id") == "skills"]
    assert checks, "readiness must include a 'skills' check"
    return checks[0]


def _mutate_staffing(service: BackendService) -> None:
    config = service.get_settings()
    config["staff"][0]["effort"] = "high"
    service.store.save_config(config)
    service.invalidate_runtime_state("settings")


def test_signals_reconcile_after_compose_with_tool_ids_delta(
    project_root: Path,
) -> None:
    """The original poison: a handshake whose tool set does not cover the
    composed bundles made ``compose_skills`` stamp a hash no readiness
    recompute could reproduce. The stamped and recomputed hashes must agree.
    """
    service = _service(project_root)
    # An empty running tool set is a maximal delta against every composed
    # bundle, so the stamping compose carries the volatile diagnostic.
    service.record_mcp_handshake(started_at="2026-07-19T00:00:00Z", tools=[])
    assert service._running_server_tool_ids() == frozenset()

    service.compose_skills()

    signals = service._readiness_compose_signals()
    assert signals["error"] is None
    assert signals["current_hash"] == signals["latest_manifest_hash"]


def test_readiness_ready_after_compose_with_tool_ids_delta(
    project_root: Path,
) -> None:
    """End to end: the stale row no longer fires on the healthy path."""
    service = _service(project_root)
    service.record_mcp_handshake(started_at="2026-07-19T00:00:00Z", tools=[])
    service.compose_skills()

    check = _skills_check(service.readiness())
    assert check["status"] == "ready", check.get("message")


def test_readiness_requests_a_pass_and_never_composes_inline(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A settings change without a recompose enqueues one demand, unwaited."""
    service = _service(project_root)
    service.compose_skills()
    _mutate_staffing(service)

    demands: list[dict] = []
    monkeypatch.setattr(
        BackendService,
        "request_compose",
        lambda self, **kwargs: demands.append(kwargs)
        or ComposeOutcome(status="queued"),
    )

    service.readiness()
    service.readiness()

    assert [demand["trigger"] for demand in demands] == [
        "readiness_stale_manifest",
        "readiness_stale_manifest",
    ]
    assert all(demand["wait"] is False for demand in demands), (
        "a readiness read requests a pass; it never runs one"
    )


def test_the_skills_row_reads_recomposing_while_the_seam_has_a_pass(
    project_root: Path,
) -> None:
    """The row states what is happening rather than reporting staleness the
    daemon is already closing."""
    service = _service(project_root)
    service.compose_skills()
    _mutate_staffing(service)
    # Hold the demand at the seam: the flight registers, the owner thread never
    # starts, so the coordinator stays `pending` for the whole read.
    service.compose_coordinator._spawn = lambda target, name: None

    check = _skills_check(service.readiness())
    assert check["status"] == "warning"
    assert check["message"] == (
        "Skills are being recomposed for this project; agent files refresh in "
        "a moment."
    )
    assert service.compose_coordinator.state() == "pending"


def test_stale_row_names_the_daemon_log_when_the_seam_is_idle(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mismatch no pass is closing still surfaces as the stale row, and its
    remedy names the log rather than a trigger that no longer identifies the
    pass."""
    service = _service(project_root)
    service.compose_skills()
    _mutate_staffing(service)

    monkeypatch.setattr(
        BackendService,
        "request_compose",
        lambda self, **kwargs: ComposeOutcome(status="suppressed"),
    )

    check = _skills_check(service.readiness())
    assert check["status"] == "warning"
    assert "modified after automatic recompose" in check["message"]
    assert check["remedy"] == (
        "Check the daemon log for the most recent skill composition attempt "
        "and its error."
    )


def test_a_readiness_read_whose_pass_leaves_the_manifest_stale_names_the_input(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two hash prefixes do not say *what* moved, and the recompose loop was
    undiagnosable from them.

    Driven through `readiness()` — the diagnostic's own and primary trigger.
    The read demands a pass without waiting, so the pass completes on the
    seam's own thread; the seam hands every completion back, whoever owned it,
    which is what keeps this diagnostic firing for a demand that never waits.
    """
    service = _service(project_root)
    service.compose_skills()
    config = service.get_settings()
    config["capabilities"]["git"]["use_global_identity"] = False
    service.store.save_config(config)
    service.invalidate_runtime_state("settings")

    # A pass that reports success without stamping anything: the mismatch
    # survives, which is the case the log exists for.
    monkeypatch.setattr(
        BackendService,
        "compose_skills",
        lambda self, **kwargs: {"ok": True, "diagnostics": []},
    )
    owners: list = []
    service.compose_coordinator._spawn = lambda target, name: owners.append(target)

    service.readiness()
    assert len(owners) == 1, "the readiness read demanded exactly one pass"
    owners[0]()

    record = next(
        r
        for r in read_log_records(service.paths)
        if r.get("event") == "skill_manifest_stale_after_recompose"
    )
    assert record["context"]["trigger"] == "readiness_stale_manifest"
    assert record["context"]["differing_input"] == {
        "key": "capability_snapshot.git.use_global_identity",
        "manifest_value": "<absent>",
        "current_value": "false",
    }
    assert any(
        r.get("event") == "skill_auto_compose_completed"
        and r["context"]["trigger"] == "readiness_stale_manifest"
        for r in read_log_records(service.paths)
    ), "a detached owner's pass is recorded like any other"


def test_reconcile_is_a_no_op_when_signals_carry_an_error(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A compose that failed to evaluate owns its own row; do not demand a pass
    behind it."""
    service = _service(project_root)
    called: list[str] = []
    monkeypatch.setattr(
        BackendService,
        "request_compose",
        lambda self, **kwargs: called.append(kwargs["trigger"])
        or ComposeOutcome(status="queued"),
    )

    signals = {
        "current_hash": "aaa",
        "latest_manifest_hash": "bbb",
        "visibility_resolutions": [],
        "error": "compose failed: boom",
    }
    assert service._reconcile_stale_composition(signals) is signals
    assert called == []


def test_reconcile_is_a_no_op_without_a_persisted_manifest(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No persisted manifest is the "composition pending" row, not staleness."""
    service = _service(project_root)
    called: list[str] = []
    monkeypatch.setattr(
        BackendService,
        "request_compose",
        lambda self, **kwargs: called.append(kwargs["trigger"])
        or ComposeOutcome(status="queued"),
    )

    signals = {
        "current_hash": "aaa",
        "latest_manifest_hash": None,
        "visibility_resolutions": [],
        "error": None,
    }
    assert service._reconcile_stale_composition(signals) is signals
    assert called == []
