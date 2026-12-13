"""Deterministic curation rules for the smart stat tool.

Every curated datum is a state subscription. ``workflow.get_status`` returns one
``subscriptions`` map; the daemon's role-agnostic (no ``role_set``) call resolves
the DASHBOARD profile, so its map carries every curated block:

- ``pokes.curator`` appears only when the APPROVED-pending-curation
  count exceeds the configured threshold.
- ``recent_blockers`` is ordered by ``created_at`` descending.
- ``dispatch_state`` reflects the latest Critic round per active target.
- ``caller_needs_full_snapshot`` flips true once per unseen session id.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from openphysics.service import BackendService
from openphysics.store import ensure_project

from tests.conftest import compose_staffing


def _block(status: dict[str, Any], subscription_id: str) -> dict[str, Any]:
    """The ``data`` payload of a curated subscription in a get_status result."""
    return status["subscriptions"][subscription_id]["data"]


def test_dashboard_payload_shape_is_stable(project_root: Path) -> None:
    """The role-agnostic daemon path (GET /workflow-status) carries every curated
    block, each as a well-formed subscription result, plus the thin envelope. This
    is the structural equivalence guard for the daemon surface (robust to
    timestamps/hashes, which a byte-golden test would churn on)."""
    from openphysics.skills import DASHBOARD_SUBSCRIPTION_PROFILE

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    status = backend.get_workflow_status()  # no role_set -> DASHBOARD profile

    assert set(status) == {"scope", "serve", "subscriptions", "warnings", "generated_at"}
    subs = status["subscriptions"]
    assert set(subs) == set(DASHBOARD_SUBSCRIPTION_PROFILE)
    for sid, result in subs.items():
        assert result["subscription_id"] == sid
        assert result["status"] in {"available", "empty", "degraded", "unavailable"}
        assert isinstance(result["summary"], str) and result["summary"]
        assert "data" in result
        assert isinstance(result["warnings"], list)


def test_empty_curated_blocks_are_marked_empty_but_kept_in_payload(project_root: Path) -> None:
    """Drop-when-empty (display) vs. payload retention. On an empty project the
    droppable curated blocks carry status="empty" (so the agent renderer skips
    them — no default-zero noise), but they stay in the subscriptions map for the
    daemon/programmatic consumer. The always-on blocks stay status="available":
    prenode_state (zero is signal) and the baseline-protocol blocks."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    subs = backend.get_workflow_status()["subscriptions"]

    droppable = {
        "project_description", "pokes", "recent_blockers",
        "recent_incomplete_warnings", "dispatch_state", "recent_sessions",
        "recent_delegation_events", "delta_since_baseline",
    }
    # The baseline-protocol trio is exempt from drop-when-empty: `empty` is the
    # renderer's drop signal, and a dropped block is indistinguishable from an
    # explicit `false`. `caller_needs_full_snapshot` is False here (no
    # session_id passed) and still renders.
    always_on = {
        "prenode_state",
        "state_revision_snapshot",
        "caller_needs_full_snapshot",
    }

    for sid in droppable:
        assert subs[sid]["status"] == "empty", f"{sid} should be empty on a fresh project"
    for sid in always_on:
        assert subs[sid]["status"] == "available", f"{sid} must always render"

    # Rendered output drops the empties AND the zero standing count: the
    # tiered agent render speaks in totals-on-change ("Awaiting curation: N"
    # renders when nonzero or when the count moved since the last serve), so
    # a fresh project's zero is silence. The payload keeps the block
    # status="available" either way — that is the programmatic zero signal.
    from openphysics.formatting.workflow import format_workflow_get_status
    text = format_workflow_get_status(backend.get_workflow_status())
    assert "pokes" not in text
    assert "recent_blockers" not in text
    assert "Awaiting curation" not in text
    # The protocol pair stays rendered for the role-agnostic dashboard path.
    assert "caller_needs_full_snapshot" in text


def _seed_target_and_critic(
    backend: BackendService, *, label: str, stem: str, round_: int, verdict: str
) -> dict:
    target = backend.store.target_create(label=label, active=True)
    backend.store.store_prenode(label_stem=stem, description="d", content="x")
    report = backend.store.upsert_communication(
        kind="report",
        role_set="calculator-critic",
        target_id=target["id"],
        revision=0,
        round=round_,
        payload={"summary": f"r{round_} on {label}"},
    )
    backend.store.judge_product(
        product_kind="prenode",
        product_ref=f"draft:{stem.upper()}",
        hash=backend.store.prenode_live_hash(f"draft:{stem.upper()}"),
        critic_role_set="calculator-critic",
        verdict=verdict,
        feedback="t",
        round=round_,
        report_id=report["id"],
    )
    return target


def test_recent_blockers_ordered_descending(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    # One target each: a target's blocker row is its loop's closing report, so
    # the order is shown across two targets.
    for round_, summary in [(1, "old blocker"), (2, "newer blocker")]:
        target = backend.store.target_create(label=f"t{round_}")
        backend.store.upsert_communication(
            kind="report",
            role_set="calculator-critic",
            target_id=target["id"],
            revision=target["revision"],
            round=round_,
            payload={
                "summary": summary,
                "blocked": True,
                "blocked_on": f"need decision r{round_}",
            },
        )
    status = backend.get_workflow_status()
    summaries = [row["summary"] for row in _block(status, "recent_blockers")["recent_blockers"]]
    assert summaries == ["newer blocker", "old blocker"]


def test_recent_incomplete_warnings_surfaced_and_exclude_blocked(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    # The warning and the blocker sit on separate targets — on a shared
    # target the blocker, being later, would answer the incomplete (only
    # closing reports surface as warnings) and empty the warnings slice.
    warn_target = backend.store.target_create(label="iw")
    blocked_target = backend.store.target_create(label="ib")
    # Non-blocking incomplete report → an incomplete-warning.
    backend.store.upsert_communication(
        kind="report", role_set="calculator", target_id=warn_target["id"],
        revision=warn_target["revision"], round=1,
        payload={"summary": "partial work", "incomplete": True},
    )
    # Incomplete AND blocked → a blocker, not a warning (precedence).
    backend.store.upsert_communication(
        kind="report", role_set="calculator-critic", target_id=blocked_target["id"],
        revision=blocked_target["revision"], round=2,
        payload={"summary": "stuck", "incomplete": True, "blocked": True,
                 "blocked_on": "see blocker"},
    )
    status = backend.get_workflow_status()
    warn_summaries = [
        row["summary"]
        for row in _block(status, "recent_incomplete_warnings")["recent_incomplete_warnings"]
    ]
    assert warn_summaries == ["partial work"]
    assert any(
        row["summary"] == "stuck"
        for row in _block(status, "recent_blockers")["recent_blockers"]
    )


def test_dispatch_state_tracks_latest_round_per_role(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    target = _seed_target_and_critic(
        backend, label="active-1", stem="dd", round_=0, verdict="SERIOUS"
    )
    # Author finishes round 1 (Calculator report row).
    backend.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target["id"],
        revision=0,
        round=1,
        payload={"summary": "author r1"},
    )
    status = backend.get_workflow_status()
    entry = next(
        row
        for row in _block(status, "dispatch_state")["dispatch_state"]
        if row["target_id"] == target["id"]
    )
    assert entry["latest_author_round"] == 1
    assert entry["latest_critic_round"] == 0
    assert entry["awaiting"] == "critic"


def test_full_snapshot_signal_true_for_unseen_session_then_false(project_root: Path) -> None:
    # Band 3 wired the signal: an unseen session_id (a fresh thread, e.g.
    # post-/clear) is served a full snapshot once, then incremental thereafter.
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    first = backend.get_workflow_status(session_id="unseen-session")
    second = backend.get_workflow_status(session_id="unseen-session")
    assert _block(first, "caller_needs_full_snapshot")["caller_needs_full_snapshot"] is True
    assert _block(second, "caller_needs_full_snapshot")["caller_needs_full_snapshot"] is False


def test_subscriptions_are_role_set_driven(project_root: Path) -> None:
    """The ``subscriptions`` map is the caller's resolved subscription set (#20/#58).

    A no-``role_set`` dashboard call (the human/extension surface) resolves the
    DASHBOARD profile — every curated block; a role-set-driven call carries exactly
    that staff member's declared set.
    """
    from openphysics.skills import DASHBOARD_SUBSCRIPTION_PROFILE

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    # Stage split-AO so role_set="orchestrator" is a composed member (the default
    # is now joint-AO, keyed "orchestrator--assistant").
    backend.set_assistant_orchestrator("split")
    backend.compose_skills()

    # No role_set -> role-agnostic dashboard; resolves the DASHBOARD profile.
    role_agnostic = backend.get_workflow_status()
    assert set(role_agnostic["subscriptions"]) == set(DASHBOARD_SUBSCRIPTION_PROFILE)

    # Role-set-driven -> the Orchestrator's declared operational-state set.
    status = backend.get_workflow_status(role_set="orchestrator")
    assert "prenode_queue_summary" in status["subscriptions"]
    assert "review_blockers_summary" in status["subscriptions"]
    # The key resolved (no "role-set key" warning); subscription-producer
    # readiness warnings (missing local tools) are unrelated and allowed.
    assert not any("role-set key" in w for w in status["warnings"])


def test_project_block_surfaces_research_question_and_conventions(
    project_root: Path,
) -> None:
    """GUI #5b: the orchestrator's first turn gets the project description in-band."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    config = backend.store.load_config()
    config["research_question"] = "Reproduce the calculations in arXiv:2512.21255."
    config["conventions"] = ["Use natural units", "Cite INSPIRE texkeys"]
    backend.store.save_config(config)
    status = backend.get_workflow_status()
    project = _block(status, "project_description")
    assert project["research_question"] == (
        "Reproduce the calculations in arXiv:2512.21255."
    )
    assert project["conventions"] == [
        "Use natural units",
        "Cite INSPIRE texkeys",
    ]


def test_project_block_omits_unset_fields(project_root: Path) -> None:
    """Fields are absent (block is ``{}``) when research_question/conventions unset."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    status = backend.get_workflow_status()
    assert _block(status, "project_description") == {}
