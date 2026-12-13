"""End-to-end brief → comm.get_brief → store_prenode → comm.write_report roundtrip.

Two scenarios cover the doc-spec orderings:

- *Realistic workflow*: the subagent creates prenodes during work (no
  report id available yet), then writes its report at the end.
  ``report.write`` back-links every prenode artifact's
  ``provenance_report_id`` to the report row it just produced
  (one-way: pre-existing provenance is preserved).
- *Explicit linkage*: the subagent passes an existing ``report_id`` to
  ``graph.store_prenode`` directly (e.g. a critic prenode tied to an
  earlier round's report). The explicit link survives a subsequent
  ``report.write`` from the same subagent.

Both exercise Layer 1 of the two-path attribution model so the
roundtrip is deterministic without needing the hook subprocess.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from openphysics.mcp import comm_tools, graph_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project

from tests.conftest import compose_staffing


def _seed_brief(
    backend: BackendService,
    *,
    target_label: str = "Compute kernel I",
    round_: int = 0,
) -> dict:
    target = backend.store.target_create(label=target_label)
    return backend.store.upsert_communication(
        kind="brief",
        role_set="calculator",
        target_id=target["id"],
        # Stamp the target's revision as comm.write_brief does, so the report
        # (which carries the brief's revision) matches the target's current
        # revision — the seeding shortcut otherwise stores revision=None on a
        # revision-0 target, a state the real dispatch path never produces.
        revision=target["revision"],
        round=round_,
        payload={
            "success_criteria": ["evaluated residue"],
            "failure_modes": ["DO NOT skip the boundary check"],
        },
    )


def _seed_file_artifact(
    backend: BackendService,
    project_root: Path,
    *,
    subagent_session_id: str,
    relative: str,
) -> None:
    (project_root / relative).parent.mkdir(parents=True, exist_ok=True)
    (project_root / relative).write_text("body", encoding="utf-8")
    backend.store.record_session_artifact(
        subagent_session_id=subagent_session_id,
        artifact_kind="file",
        artifact_ref=relative,
    )


def _covering_payload(backend: BackendService, brief_id: str) -> dict:
    """A report that covers the brief's merged checklist.

    ``comm.get_brief`` persists ``resolved_success_criteria`` /
    ``resolved_failure_modes`` (brief ∪ role baseline) on the brief; a real agent
    copies those into the report. Mirror that so the report satisfies the
    merged-coverage rule regardless of which baseline items the Calculator role
    carries."""
    payload = backend.store.get_communication(brief_id)["payload"]
    return {
        "summary": "computed kernel residue",
        "success_criteria": [
            {"text": text, "checked": True}
            for text in payload.get("resolved_success_criteria") or ["evaluated residue"]
        ],
        "failure_modes": [
            {"text": text, "checked": True}
            for text in payload.get("resolved_failure_modes")
            or ["I DID NOT skip the boundary check"]
        ],
    }


def _read_provenance(backend: BackendService, label: str) -> str | None:
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT provenance_report_id FROM nodes WHERE label = ?",
            (label,),
        ).fetchone()
    return row[0] if row is not None else None


def _read_attribution(
    backend: BackendService, label: str
) -> tuple[str | None, int | None, str | None]:
    """The prenode's ``(target_id, revision, origin_role_set)`` — the workflow
    attribution ``graph.store_prenode`` derives from the active brief."""
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT target_id, revision, origin_role_set FROM nodes WHERE label = ?",
            (label,),
        ).fetchone()
    return row if row is not None else (None, None, None)


def _latest_report_id(backend: BackendService) -> str:
    """Most-recently written report id, read from canonical state.

    ``comm.write_report`` now returns authored prose, so the roundtrip reads the
    id it needs from the ``communications`` table rather than parsing output."""
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT id FROM communications WHERE kind = 'report' "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        ).fetchone()
    assert row is not None, "no report row written"
    return row[0]


def _latest_judgment_id(backend: BackendService) -> str:
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT judgment_id FROM product_judgments "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        ).fetchone()
    assert row is not None, "no judgment row written"
    return row[0]


def _read_judgment_report_id(
    backend: BackendService, judgment_id: str
) -> str | None:
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT report_id FROM product_judgments WHERE judgment_id = ?",
            (judgment_id,),
        ).fetchone()
    return row[0] if row is not None else None


def test_realistic_workflow_prenode_before_report_back_links_on_report_write(
    project_root: Path,
) -> None:
    """Prenode created during work, then report at end → back-link."""

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")

    brief = _seed_brief(backend)
    comm_tools.get_brief(
        backend, brief_id=brief["id"], subagent_session_id="agent-A"
    )

    # During the run the subagent creates a prenode. No report exists
    # yet, so ``provenance_report_id`` is NULL.
    graph_tools.graph_store_prenode(
        backend,
        label_stem="kernel_residue",
        description="Residue at s=0",
        content="\\operatorname{Res}_{s=0} f(s)",
        subagent_session_id="agent-A",
    )
    assert _read_provenance(backend, "draft:KERNEL_RESIDUE") is None

    _seed_file_artifact(
        backend,
        project_root,
        subagent_session_id="agent-A",
        relative="notes/derivation.md",
    )

    comm_tools.write_report(
        backend,
        payload=_covering_payload(backend, brief["id"]),
        subagent_session_id="agent-A",
    )
    report_id = _latest_report_id(backend)

    assert _read_provenance(backend, "draft:KERNEL_RESIDUE") == report_id

    # The report's artifacts list includes the prenode so the link is
    # discoverable from either side.
    artifacts = backend.store.get_communication(report_id)["payload"]["artifacts"]
    assert {"kind": "prenode", "ref": "draft:KERNEL_RESIDUE"} in artifacts


def test_store_prenode_inherits_target_attribution_from_active_brief(
    project_root: Path,
) -> None:
    """A prenode created under a bound brief is target-attributed.

    Regression for the smoke-test gap: ``graph.store_prenode`` was omitted from
    both providers' Layer-1 PreToolUse matcher, so on Codex/Claude it ran with no
    injected ``subagent_session_id`` and every prenode landed with NULL
    ``target_id`` / ``revision`` / ``origin_role_set`` — which blocked the Curator
    (promotion inherits the prenode's target). Here the id is bound via
    ``comm.get_brief`` and passed to ``store_prenode``; the row must carry the
    brief's ``(target_id, revision)`` and the emitting ``role_set``.
    """

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")

    brief = _seed_brief(backend)
    comm_tools.get_brief(
        backend, brief_id=brief["id"], subagent_session_id="agent-A"
    )

    graph_tools.graph_store_prenode(
        backend,
        label_stem="kernel_residue",
        description="Residue at s=0",
        content="\\operatorname{Res}_{s=0} f(s)",
        subagent_session_id="agent-A",
    )

    target_id, revision, origin_role_set = _read_attribution(
        backend, "draft:KERNEL_RESIDUE"
    )
    assert target_id == brief["target_id"]
    assert revision == brief["revision"]
    assert origin_role_set == "calculator"


def test_explicit_provenance_report_id_on_store_prenode_survives_subsequent_report_write(
    project_root: Path,
) -> None:
    """Pre-existing provenance wins over the back-link.

    A critic-round prenode may be authored against an earlier report id;
    the back-link must not silently overwrite that attribution.
    """

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")

    brief_round0 = _seed_brief(backend, target_label="Round 0", round_=0)
    comm_tools.get_brief(
        backend, brief_id=brief_round0["id"], subagent_session_id="agent-A"
    )

    # Write a first report so we have a real id to link to.
    _seed_file_artifact(
        backend,
        project_root,
        subagent_session_id="agent-A",
        relative="notes/round0.md",
    )
    comm_tools.write_report(
        backend,
        payload=_covering_payload(backend, brief_round0["id"]),
        subagent_session_id="agent-A",
    )
    first_report_id = _latest_report_id(backend)

    # New round (different target so the upsert key differs): bind a
    # fresh brief and explicitly link the prenode to the earlier report.
    brief_round1 = _seed_brief(backend, target_label="Round 1", round_=0)
    comm_tools.get_brief(
        backend, brief_id=brief_round1["id"], subagent_session_id="agent-A"
    )
    graph_tools.graph_store_prenode(
        backend,
        label_stem="kernel_residue",
        description="Residue at s=0",
        content="\\operatorname{Res}_{s=0} f(s)",
        provenance_report_id=first_report_id,
        subagent_session_id="agent-A",
    )
    assert _read_provenance(backend, "draft:KERNEL_RESIDUE") == first_report_id

    _seed_file_artifact(
        backend,
        project_root,
        subagent_session_id="agent-A",
        relative="notes/round1.md",
    )
    comm_tools.write_report(
        backend,
        payload=_covering_payload(backend, brief_round1["id"]),
        subagent_session_id="agent-A",
    )
    second_report_id = _latest_report_id(backend)
    assert second_report_id != first_report_id

    # The prenode keeps its original provenance.
    assert _read_provenance(backend, "draft:KERNEL_RESIDUE") == first_report_id


def test_realistic_critic_workflow_judge_prenode_before_report_back_links_judgment_report_id(
    project_root: Path,
) -> None:
    """Critic judges prenodes during the run, then writes a round report
    at the end. The judgment row's ``report_id`` is NULL until
    ``report.write`` back-fills it to the report just produced.
    """

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")

    # A prenode the critic will judge — author it under a calculator
    # brief, then swap to the critic brief before judging.
    calc_brief = _seed_brief(backend, target_label="Critic-judged calc")
    comm_tools.get_brief(
        backend, brief_id=calc_brief["id"], subagent_session_id="agent-A"
    )
    graph_tools.graph_store_prenode(
        backend,
        label_stem="critic_target",
        description="Residue at s=0",
        content="\\operatorname{Res}_{s=0} f(s)",
        subagent_session_id="agent-A",
    )

    # Critic brief for the same target/round so the round-report identity
    # differs from the calculator's earlier report (different role).
    target = backend.store.list_communications(kind="brief")[0]["target_id"]
    critic_brief = backend.store.upsert_communication(
        kind="brief",
        role_set="calculator-critic",
        target_id=target,
        # As comm.write_brief does: a targeted brief carries the target's
        # revision, and the judgment rows it induces are scoped to it.
        revision=backend.store.target_get(target)["revision"],
        round=0,
        payload={
            "success_criteria": ["evaluated residue"],
            "failure_modes": ["DO NOT skip the boundary check"],
        },
    )
    comm_tools.get_brief(
        backend, brief_id=critic_brief["id"], subagent_session_id="agent-B"
    )

    comm_tools.judge_prenode(
        backend,
        label="draft:CRITIC_TARGET",
        hash=backend.store.prenode_live_hash("draft:CRITIC_TARGET"),
        verdict="MINOR",
        feedback="prose nit",
        subagent_session_id="agent-B",
    )
    judgment_id = _latest_judgment_id(backend)
    assert _read_judgment_report_id(backend, judgment_id) is None

    # The whole work is judged beside the products; a complete report does not
    # land without it.
    completion = next(
        row
        for row in backend._open_product_approval_rows(
            critic_brief["target_id"], "calculator-critic"
        )
        if row["kind"] == "target_completion"
    )
    comm_tools.judge_target_completion(
        backend, hash=completion["hash"], verdict="NOISSUE",
        feedback="the deliverables are met", subagent_session_id="agent-B",
    )

    _seed_file_artifact(
        backend,
        project_root,
        subagent_session_id="agent-B",
        relative="notes/critic_round.md",
    )
    written = comm_tools.write_report(
        backend,
        payload=_covering_payload(backend, critic_brief["id"]),
        subagent_session_id="agent-B",
    )
    assert "Report written" in written, written
    report_id = _latest_report_id(backend)

    assert _read_judgment_report_id(backend, judgment_id) == report_id
    # The report's artifacts list surfaces the judgment so the link is
    # discoverable from either side.
    artifacts = backend.store.get_communication(report_id)["payload"]["artifacts"]
    assert {"kind": "judgment", "ref": judgment_id} in artifacts


def test_critic_brief_backend_fills_author_report_id(project_root: Path) -> None:
    """comm.write_brief backend-fills a critic brief's author_report_id from the
    loop author's latest report on the target (#30), so the critic reads it via
    comm.get_report without a search.
    """
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")

    # Author dispatch + report.
    calc_brief = _seed_brief(backend, target_label="Author report target")
    target_id = calc_brief["target_id"]
    comm_tools.get_brief(backend, brief_id=calc_brief["id"], subagent_session_id="agent-A")
    _seed_file_artifact(
        backend, project_root, subagent_session_id="agent-A", relative="notes/calc.md"
    )
    comm_tools.write_report(backend, payload=_covering_payload(backend, calc_brief["id"]), subagent_session_id="agent-A")
    author_report_id = _latest_report_id(backend)

    # Critic dispatch via the real tool: author_report_id is backend-filled.
    comm_tools.write_brief(
        backend,
        role_set="calculator-critic",
        payload={
            "success_criteria": ["evaluated residue"],
            "failure_modes": ["DO NOT skip the boundary check"],
        },
        target_label=target_id,
        round=0,
    )
    critic_brief = backend.store.list_communications(
        kind="brief", target_id=target_id, role_set="calculator-critic"
    )[0]
    assert critic_brief["payload"]["author_report_id"] == author_report_id


def test_get_brief_names_suggested_nodes_end_to_end(
    project_root: Path,
) -> None:
    """Real store: the target's suggested_nodes arrive in the get_brief render
    as labels with the read pointer — no node bodies, and a label that no
    longer resolves is named like any other (the read reports it)."""

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")

    backend.store.store_node(
        label="PHI_FIELD", description="the field", content="$\\phi$ body",
        variables_introduced=[], variables_used=[], assumptions=[], actor="human",
    )
    target = backend.store.target_create(
        label="Compute kernel II", suggested_nodes=["PHI_FIELD", "GHOST"],
    )
    brief = backend.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"],
        revision=target["revision"], round=0,
        payload={
            "success_criteria": ["evaluated residue"],
            "failure_modes": ["DO NOT skip the boundary check"],
        },
    )

    rendered = comm_tools.get_brief(
        backend, brief_id=brief["id"], subagent_session_id="agent-N"
    )

    assert "Target nodes (read with `graph.get_nodes`): PHI_FIELD, GHOST" in rendered
    assert "$\\phi$ body" not in rendered


def test_get_brief_serves_the_targets_open_prenode_worklist_end_to_end(
    project_root: Path,
) -> None:
    """Real store, two rounds: the round-1 brief carries the target's open
    prenodes with the critic's standing judgment on each — the set
    ``graph.get_my_prenodes`` serves, in the author's hands before its first
    tool call, and in the critic's for the round it must judge."""

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")

    def _brief(role_set: str, *, round_: int) -> dict:
        return backend.store.upsert_communication(
            kind="brief", role_set=role_set, target_id=target_id,
            revision=revision, round=round_,
            payload={
                "success_criteria": ["evaluated residue"],
                "failure_modes": ["DO NOT skip the boundary check"],
            },
        )

    # Round 0: the author emits two prenodes under its brief.
    author_r0 = _seed_brief(backend, target_label="Worklist target", round_=0)
    target_id, revision = author_r0["target_id"], author_r0["revision"]
    opening = comm_tools.get_brief(
        backend, brief_id=author_r0["id"], subagent_session_id="agent-A"
    )
    # Nothing emitted yet: a target with no open prenodes gets no block.
    assert "Open prenodes" not in opening

    graph_tools.graph_store_prenode(
        backend, label_stem="kernel_residue", description="Residue at s=0",
        content="\\operatorname{Res}_{s=0} f(s)", subagent_session_id="agent-A",
    )
    graph_tools.graph_store_prenode(
        backend, label_stem="vacuum_energy", description="Vacuum energy density",
        content="\\rho_{vac}", subagent_session_id="agent-A",
    )
    _seed_file_artifact(
        backend, project_root, subagent_session_id="agent-A", relative="notes/r0.md"
    )
    comm_tools.write_report(
        backend, payload=_covering_payload(backend, author_r0["id"]),
        subagent_session_id="agent-A",
    )

    # Round 0 critic: judges one of the two and closes the round with its
    # report, which is what makes the judgment a closed-round one. A *complete*
    # report leaving the second unjudged is refused, so this one blocks on it —
    # the round still closes, and the author's next brief carries one prenode
    # under a verdict and one without.
    critic_r0 = _brief("calculator-critic", round_=0)
    comm_tools.get_brief(
        backend, brief_id=critic_r0["id"], subagent_session_id="agent-B"
    )
    comm_tools.judge_prenode(
        backend,
        label="draft:KERNEL_RESIDUE",
        hash=backend.store.prenode_live_hash("draft:KERNEL_RESIDUE"),
        verdict="SERIOUS",
        feedback="the contour is wrong",
        suggested_diff="close the contour in the lower half-plane",
        subagent_session_id="agent-B",
    )
    _seed_file_artifact(
        backend, project_root, subagent_session_id="agent-B", relative="notes/c0.md"
    )
    comm_tools.write_report(
        backend,
        payload={
            **_covering_payload(backend, critic_r0["id"]),
            "blocked": True,
            "blocked_on": "ran out of round before draft:VACUUM_ENERGY",
        },
        subagent_session_id="agent-B",
    )

    # Round 1: the re-briefed author reads its worklist off the brief.
    author_r1 = _brief("calculator", round_=1)
    rendered = comm_tools.get_brief(
        backend, brief_id=author_r1["id"], subagent_session_id="agent-C"
    )
    assert "Open prenodes on this target (2), whichever round emitted them:" in rendered
    assert (
        "  - draft:KERNEL_RESIDUE: Residue at s=0\n"
        "    latest critic verdict (calculator-critic r0): SERIOUS\n"
        "    feedback: the contour is wrong\n"
        "    suggested diff (independently verify it — do not paste):\n"
        "    close the contour in the lower half-plane\n"
        "  - draft:VACUUM_ENERGY: Vacuum energy density" in rendered
    )
    # The unjudged prenode's entry carries no verdict lines.
    assert rendered.partition("  - draft:VACUUM_ENERGY:")[2].count(
        "latest critic verdict"
    ) == 0

    # The critic judging round 1 gets the product worklist in place of the
    # author's block: every product of the revision, the hash it must pass back
    # with its verdict, and its own standing verdict on each.
    critic_r1 = _brief("calculator-critic", round_=1)
    critic_view = comm_tools.get_brief(
        backend, brief_id=critic_r1["id"], subagent_session_id="agent-D"
    )
    # The unjudged prenode and the target completion are this round's
    # obligation; the verdict that still counts carries forward in its own block.
    assert "Products to judge this round (2)" in critic_view
    assert "Standing (1)" in critic_view
    # The handle never appears twice: the product worklist replaces the block.
    assert "Open prenodes on this target" not in critic_view
    kernel_hash = backend.store.prenode_live_hash("draft:KERNEL_RESIDUE")
    assert f"draft:KERNEL_RESIDUE  —  {kernel_hash}  —  SERIOUS (round 0)" in critic_view
    to_judge, _, standing = critic_view.partition("Standing (")
    assert "draft:VACUUM_ENERGY" in to_judge
    assert "target-completion" in to_judge
    assert "draft:KERNEL_RESIDUE" in standing
    assert "none yet" in critic_view

    # A dispatch with no target has no round-start worklist to name.
    targetless = backend.store.upsert_communication(
        kind="brief", role_set="analyst", target_id=None, round=1,
        payload={"success_criteria": ["read the loop"], "failure_modes": ["DO NOT guess"]},
    )
    assert "Open prenodes" not in comm_tools.get_brief(
        backend, brief_id=targetless["id"], subagent_session_id="agent-E"
    )
