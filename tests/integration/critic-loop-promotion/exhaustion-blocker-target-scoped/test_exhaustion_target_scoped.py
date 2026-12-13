"""Round-exhaustion blocker is target-scoped and NULL-safe.

Both were defects in the exhaustion blocker's store query (since replaced by the
completion gate's own set, ``unapproved_products_for_target``) surfaced
through the critic report path (``comm.write_report`` →
``_mark_round_exhaustion_blocker``):

- **Cross-target leak.** Fresh targets share the initial revision, so before the fix a query
  filtered only on ``(critic_role_set, round, revision)`` returned *another*
  target's stuck prenodes. One target's exhausted round would then force-mark a
  different target's clean round report ``blocked``. The query is now scoped to
  the closing brief's ``target_id`` as well.
- **Null node id.** A judgment whose prenode was deleted carries ``node_id=NULL`` (the FK is
  ``ON DELETE SET NULL``). The critic that judged that prenode in the final round
  must still be able to write its round report; the query skips the NULL row
  instead of crashing on ``int(None)``.
"""
from __future__ import annotations

from pathlib import Path

from openphysics.mcp import comm_tools, graph_tools
from openphysics.service import BackendService, _card_ref
from openphysics.store.product_judgments import TARGET_COMPLETION_REF
from openphysics.store import ensure_project

from tests.conftest import compose_staffing


def _author_prenode(
    backend: BackendService, target_id: str, *, label_stem: str, session: str
) -> None:
    brief = backend.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target_id,
        # `comm.write_brief` stamps the target's revision on every targeted
        # brief; the judgment rows and the gate's reads are scoped by it.
        revision=backend.store.target_get(target_id)["revision"], round=0,
        payload={"success_criteria": ["x"], "failure_modes": ["DO NOT y"]},
    )
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id=session)
    graph_tools.graph_store_prenode(
        backend, label_stem=label_stem, description="d", content="c",
        subagent_session_id=session,
    )


def _critic_round(
    backend: BackendService,
    target_id: str,
    *,
    round_: int,
    handle: str,
    verdict: str,
    session: str,
    before_report=None,
) -> dict:
    """One critic round: get_brief -> judge -> (optional hook) -> write_report."""
    brief = backend.store.upsert_communication(
        kind="brief", role_set="calculator-critic", target_id=target_id,
        revision=backend.store.target_get(target_id)["revision"], round=round_,
        payload={"success_criteria": ["reviewed"], "failure_modes": ["DO NOT skip"]},
    )
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id=session)
    comm_tools.judge_prenode(
        backend,
        label=handle,
        hash=backend.store.prenode_live_hash(handle),
        verdict=verdict,
        feedback="v",
        subagent_session_id=session,
    )
    # The whole work is judged beside the products, so the round's report can
    # land; what the products score is the exhaustion question this module asks.
    completion = next(
        row
        for row in backend._open_product_approval_rows(
            target_id, "calculator-critic"
        )
        if row["kind"] == "target_completion"
    )
    comm_tools.judge_target_completion(
        backend, hash=completion["hash"], verdict="NOISSUE",
        feedback="the deliverables are reachable", subagent_session_id=session,
    )
    if before_report is not None:
        before_report()
    resolved = backend.store.get_communication(brief["id"])["payload"]
    comm_tools.write_report(
        backend,
        payload={
            "summary": f"round {round_}",
            "success_criteria": [
                {"text": t, "checked": True}
                for t in resolved.get("resolved_success_criteria") or ["reviewed"]
            ],
            "failure_modes": [
                {"text": t, "checked": True}
                for t in resolved.get("resolved_failure_modes") or ["I DID NOT skip"]
            ],
        },
        subagent_session_id=session,
    )
    for row in backend.store.list_communications(kind="report"):
        if (
            row["role_set"] == "calculator-critic"
            and row["target_id"] == target_id
            and row["round"] == round_
        ):
            return row
    raise AssertionError(f"no critic report for target {target_id} round {round_}")


def test_exhausted_target_does_not_block_other_targets_clean_report(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    cap = backend.store.load_config()["workflow"]["max_rounds"]

    ta = backend.store.target_create(label="Target A")
    tb = backend.store.target_create(label="Target B")
    _author_prenode(backend, ta["id"], label_stem="pa", session="author-a")
    _author_prenode(backend, tb["id"], label_stem="pb", session="author-b")

    # Target A exhausts the round cap with a stuck prenode → its report is blocked.
    report_a = _critic_round(
        backend, ta["id"], round_=cap, handle="draft:PA", verdict="SERIOUS",
        session="critic-a",
    )
    assert report_a["payload"]["blocked"] is True
    assert "draft:PA" in report_a["payload"]["blocked_on"]

    # Target B reaches the same round with an APPROVED prenode. Its report must NOT
    # be blocked by target A's stuck prenode (the target-scoping fix).
    report_b = _critic_round(
        backend, tb["id"], round_=cap, handle="draft:PB", verdict="NOISSUE",
        session="critic-b",
    )
    assert report_b["payload"].get("blocked") is not True
    assert "draft:PA" not in (report_b["payload"].get("blocked_on") or "")


def test_critic_report_survives_a_deleted_judged_prenode(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    cap = backend.store.load_config()["workflow"]["max_rounds"]

    target = backend.store.target_create(label="Deleted-prenode target")
    _author_prenode(backend, target["id"], label_stem="gone", session="author")

    # The critic judges the prenode SERIOUS in the final round, the abandoned
    # prenode is deleted (node_id → NULL on its judgment), and the critic then
    # writes its round report. The report path must not crash.
    report = _critic_round(
        backend, target["id"], round_=cap, handle="draft:GONE", verdict="SERIOUS",
        session="critic",
        before_report=lambda: backend.store.delete_node(
            label="draft:GONE", actor="human"
        ),
    )
    # The deleted prenode cannot be "stuck": it is gone from the judged set and
    # is not named. What the deletion does move is the work as a whole, which
    # lapses the round's own target-completion verdict — so the cap trips on
    # that, and the report is written cleanly either way.
    blocked_on = report["payload"].get("blocked_on") or ""
    assert "draft:GONE" not in blocked_on
    # The note reads the ref the way the attention card does: it reaches a
    # human through ``recent_blockers`` and the dashboard.
    assert _card_ref(TARGET_COMPLETION_REF) in blocked_on
