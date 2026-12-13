"""Any critic brief requires an integer ``round``, grounded in ``reviews``.

Only Calculator/Coder-family briefs used to force a ``round`` (via the
working-directory assignment); any other critic brief could carry ``round=None``,
producing NULL-round judgments that never close (``close_round_judgments``
requires an integer round), never derive APPROVED, and never fire
``awaiting_curation`` — silently. ``comm.write_brief`` now rejects a round-less
brief for ANY role-set the composed manifest resolves to a ``reviews``-declaring
role (here the induced ``digester-critic`` — not a working-directory family), and
with a round the loop closes and derives APPROVED normally.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from openphysics.mcp import comm_tools, graph_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project
from openphysics.store.product_judgments import Product

from tests.conftest import compose_staffing


def _node_id(backend: BackendService, label: str) -> int:
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT node_id FROM nodes WHERE label = ?", (label,)
        ).fetchone()
    assert row is not None, f"no node {label!r}"
    return int(row[0])


def _close(backend, brief, session):
    pinned = backend.store.get_communication(brief["id"])["payload"]
    result = comm_tools.write_report(
        backend, subagent_session_id=session, payload={
            "summary": f"{session} finished",
            **{name: [{"text": text, "checked": True} for text in pinned["resolved_" + name]]
               for name in ("success_criteria", "failure_modes")},
        },
    )
    assert "Report written:" in result, result


def test_non_calc_critic_brief_without_round_rejected_with_round_it_closes(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    # Staffing a digester induces its critic; digester-critic is grounded as a critic
    # by the role's `reviews: digester` declaration, not a name suffix — and it is
    # in neither working-directory family, the exact route left unguarded.
    backend.set_config(
        values={"digester.emit_prenodes": True, "digester.notes_enabled": False}, actor="human"
    )
    compose_staffing(backend, "digester")
    target = backend.store.target_create(
        label="Round-required fixture", deliverables=["a result"], state="ready"
    )

    # The author's loop: brief, bind, emit the prenode under review.
    comm_tools.write_brief(
        backend,
        role_set="digester",
        payload={
            "success_criteria": ["drafted the section"],
            "failure_modes": ["DO NOT pad the prose"],
        },
        target_label=target["id"],
        round=0,
    )
    author_brief = backend.store.list_communications(kind="brief")[0]
    comm_tools.get_brief(
        backend, brief_id=author_brief["id"], subagent_session_id="author"
    )
    graph_tools.graph_store_prenode(
        backend, label_stem="section_claim", description="d", content="c",
        subagent_session_id="author",
    )

    _close(backend, author_brief, "author")

    # A round-less digester-critic brief is rejected outright.
    text = comm_tools.write_brief(
        backend,
        role_set="digester-critic",
        payload={
            "success_criteria": ["reviewed the section"],
            "failure_modes": ["DO NOT rubber-stamp"],
        },
        target_label=target["id"],
    )
    assert "comm.write_brief rejected" in text
    assert re.search("review-loop brief.*integer.*round", text)

    # With an integer round, the loop runs and CLOSES: the judgment gets its
    # report_id stamped and the prenode derives APPROVED.
    comm_tools.write_brief(
        backend,
        role_set="digester-critic",
        payload={
            "success_criteria": ["reviewed the section"],
            "failure_modes": ["DO NOT rubber-stamp"],
        },
        target_label=target["id"],
        round=0,
    )
    critic_brief = next(
        row for row in backend.store.list_communications(kind="brief")
        if row["role_set"] == "digester-critic"
    )
    comm_tools.get_brief(
        backend, brief_id=critic_brief["id"], subagent_session_id="critic"
    )
    comm_tools.judge_prenode(
        backend,
        label="draft:SECTION_CLAIM",
        hash=backend.store.prenode_live_hash("draft:SECTION_CLAIM"),
        verdict="NOISSUE",
        feedback="reads correctly",
        subagent_session_id="critic",
    )
    # The whole work is judged beside the products; the report does not land
    # without it.
    completion = next(
        row
        for row in backend._open_product_approval_rows(
            target["id"], "digester-critic"
        )
        if row["kind"] == "target_completion"
    )
    comm_tools.judge_target_completion(
        backend, hash=completion["hash"], verdict="NOISSUE",
        feedback="the deliverable is met", subagent_session_id="critic",
    )
    _close(backend, critic_brief, "critic")

    critic_report = next(
        row for row in backend.store.list_communications(kind="report")
        if row["role_set"] == "digester-critic"
    )
    judgments = backend.store.list_product_judgments(
        product_ref="draft:SECTION_CLAIM"
    )
    assert judgments and judgments[0]["round"] == 0
    assert judgments[0]["report_id"] == critic_report["id"]

    node_id = _node_id(backend, "draft:SECTION_CLAIM")
    assert backend.store.is_critic_approved(
        product=Product.prenode(node_id=node_id), critic_role_set="digester-critic",
        verdict_threshold="WARNING",
    ) is True
    # The awaiting_curation signal's basis. Approval alone is not enough: the
    # prenode is only counted once its target completes, because curation waits
    # for the loop to conclude. Mid-loop the signal stays quiet rather than
    # pointing the Curator at work the promotion gate refuses.
    assert backend.store.count_approved_pending_curation_for_target(
        target_id=target["id"], verdict_threshold="WARNING"
    ) == 0
    from openphysics.workflow.transitions import inflight_to_completed

    inflight_to_completed.apply(backend.store, target["id"], actor="system")
    assert backend.store.count_approved_pending_curation_for_target(
        target_id=target["id"], verdict_threshold="WARNING"
    ) == 1


def test_writer_critic_requires_and_closes_its_authors_round(project_root):
    from tests.integration.workflow.test_revision_review_loop import Loop

    loop = Loop(ensure_project(project_root))
    loop.staff("writer")
    loop.close(loop.brief("writer", 0))
    assert re.search("review-loop brief.*integer.*round", loop.write("writer-critic", None))
    critic = loop.brief("writer-critic", 0)
    loop.judge(critic, "NOISSUE")
    report = loop.close(critic)
    judgment, = loop.b.store.list_product_judgments(product_ref=loop.tid)
    assert (judgment["round"], judgment["report_id"]) == (0, report)
