"""Loop-exhausted escalation surfaces to the user, marked mechanically.

``max_rounds`` is a count of rounds and ``communications.round`` is 0-based, so
the budget's last round is index ``max_rounds - 1``. When a Critic writes that
round's report and an open prenode on the target is still not APPROVED,
``comm.write_report`` marks the report ``blocked`` with an exhaustion
``blocked_on`` — no orchestrator-authored report. The smart stat tool's
``recent_blockers`` slice (keyed on ``blocked``) surfaces it for the next
caller, and ``comm.search`` finds it for the Assistant.

The stuck set is the completion gate's predicate with this round counted as
closed, so the detection does not depend on the best-effort ``report_id``
back-link and a round that judged nothing still trips the cap.
"""
from __future__ import annotations

from pathlib import Path

from openphysics.mcp import comm_tools, graph_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project

from tests.conftest import compose_staffing


def _critic_report_row(
    backend: BackendService, *, target_id: str, round_: int
) -> dict:
    """The stored Critic report row for this (target, round).

    ``comm.write_report`` returns authored prose; the loop-exhaustion assertions
    read the backend-derived ``blocked`` / ``blocked_on`` from the canonical
    ``communications`` row instead of parsing the tool output."""
    for row in backend.store.list_communications(kind="report"):
        if (
            row["role_set"] == "calculator-critic"
            and row["target_id"] == target_id
            and row["round"] == round_
        ):
            return row
    raise AssertionError(f"no critic report for round {round_}")


def _critic_round(
    backend: BackendService, *, target_id: str, round_: int, label: str | None
) -> dict:
    """One Critic round via the MCP flow: get_brief -> judge_prenode -> write_report.

    ``label=None`` is the judge-nothing round: the Critic opens its brief and
    files its report without casting a single verdict — which the budget's last
    round is allowed to do, since the refusal is exempt there.
    """
    brief = backend.store.upsert_communication(
        kind="brief",
        role_set="calculator-critic",
        target_id=target_id,
        # `comm.write_brief` stamps the target's revision on every targeted
        # brief; the judgment rows and the gate's reads are scoped by it.
        revision=backend.store.target_get(target_id)["revision"],
        round=round_,
        payload={
            "success_criteria": ["reviewed the prenode"],
            "failure_modes": ["DO NOT skip the boundary check"],
        },
    )
    session = f"critic-r{round_}"
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id=session)
    if label is not None:
        comm_tools.judge_prenode(
            backend,
            label=f"draft:{label}",
            hash=backend.store.prenode_live_hash(f"draft:{label}"),
            verdict="SERIOUS",
            feedback=f"round {round_} still has a boundary issue",
            subagent_session_id=session,
        )
        # The whole work is judged beside the products: the prenode's boundary
        # issue is a defect in one step, not a failure of the deliverables.
        completion = next(
            row
            for row in backend._open_product_approval_rows(
                target_id, "calculator-critic"
            )
            if row["kind"] == "target_completion"
        )
        comm_tools.judge_target_completion(
            backend,
            hash=completion["hash"],
            verdict="NOISSUE",
            feedback="the deliverables are reachable once the boundary is fixed",
            subagent_session_id=session,
        )
    # Cover the brief's merged checklist (brief ∪ critic baseline), which
    # get_brief persisted on the brief payload — a real critic copies it.
    resolved = backend.store.get_communication(brief["id"])["payload"]
    comm_tools.write_report(
        backend,
        payload={
            "summary": f"r{round_} unresolved",
            "success_criteria": [
                {"text": text, "checked": True}
                for text in resolved.get("resolved_success_criteria")
                or ["reviewed the prenode"]
            ],
            "failure_modes": [
                {"text": text, "checked": True}
                for text in resolved.get("resolved_failure_modes")
                or ["I DID NOT skip the boundary check"]
            ],
        },
        subagent_session_id=session,
    )
    return _critic_report_row(backend, target_id=target_id, round_=round_)


def _author_prenode(
    backend: BackendService, *, target_id: str, label_stem: str, round_: int = 0
) -> None:
    """One author dispatch that emits a single prenode on the target."""
    author_brief = backend.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target_id,
        revision=backend.store.target_get(target_id)["revision"], round=round_,
        payload={"success_criteria": ["x"], "failure_modes": ["DO NOT y"]},
    )
    session = f"author-r{round_}"
    comm_tools.get_brief(backend, brief_id=author_brief["id"], subagent_session_id=session)
    graph_tools.graph_store_prenode(
        backend, label_stem=label_stem, description="d", content="x",
        subagent_session_id=session,
    )


def test_loop_exhausted_blocker_marked_and_surfaces(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    max_rounds = backend.store.load_config()["workflow"]["max_rounds"]
    assert max_rounds == 4

    target = backend.store.target_create(label="stuck-loop")
    # Author the prenode the critic will keep judging SERIOUS.
    _author_prenode(backend, target_id=target["id"], label_stem="stuck")

    # Rounds below the budget's last index: not yet at the cap → not marked blocked.
    for r in range(1, max_rounds - 1):
        report = _critic_round(backend, target_id=target["id"], round_=r, label="STUCK")
        assert report["payload"].get("blocked") is not True, f"round {r} marked early"

    # Round max_rounds-1 — the last round the budget buys — with the prenode
    # still SERIOUS → the backend marks the report blocked, no orchestrator report.
    final = _critic_round(
        backend, target_id=target["id"], round_=max_rounds - 1, label="STUCK"
    )
    assert final["payload"]["blocked"] is True
    assert "draft:STUCK" in final["payload"]["blocked_on"]
    assert str(max_rounds) in final["payload"]["blocked_on"]

    # No orchestrator-authored report exists; the blocker rode the Critic's report.
    orch_reports = [
        row for row in backend.store.list_communications(kind="report")
        if row["role_set"] == "orchestrator"
    ]
    assert orch_reports == []

    # The smart stat tool surfaces it in recent_blockers (keyed on blocked).
    status = backend.get_workflow_status()
    recent = status["subscriptions"]["recent_blockers"]["data"]["recent_blockers"]
    assert any(row["id"] == final["id"] for row in recent)
    surfaced = next(row for row in recent if row["id"] == final["id"])
    assert "draft:STUCK" in surfaced["blocked_on"]

    # comm.search finds the blocked report for the Assistant.
    found = backend.store.search_communications(kind="report", role_set="calculator-critic")
    assert any(row["id"] == final["id"] for row in found)


def test_judge_nothing_round_at_the_cap_still_trips_the_blocker(
    project_root: Path,
) -> None:
    """A cap round that judges nothing is still exhausted.

    The stuck set is every unapproved *open* prenode on the target, not only the
    ones this round judged, so the observed pathology — a round that mints and
    judges nothing while an older blocker stands — cannot slip past the cap.
    """
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    max_rounds = backend.store.load_config()["workflow"]["max_rounds"]

    target = backend.store.target_create(label="judge-nothing-loop")
    _author_prenode(backend, target_id=target["id"], label_stem="old")

    # r1 records the SERIOUS verdict that will still be standing at the cap.
    early = _critic_round(backend, target_id=target["id"], round_=1, label="OLD")
    assert early["payload"].get("blocked") is not True

    # The cap round judges nothing at all — no product_judgments row carries it.
    final = _critic_round(
        backend, target_id=target["id"], round_=max_rounds - 1, label=None
    )
    assert backend.store.list_product_judgments(
        critic_role_set="calculator-critic"
    ) and not [
        row
        for row in backend.store.list_product_judgments(
            critic_role_set="calculator-critic"
        )
        if row["round"] == max_rounds - 1
    ]
    assert final["payload"]["blocked"] is True
    assert "draft:OLD" in final["payload"]["blocked_on"]


def test_last_budgeted_round_is_max_rounds_minus_one(project_root: Path) -> None:
    """``max_rounds`` counts rounds; ``communications.round`` indexes them from 0.

    With ``max_rounds: 2`` the budget buys rounds 0 and 1, so round 0 is below
    the cap and round 1 is the last one — the round the exhaustion blocker rides.
    """
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    backend.store.patch_config("workflow.max_rounds", 2, actor="human")
    assert backend.store.load_config()["workflow"]["max_rounds"] == 2

    target = backend.store.target_create(label="two-round-budget")
    _author_prenode(backend, target_id=target["id"], label_stem="pin")

    first = _critic_round(backend, target_id=target["id"], round_=0, label="PIN")
    assert first["payload"].get("blocked") is not True

    last = _critic_round(backend, target_id=target["id"], round_=1, label="PIN")
    assert last["payload"]["blocked"] is True
    assert "Round cap reached (2/2)" in last["payload"]["blocked_on"]
