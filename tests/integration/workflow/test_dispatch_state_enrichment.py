"""Enriched per-target ``dispatch_state`` fields.

``_dispatch_state_per_target`` carries derived per-target status so one
``workflow.get_status`` read serves the dashboard and a resuming Orchestrator:
``mid_dispatch`` (an open brief with no matching report), ``blocked`` /
``incomplete`` (the latest report's flags), and ``awaiting_curation`` (APPROVED,
not-yet-resolved prenodes for the target). No state is stored on the target.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService
from openphysics.store.product_judgments import Product
from openphysics.store import ensure_project

from tests.conftest import compose_staffing


def _backend(project_root: Path) -> BackendService:
    ensure_project(project_root)
    return BackendService(project_root, process="mcp")


def _active_target(backend: BackendService, label: str = "T") -> str:
    target = backend.store.target_create(label=label)
    backend.store.set_target_active(target_id=target["id"], active=True, actor="human")
    return target["id"]


def _completed(backend: BackendService, target_id: str) -> None:
    """Put the target where curation runs.

    A prenode is curated once its target's loop has concluded, and a verdict
    counts only on the prenode's own target — so the awaiting-curation signal's
    fixture is a completed target carrying its own approved prenode.
    """
    with backend.store._write_transaction() as conn:
        conn.execute(
            "UPDATE targets SET state = 'completed' WHERE id = ?", (target_id,)
        )


def _entry(backend: BackendService, target_id: str) -> dict:
    state = backend._dispatch_state_per_target([], verdict_threshold="WARNING")
    [entry] = [e for e in state if e["target_id"] == target_id]
    return entry


def test_clean_target_has_all_status_flags_false(project_root: Path) -> None:
    backend = _backend(project_root)
    target_id = _active_target(backend)
    entry = _entry(backend, target_id)
    assert entry["mid_dispatch"] is False
    assert entry["blocked"] is False
    assert entry["incomplete"] is False
    assert entry["awaiting_curation"] is False


def test_open_brief_sets_mid_dispatch(project_root: Path) -> None:
    backend = _backend(project_root)
    target_id = _active_target(backend)
    # A brief with no matching report yet — a subagent is in flight.
    brief = backend.store.upsert_communication(
        kind="brief",
        role_set="calculator",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"summary": "go"},
    )
    assert _entry(backend, target_id)["mid_dispatch"] is True

    # Its report (correlated by brief_id) closes the brief -> no longer mid-dispatch.
    backend.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"summary": "done"},
        brief_id=brief["id"],
    )
    assert _entry(backend, target_id)["mid_dispatch"] is False


def test_blocked_report_sets_blocked(project_root: Path) -> None:
    backend = _backend(project_root)
    target_id = _active_target(backend)
    backend.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"summary": "stuck", "blocked": True},
    )
    entry = _entry(backend, target_id)
    assert entry["blocked"] is True
    assert entry["incomplete"] is False


def test_incomplete_not_blocked_sets_incomplete(project_root: Path) -> None:
    backend = _backend(project_root)
    target_id = _active_target(backend)
    backend.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"summary": "partial", "incomplete": True, "blocked": False},
    )
    entry = _entry(backend, target_id)
    assert entry["incomplete"] is True
    assert entry["blocked"] is False


def test_blocked_takes_precedence_over_incomplete(project_root: Path) -> None:
    backend = _backend(project_root)
    target_id = _active_target(backend)
    backend.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"summary": "stuck+partial", "incomplete": True, "blocked": True},
    )
    entry = _entry(backend, target_id)
    assert entry["blocked"] is True
    assert entry["incomplete"] is False


def test_approved_unresolved_prenode_sets_awaiting_curation(project_root: Path) -> None:
    backend = _backend(project_root)
    target_id = _active_target(backend)
    # On the target it is judged under: a verdict counts only where the
    # prenode's own `target_id` matches the row's.
    backend.store.store_prenode(
        label_stem="p", description="p", content="p",
        target=target_id, revision=0,
    )
    report = backend.store.upsert_communication(
        kind="report",
        role_set="calculator-critic",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"summary": "r"},
    )
    backend.store.judge_product(
        product_kind="prenode",
        product_ref="draft:P",
        hash=backend.store.prenode_live_hash("draft:P"),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="lgtm",
        round=1,
        target_id=target_id,
        revision=0,
        report_id=report["id"],
    )
    _completed(backend, target_id)
    assert _entry(backend, target_id)["awaiting_curation"] is True


def test_resolved_prenode_does_not_count_as_awaiting_curation(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    target_id = _active_target(backend)
    # On the target it is judged under: a verdict counts only where the
    # prenode's own `target_id` matches the row's.
    backend.store.store_prenode(
        label_stem="p", description="p", content="p",
        target=target_id, revision=0,
    )
    report = backend.store.upsert_communication(
        kind="report",
        role_set="calculator-critic",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"summary": "r"},
    )
    backend.store.judge_product(
        product_kind="prenode",
        product_ref="draft:P",
        hash=backend.store.prenode_live_hash("draft:P"),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="lgtm",
        round=1,
        target_id=target_id,
        revision=0,
        report_id=report["id"],
    )
    _completed(backend, target_id)
    # Curate it: create the stable node (eager link) and finalize the draft.
    backend.store.store_node(
        label="P_STABLE",
        description="d",
        content="c",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        draft_handle="draft:P",
    )
    backend.store.mark_draft_resolved(
        draft_handle="draft:P", resolution_state="resolved"
    )
    # The prenode is now a resolved husk — no longer awaiting curation.
    assert _entry(backend, target_id)["awaiting_curation"] is False


def _closed_critic_round(
    backend: BackendService,
    *,
    target_id: str,
    round_: int,
    verdicts: dict[str, str],
) -> None:
    """One closed Critic round: its report, plus the verdicts it stamps closed."""
    report = backend.store.upsert_communication(
        kind="report",
        role_set="calculator-critic",
        target_id=target_id,
        revision=0,
        round=round_,
        payload={"summary": f"r{round_}"},
    )
    for handle, verdict in verdicts.items():
        backend.store.judge_product(
            product_kind="prenode",
            product_ref=handle,
            hash=backend.store.prenode_live_hash(handle),
            critic_role_set="calculator-critic",
            verdict=verdict,
            feedback=f"r{round_} {verdict}",
            round=round_,
            target_id=target_id,
            revision=0,
            report_id=report["id"],
        )
    # The Critic judges the whole work beside the products; a round that did not
    # would leave the target completion standing unapproved in every count.
    backend.store.judge_product(
        product_kind="target_completion",
        product_ref=target_id,
        hash=backend.store.live_product_hash(
            Product(kind="target_completion", ref=target_id)
        ),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback=f"r{round_} the deliverables are reachable",
        round=round_,
        target_id=target_id,
        revision=0,
        report_id=report["id"],
    )


def test_open_unapproved_progress_reports_the_rounds_net_change(
    project_root: Path,
) -> None:
    """Five open prenodes unapproved after r0, three after r1 → ``3 (-2 since r0)``.

    The count is the completion gate's own set; the delta measures it against
    that set as it stood when the previous round closed.
    """
    backend = _backend(project_root)
    # The author/critic split is grounded in the running composition, so the
    # loop's critic has to resolve for the datum to name one.
    compose_staffing(backend, "calculator")
    target_id = _active_target(backend)
    handles = []
    for index in range(5):
        result = backend.store.store_prenode(
            label_stem=f"p{index}",
            description="d",
            content="c",
            target=target_id,
            revision=0,
        )
        handles.append(result.node.label)

    # r0 judges all five SERIOUS: five unapproved open prenodes stand.
    _closed_critic_round(
        backend,
        target_id=target_id,
        round_=0,
        verdicts={handle: "SERIOUS" for handle in handles},
    )
    assert _entry(backend, target_id)["open_unapproved"] == {
        "count": 5,
        "delta": None,
        "since_round": None,
    }

    # r1 clears two of them.
    _closed_critic_round(
        backend,
        target_id=target_id,
        round_=1,
        verdicts={handles[0]: "NOISSUE", handles[1]: "NOISSUE"},
    )
    assert _entry(backend, target_id)["open_unapproved"] == {
        "count": 3,
        "delta": -2,
        "since_round": 0,
    }
