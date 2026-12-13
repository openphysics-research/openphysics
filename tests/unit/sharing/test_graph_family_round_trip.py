"""Every graph family round-trips to identical canonical bytes.

Serialize each graph family over a fixture project, deserialize each unit, apply
it through its owner's `apply_shared_<plural>` helper into a second fresh
database, and serialize again: the two canonical-JSON byte strings must be equal.
That is the whole of the published-family contract — the field list of
data-model.md §"Published Unit Families", the `live` reference remapping of
§"Reference Classification", and the bulk-helper order of sharing.md
§"Installing Pull and Move Base" — exercised as one property. The families are
applied in the registry's `APPLY_ORDER`, which `materialize.py` and `install.py`
dispatch in.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

import pytest

from openphysics.sharing.families import (
    attribution_delegation,
    attribution_session,
    change_event,
    cluster_graph,
    cluster_node,
    communication,
    flag_event,
    goal,
    goal_edit_proposal,
    guidance_entry,
    node,
    node_annotation,
    node_assessment,
    node_edit_proposal,
    node_provenance,
    node_review_judgment,
    product_judgment,
    research_context,
    stage,
)
from openphysics.sharing.families import (
    APPLY_ORDER as REGISTRY_APPLY_ORDER,
    SETTINGS_FAMILIES as REGISTRY_SETTINGS_FAMILIES,
)
from openphysics.sharing.materialize import materialization_paths, materialize
from openphysics.sharing.types import CaptureContext
from openphysics.project import target_working_dir_name
from openphysics.store import OpenPhysicsStore, ensure_project
from openphysics.store.product_judgments import Product

pytestmark = pytest.mark.explicit_node_target


#: The graph families this module round-trips.
GRAPH_FAMILIES = (
    attribution_delegation,
    attribution_session,
    change_event,
    cluster_graph,
    cluster_node,
    communication,
    flag_event,
    goal,
    goal_edit_proposal,
    guidance_entry,
    node,
    node_annotation,
    node_assessment,
    node_edit_proposal,
    node_provenance,
    node_review_judgment,
    product_judgment,
    research_context,
    stage,
)

#: The graph families with a bulk helper, in the registry's apply order.
APPLY_ORDER = tuple(
    sorted(
        (m for m in GRAPH_FAMILIES if m.FAMILY.name not in REGISTRY_SETTINGS_FAMILIES),
        key=lambda m: REGISTRY_APPLY_ORDER.index(m.FAMILY.name),
    )
)

#: The one family with no bulk helper: it projects the settings file, which the
#: install writes in its `finishing` phase, outside the SQL transaction.
SETTINGS_FAMILIES = tuple(
    m for m in GRAPH_FAMILIES if m.FAMILY.name in REGISTRY_SETTINGS_FAMILIES
)


#: Each family's published field names, from data-model.md §"Published Unit
#: Families". A field travels only when its family's list names it, so the lists
#: are pinned here the way `test_physical_schema_contract.py` pins the columns of
#: that same contract: the serializer must emit exactly these, no more and no
#: fewer. A field a unit carries conditionally — `node_assessment.concern`, which
#: is present only on a direct flag — has to appear on at least one unit of the
#: fixture, so the fixture is what proves the conditional arm exists.
FIELD_LISTS: Mapping[str, tuple[str, ...]] = {
    "node": (
        "uid", "kind", "label", "description", "content", "notes",
        "paper_references", "dependencies", "tags", "variables_introduced",
        "variables_used", "assumptions", "target", "revision", "origin_role_set",
        "provenance_report", "origin_report", "author_user", "created_at",
        "created_by", "updated_at", "status_changed_at", "status_changed_by",
    ),
    "node_assessment": (
        "node", "locked", "review_state", "reviewed_at", "reviewed_by", "concern",
    ),
    "node_annotation": (
        "uid", "node", "content", "actor", "created_at", "updated_at",
    ),
    "node_provenance": (
        "uid", "node", "backend", "input", "output", "libraries", "session",
        "created_at",
    ),
    "flag_event": (
        "uid", "node", "action", "reason", "source_node", "actor", "author_user",
        "judgment", "created_at",
    ),
    "node_review_judgment": (
        "judgment_id", "node", "node_label_snapshot", "role_set", "actor",
        "author_user", "origin", "verdict", "suggested_diff", "feedback",
        "created_at",
    ),
    "product_judgment": (
        "judgment_id", "product_kind", "product_ref", "product_ref_snapshot",
        "node", "node_label_snapshot", "judged_hash", "round", "target",
        "revision", "brief", "report", "critic_role_set", "author_user",
        "verdict", "suggested_diff", "feedback", "created_at",
    ),
    "stage": (
        "uid", "handle", "prenode", "target", "revision", "resolution_state",
        "description", "resolution_note", "declared_dependencies", "products",
        "created_at", "updated_at", "resolved_at", "resolved_by",
    ),
    "goal": (
        "id", "label", "type", "deliverables", "suggested_stages",
        "suggested_nodes", "suggested_artifacts", "one_off_instructions",
        "make_plan_if_none_present", "state", "revision", "dependencies",
        "author_user", "created_at", "last_modified_at",
    ),
    "goal_edit_proposal": ("goal", "fields", "proposed_at", "actor"),
    "node_edit_proposal": (
        "uid", "subject", "subject_label_snapshot", "content", "description",
        "dependencies", "variables_introduced", "variables_used", "assumptions",
        "base_hash", "rationale", "proposer", "created_at",
    ),
    "communication": (
        "id", "kind", "target", "revision", "round", "role_set", "author_user",
        "payload", "provenance_ids", "brief", "created_at",
    ),
    "change_event": (
        "uid", "target_kind", "target", "target_label_snapshot", "node",
        "node_label_snapshot", "cascade_id", "cascade_anchor_label", "operation",
        "field", "old_value", "new_value", "reason", "actor", "author_user",
        "session", "attribution_status", "created_at",
    ),
    "attribution_session": (
        "session_id", "display_name", "session_kind", "brief",
        "staffing_snapshot_hash", "role_attribution",
        "role_attribution_confidence", "provider", "model", "started_at",
        "ended_at",
    ),
    "attribution_delegation": (
        "delegation_event_id", "provider", "parent_session", "child_session",
        "spawn_at", "observed_at", "provider_action", "prompt_hash",
        "requested_model", "requested_effort", "requested_context_policy",
        "inferred_roles", "inferred_targets", "inferred_deliverables",
        "confidence", "evidence_note",
    ),
    "guidance_entry": (
        "id", "title", "content", "enabled", "ordering", "author_kind",
        "author_role", "author_user", "tags", "created_at", "updated_at",
    ),
    "research_context": ("research_question", "conventions"),
    "cluster_graph": ("uid", "cluster_graph_id", "label", "created_at", "updated_at"),
    "cluster_node": (
        "uid", "cluster_id", "graph", "label", "summary", "members", "parent",
        "quality_warnings", "created_at", "updated_at",
    ),
}


def canonical(value: Any) -> bytes:
    """Canonical JSON: sorted keys, no insignificant whitespace, UTF-8."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


# --- the fixture project --------------------------------------------------


def build_fixture(root: Path):
    """A project carrying at least one unit of every family this unit owns.

    Every field the contract names is populated on at least one unit: a `null`
    round-trips whether or not the code that fills it is right, so a field left
    at its default proves nothing about the serializer or the helper that would
    carry it.
    """
    root.mkdir(parents=True, exist_ok=True)
    store = ensure_project(root)

    store.patch_config("research_question", "Does the horizon obey an area law?")
    store.patch_config("conventions", ["c = 1", "signature (-,+,+,+)"])
    # Two preference leaves and a machine-local one: the `change_event` rows they
    # log are the scope rule's two other arms.
    store.patch_config("workflow.labels_locked", False)
    store.patch_config("workflow.auto_guidance", True)
    store.patch_config("integration.transcript_reading", False)

    first = store.target_create(
        label="Horizon thermodynamics",
        deliverables=["a derivation"],
        suggested_stages=["derive the bound"],
        suggested_nodes=["ENTROPY_BOUND"],
        suggested_artifacts=["write-up/main.tex"],
        one_off_instructions=["cite the original paper"],
        state="ready",
        actor="human",
    )
    second = store.target_create(
        label="Follow-up checks",
        deliverables=["a check"],
        dependencies=[first["id"]],
        actor="human",
    )
    store.stage_target_pending_edit(
        second["id"], fields={"deliverables": ["a revised check"]}, actor="agent"
    )

    store.upsert_session_record(
        {
            "session_id": "sess-main",
            "display_name": "main thread",
            "session_kind": "main",
            "provider": "claude_code",
            "model": "opus",
            "role_attribution": "calculator",
            "role_attribution_confidence": "probable",
            "started_at": "2026-01-01T00:00:00Z",
            "ended_at": "2026-01-01T02:00:00Z",
            "staffing_snapshot": {"staff": [{"role_set": "calculator"}]},
        }
    )
    store.upsert_delegation_events(
        [
            {
                "delegation_event_id": "deleg-1",
                "provider": "claude_code",
                "parent_session_id": "sess-main",
                "child_session_id": "sess-child",
                "spawn_at": "2026-01-01T00:01:00Z",
                "observed_at": "2026-01-01T00:01:05Z",
                "provider_action": "Task",
                "prompt_hash": "abc123",
                "requested_model": "opus",
                "requested_effort": "high",
                "requested_context_policy": "fresh",
                "inferred_roles": ["calculator"],
                "inferred_targets": [first["id"]],
                "inferred_deliverables": ["a derivation"],
                "confidence": "probable",
                "evidence_note": "spawned from the main thread",
            }
        ]
    )
    brief = store.upsert_communication(
        kind="brief",
        target_id=first["id"],
        revision=0,
        round=0,
        role_set="calculator",
        payload={"instructions": "derive it"},
    )
    report = store.upsert_communication(
        kind="report",
        role_set="calculator",
        brief_id=brief["id"],
        payload={
            "summary": "derived",
            "artifacts": [{"ref": "calculations/horizon.1/run.py"}],
        },
    )
    store.upsert_communication(kind="relay", role_set="curator", payload={"note": "hi"})
    # `agent_sessions.brief_id`, which the session record itself never writes.
    # The subagent, not the main thread: binding a brief re-opens the session it
    # binds, and `sess-main` is the one carrying an `ended_at`.
    store.bind_active_brief(
        session_id="sess-child", brief_id=brief["id"], staffing_snapshot="[]"
    )

    store.store_node(
        label="AREA_LAW",
        description="the area law",
        content=r"S = A/4",
        tags=["horizon", "entropy"],
        variables_introduced=["S"],
        variables_used=["A"],
        assumptions=["stationarity"],
        notes="checked twice",
        paper_references=["arXiv:2501.00001:main.tex:12:eq:area"],
        target=first["id"],
        actor="human",
    )
    draft = store.store_prenode(
        label_stem="entropy bound",
        description="the bound",
        content=r"S \le A/4",
        dependencies=["AREA_LAW"],
        target=first["id"],
        role_set="calculator",
        actor="agent",
    )
    handle = draft.draft.draft_handle
    # The author's report, which curation carries onto each product as its
    # `origin_report_id` while the product's own link stays free.
    store.backfill_provenance_report_id(label=handle, report_id=report["id"])
    for label, content in (
        ("ENTROPY_BOUND", r"S \le A/4"),
        ("ENTROPY_BOUND_SATURATION", r"S = A/4 \iff \text{extremal}"),
    ):
        store.store_node(
            label=label,
            description="the bound",
            content=content,
            dependencies=["AREA_LAW"],
            variables_introduced=[],
            variables_used=["S", "A"],
            assumptions=[],
            draft_handle=handle,
            actor="human",
            override_review=True,
        )
    store.mark_draft_resolved(
        draft_handle=handle,
        resolution_state="resolved",
        note="both products curated in one pass",
        actor="human",
    )
    # A published product order that is not the order the rows were written in,
    # so ordering by `sort_order` is what the round trip holds to.
    _reorder_products(store, handle, {"ENTROPY_BOUND": 5, "ENTROPY_BOUND_SATURATION": 0})

    # A dependent, so the flag cast below cascades and the overlay travels as
    # `flag_event` rows with a source rather than as a second direct concern.
    store.store_node(
        label="COROLLARY",
        description="what the bound implies",
        content=r"A \ge 4S",
        dependencies=["ENTROPY_BOUND"],
        variables_introduced=[],
        variables_used=["S", "A"],
        assumptions=[],
        target=first["id"],
        actor="human",
    )
    store.store_node(
        label="VERIFIED_LEMMA",
        description="a lemma nothing depends on",
        content=r"A > 0",
        variables_introduced=[],
        variables_used=["A"],
        assumptions=[],
        target=first["id"],
        actor="human",
    )
    store.judge_node(
        label="VERIFIED_LEMMA",
        verdict="NOISSUE",
        feedback="stands",
        role_set="reviewer",
        actor="agent",
        session_id="sess-main",
    )

    store.annotate_node(label="AREA_LAW", content="a human note", actor="human")
    store.record_provenance(
        label="AREA_LAW",
        backend="python",
        input_text="1+1",
        output_text="2",
        libraries=["sympy"],
        session_id="sess-main",
    )
    store.upsert_communication(
        kind="relay",
        role_set="calculator",
        payload={"note": "the run behind the area law"},
        provenance_ids=[_provenance_id(store)],
    )
    store.backfill_provenance_report_id(label="AREA_LAW", report_id=report["id"])
    store.judge_node(
        label="AREA_LAW",
        verdict="NOISSUE",
        feedback="reads fine",
        role_set="reviewer",
        actor="agent",
        session_id="sess-main",
    )
    store.judge_node(
        label="ENTROPY_BOUND",
        verdict="SERIOUS",
        feedback="the bound is off",
        suggested_diff="- S \\le A/4\n+ S \\le A/4 + c",
        role_set="reviewer",
        actor="agent",
    )
    store.lock_node(label="AREA_LAW", actor="human")
    store.propose_node_edit(
        label="ENTROPY_BOUND",
        content=r"S \le A/4 + c",
        description="the bound with its constant",
        dependencies=["AREA_LAW"],
        variables_introduced=["c"],
        variables_used=["S", "A"],
        assumptions=["stationarity"],
        rationale="the constant is missing",
        proposer="agent",
    )

    critic = store.store_prenode(
        label_stem="second law",
        description="the second law",
        content=r"\delta S \ge 0",
        target=first["id"],
        role_set="calculator",
        actor="agent",
    )
    store.judge_product(
        product_kind="prenode",
        product_ref=critic.draft.draft_handle,
        hash=store.prenode_live_hash(critic.draft.draft_handle),
        critic_role_set="critic",
        verdict="MINOR",
        feedback="tighten the statement",
        suggested_diff="- \\delta S \\ge 0\n+ \\delta S \\ge 0 always",
        round=0,
        target_id=first["id"],
        revision=0,
        brief_id=brief["id"],
        report_id=report["id"],
    )

    # A verdict whose product is gone: the husk cleanup removes an abandoned
    # prenode and its Stage and leaves the evidence that judged it.
    abandoned = store.store_prenode(
        label_stem="third law",
        description="the third law",
        content=r"T \to 0",
        target=first["id"],
        role_set="calculator",
        actor="agent",
    )
    store.judge_product(
        product_kind="prenode",
        product_ref=abandoned.draft.draft_handle,
        hash=store.prenode_live_hash(abandoned.draft.draft_handle),
        critic_role_set="critic",
        verdict="FATAL",
        feedback="this does not follow",
        round=0,
        target_id=first["id"],
        revision=0,
        brief_id=brief["id"],
    )
    _delete_husk(store, abandoned.draft.draft_handle)

    store.propose_guidance_entries(
        [
            {
                "id": "guide-1",
                "title": "Units",
                "content": "keep c = 1",
                "tags": ["units"],
                "author_role": "calculator",
            }
        ],
        actor="agent",
    )

    store.ensure_default_cluster_graph()
    store.store_cluster_node(
        cluster_id="cluster:inner", summary="a nested cluster", member_ids=["AREA_LAW"]
    )
    store.store_cluster_node(
        cluster_id="cluster:horizon",
        summary="the horizon cluster",
        member_ids=["AREA_LAW", "ENTROPY_BOUND", "cluster:inner"],
        quality_warnings=[{"kind": "thin", "detail": "two members"}],
    )
    _nest_cluster(store, child="cluster:inner", parent="cluster:horizon")
    _record_inherited_flag_event(store, node="COROLLARY", source="ENTROPY_BOUND")

    # A literature subject for the `change_event` paper arm. The paper itself
    # travels in U5b's `literature_entry`, so the round trip seeds it on the
    # receiving side the way that family's helper will.
    store.upsert_paper_metadata(
        {
            "arxiv_id": "2501.00001",
            "title": "The original paper",
            "authors": ["A. Author"],
        },
        actor="human",
    )
    _judge_the_other_product_kinds(store, first["id"], brief["id"], report["id"])
    _stamp_author_user(store)
    return store


def _judge_the_other_product_kinds(store, goal: str, brief: str, report: str) -> None:
    """A verdict on each product kind a prenode is not: a write-up file, a code
    directory and the Goal's whole work, each at the product's live hash.

    The code directory is the Goal's working directory, named and stamped as the
    brief writer names and stamps one. Cast last, so the target-completion hash
    covers the Goal's final set of products and the fixture's later writes
    cannot move it.
    """
    write_up = store.paths.root / "write-up" / "horizon.tex"
    write_up.parent.mkdir(parents=True, exist_ok=True)
    write_up.write_text("\\section{The bound}\n", encoding="utf-8")
    code_ref = "code/" + target_working_dir_name(goal, 0, store.target_get(goal)["label"])
    code = store.paths.root / code_ref
    code.mkdir(parents=True, exist_ok=True)
    (code / "solver.py").write_text("print('S <= A/4')\n", encoding="utf-8")
    (code / ".openphysics-target").write_text(
        json.dumps({"target_id": goal, "revision": 0}), encoding="utf-8"
    )
    for kind, ref, critic, verdict in (
        ("file", "write-up/horizon.tex", "writer-critic", "NOISSUE"),
        ("directory", code_ref, "coder-critic", "WARNING"),
        ("target_completion", goal, "writer-critic", "MINOR"),
    ):
        store.judge_product(
            product_kind=kind,
            product_ref=ref,
            hash=store.live_product_hash(Product(kind=kind, ref=ref)),
            critic_role_set=critic,
            verdict=verdict,
            feedback=f"the {kind} as it stands",
            suggested_diff=f"- the {kind}\n+ the {kind}, tightened",
            round=0,
            target_id=goal,
            revision=0,
            brief_id=brief,
            report_id=report,
        )


def _provenance_id(store) -> str:
    """The one `provenance` row's local id, as a caller of the store would name it."""
    with store._connect() as conn:
        return str(conn.execute("SELECT provenance_id FROM provenance").fetchone()[0])


def _reorder_products(store, handle: str, orders: Mapping[str, int]) -> None:
    """Give a Stage's products a sort order of their own.

    Curation numbers them in the order it wrote them; a published order that
    differs from that is what makes `ORDER BY sort_order` load-bearing.
    """
    with store._write_transaction() as conn:
        for label, order in orders.items():
            conn.execute(
                "UPDATE draft_resolution_targets SET sort_order = ? "
                "WHERE draft_handle = ? AND resolved_label_snapshot = ?",
                (order, handle, label),
            )


def _delete_husk(store, handle: str) -> None:
    """Remove an abandoned prenode and its Stage, leaving the verdicts on it.

    What the target delete of U1b does. `product_judgments.product_ref` is a
    value with no foreign key, so the judgment survives its product.
    """
    with store._write_transaction() as conn:
        conn.execute("DELETE FROM draft_handles WHERE draft_handle = ?", (handle,))
        conn.execute("DELETE FROM nodes WHERE label = ?", (handle,))


def _record_inherited_flag_event(store, *, node: str, source: str) -> None:
    """Record the inherited flag `node` carries as a `flag_history` row.

    The overlay is already on the node — the cascade stamped it when `source` was
    flagged — but the live cascade records its fan-out as one `flag_cascade`
    change-log row rather than a flag event per node (`store/flags.py`
    `_ensure_flag`, the `cascade is not None and not becomes_tip` arm). So no
    writer populates `flag_history.source_node_id` today, and the column the
    `flag_event` family publishes as a `live` reference to a node would travel
    untested. This writes the row that column exists for.
    """
    with store._write_transaction() as conn:
        ids = {
            row["label"]: row["node_id"]
            for row in conn.execute("SELECT label, node_id FROM nodes")
        }
        row = conn.execute(
            "SELECT flag_reason, created_at FROM nodes WHERE label = ?", (node,)
        ).fetchone()
        conn.execute(
            """
            INSERT INTO flag_history (
                uid, node_id, action, reason, source_node_id, actor, created_at
            ) VALUES (?, ?, 'flagged', ?, ?, 'system', ?)
            """,
            (
                "flagev-inherited0001",
                ids[node],
                row["flag_reason"],
                ids[source],
                row["created_at"],
            ),
        )


#: The eight tables that publish `author_user`, which no writer populates today.
_AUTHOR_USER_TABLES = (
    "nodes",
    "targets",
    "communications",
    "product_judgments",
    "node_review_judgments",
    "flag_history",
    "project_guidance_entries",
    "change_log",
)


def _stamp_author_user(store, value: str = "rm") -> None:
    """Give every row that publishes `author_user` one."""
    with store._write_transaction() as conn:
        for table in _AUTHOR_USER_TABLES:
            conn.execute(f"UPDATE {table} SET author_user = ?", (value,))


def _nest_cluster(store, *, child: str, parent: str) -> None:
    """Give `child` a parent. No writer takes one yet; the column does."""
    with store._write_transaction() as conn:
        conn.execute(
            "UPDATE cluster_nodes SET parent_cluster_id = ? WHERE cluster_id = ?",
            (parent, child),
        )


def _paper_row(store) -> tuple:
    with store._connect() as conn:
        row = conn.execute(
            "SELECT arxiv_id, folder, title, added_at, updated_at FROM papers"
        ).fetchone()
        return tuple(row)


def _seed_paper(store, source_row: tuple) -> None:
    """Put the source's paper on the receiving side under a different row id.

    Raw SQL, as U5b's `papers` bulk helper will be: a receiving side's row id is
    its own, which is what makes the `change_event` paper subject travel as a
    citation identity rather than as a number.
    """
    arxiv_id, folder, title, added_at, updated_at = source_row
    with store._write_transaction() as conn:
        conn.execute(
            "INSERT INTO papers (arxiv_id, folder, title, authors_json, added_at, "
            "updated_at) VALUES ('9999.99999', 'placeholder', 'a local row', '[]', ?, ?)",
            (added_at, updated_at),
        )
        conn.execute(
            "INSERT INTO papers (arxiv_id, folder, title, authors_json, added_at, "
            "updated_at) VALUES (?, ?, ?, '[]', ?, ?)",
            (arxiv_id, folder, title, added_at, updated_at),
        )


def _copy_staffing_snapshots(source, destination) -> None:
    """Carry the local roster rows across.

    `staffing_snapshots` is local and no family carries it; an installed session
    binds to the receiving side's row for its published hash where one exists.
    """
    with source._connect() as conn:
        rows = conn.execute(
            "SELECT snapshot_hash, snapshot_json, first_recorded_at "
            "FROM staffing_snapshots"
        ).fetchall()
    with destination._write_transaction() as conn:
        for row in rows:
            conn.execute(
                "INSERT OR IGNORE INTO staffing_snapshots ("
                "snapshot_hash, snapshot_json, first_recorded_at) VALUES (?, ?, ?)",
                tuple(row),
            )


# --- capture and apply ----------------------------------------------------


def context_for(store, scope: tuple[str, ...] = ()) -> CaptureContext:
    return CaptureContext(store=store, paths=store.paths, scope=scope)


def capture(context: CaptureContext) -> dict[str, dict[str, Mapping[str, Any]]]:
    """Every unit of every family this unit owns, by family and unit id."""
    captured: dict[str, dict[str, Mapping[str, Any]]] = {}
    for module in APPLY_ORDER + SETTINGS_FAMILIES:
        family = module.FAMILY
        captured[family.name] = {
            unit_id: family.serialize(context, unit_id)
            for unit_id in family.unit_ids(context)
        }
    return captured


def apply(store, captured: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> None:
    """Install every captured family, in the contract's bulk-helper order."""
    with store.atomic_write_batch():
        for module in APPLY_ORDER:
            family = module.FAMILY
            rows = [
                family.deserialize(payload)
                for payload in captured[family.name].values()
            ]
            getattr(store, family.APPLY)(rows)
    # The settings leaves land outside the transaction, as the install's
    # `finishing` phase writes them.
    config = store.load_config()
    for module in SETTINGS_FAMILIES:
        family = module.FAMILY
        for payload in captured[family.name].values():
            config.update(family.deserialize(payload))
    store.save_config(config)


# --- the round trip -------------------------------------------------------


def install(
    tmp_path: Path, source, captured, *, with_roster: bool = True
):
    """A fresh project with `captured` installed, as a materialization is built.

    `staffing_snapshots` and `papers` are the receiving side's own: the roster is
    local and no family carries it, and a paper travels in U5b's
    `literature_entry`, so both are seeded here the way a real receiving side
    holds them.
    """
    destination = ensure_project(tmp_path / "destination")
    if with_roster:
        _copy_staffing_snapshots(source, destination)
    _seed_paper(destination, _paper_row(source))
    apply(destination, captured)
    return destination


@pytest.fixture()
def round_trip(tmp_path: Path):
    source = build_fixture(tmp_path / "source")
    captured = capture(context_for(source))
    destination = install(tmp_path, source, captured)
    return captured, capture(context_for(destination))


def test_every_family_captured_at_least_one_unit(round_trip) -> None:
    captured, _ = round_trip
    empty = sorted(name for name, units in captured.items() if not units)
    assert not empty, f"the fixture carries no unit of: {empty}"


@pytest.mark.parametrize(
    "family_name", [module.FAMILY.name for module in APPLY_ORDER + SETTINGS_FAMILIES]
)
def test_family_round_trips_to_identical_canonical_bytes(
    round_trip, family_name: str
) -> None:
    captured, reserialized = round_trip
    assert sorted(reserialized[family_name]) == sorted(captured[family_name]), (
        f"{family_name}: the installed unit ids differ from the captured ones"
    )
    for unit_id, payload in captured[family_name].items():
        assert canonical(reserialized[family_name][unit_id]) == canonical(payload), (
            f"{family_name} unit {unit_id} did not survive the round trip:\n"
            f"  captured:     {canonical(payload)!r}\n"
            f"  reserialized: {canonical(reserialized[family_name][unit_id])!r}"
        )


def test_live_references_travel_as_portable_identities(round_trip) -> None:
    """A published `live` reference is a portable identity, never a row id."""
    captured, _ = round_trip
    for unit in captured["node"].values():
        for dependency in unit["dependencies"]:
            assert dependency in captured["node"], dependency
    for unit in captured["node_annotation"].values():
        assert unit["node"] in captured["node"]
    for unit in captured["stage"].values():
        for product in unit["products"]:
            assert product["node"] in captured["node"]
    by_kind: dict[str, list[Mapping[str, Any]]] = {}
    for unit in captured["product_judgment"].values():
        by_kind.setdefault(unit["product_kind"], []).append(unit)
    assert set(by_kind) == {"prenode", "file", "directory", "target_completion"}
    live_stages = [
        unit["product_ref"] for unit in by_kind["prenode"] if unit["product_ref"]
    ]
    assert live_stages, "the fixture carries no judgment of a live Stage"
    for product_ref in live_stages:
        assert product_ref in captured["stage"]
    for unit in by_kind["target_completion"]:
        assert unit["product_ref"] in captured["goal"]
    # A path has no travel identity: it is published as the row recorded it.
    for unit in by_kind["file"] + by_kind["directory"]:
        assert unit["product_ref"] == unit["product_ref_snapshot"]
    for unit in captured["cluster_node"].values():
        assert unit["graph"] in captured["cluster_graph"]
        for member in unit["members"]:
            assert member in captured["node"] or member in captured["cluster_node"]
    parents = [
        unit["parent"] for unit in captured["cluster_node"].values() if unit["parent"]
    ]
    assert parents, "the fixture carries no nested cluster"
    for parent in parents:
        assert parent in captured["cluster_node"]


# --- the field lists ------------------------------------------------------


def test_the_field_list_pin_covers_every_family_this_unit_owns() -> None:
    assert sorted(FIELD_LISTS) == sorted(
        module.FAMILY.name for module in APPLY_ORDER + SETTINGS_FAMILIES
    )


@pytest.mark.parametrize(
    "family_name", [module.FAMILY.name for module in APPLY_ORDER + SETTINGS_FAMILIES]
)
def test_family_serializes_exactly_its_field_list(round_trip, family_name: str) -> None:
    """No more and no fewer: a field travels only when the list names it."""
    captured, _ = round_trip
    expected = set(FIELD_LISTS[family_name])
    emitted: set[str] = set()
    for unit_id, unit in captured[family_name].items():
        unknown = sorted(set(unit) - expected)
        assert not unknown, f"{family_name} unit {unit_id} emits undocumented {unknown}"
        emitted |= set(unit)
    assert emitted == expected, (
        f"{family_name} never emits {sorted(expected - emitted)}"
    )


def test_every_reference_row_names_a_published_field() -> None:
    """A `references` key is a field name or a path inside one."""
    import re

    for module in APPLY_ORDER + SETTINGS_FAMILIES:
        family = module.FAMILY
        for key in family.references:
            head = re.split(r"[.\[]", key, maxsplit=1)[0]
            assert head in FIELD_LISTS[family.name], (
                f"{family.name}.references names {key!r}, which is not a field"
            )


# --- the status inverse ---------------------------------------------------


def _statuses(store) -> dict[str, str]:
    with store._connect() as conn:
        return {
            row["label"]: row["status"]
            for row in conn.execute("SELECT label, status FROM nodes")
        }


def test_the_status_inverse_rebuilds_the_column_from_the_two_halves(
    tmp_path: Path,
) -> None:
    """`prenode` from the `node` unit's kind, `locked` from its assessment,
    `provisional` otherwise — and `verified` never, it being derived
    (sharing.md §"Bulk helpers and their order")."""
    source = build_fixture(tmp_path / "source")
    assert _statuses(source) == {
        "draft:ENTROPY_BOUND": "prenode",
        "draft:SECOND_LAW": "prenode",
        "AREA_LAW": "locked",
        "ENTROPY_BOUND": "provisional",
        "ENTROPY_BOUND_SATURATION": "provisional",
        "COROLLARY": "provisional",
        "VERIFIED_LEMMA": "verified",
    }

    destination = install(tmp_path, source, capture(context_for(source)))
    installed = _statuses(destination)
    assert installed["draft:ENTROPY_BOUND"] == "prenode"
    assert installed["draft:SECOND_LAW"] == "prenode"
    assert installed["AREA_LAW"] == "locked"
    assert installed["ENTROPY_BOUND"] == "provisional"
    # Derived, so the install writes the floor and the promotion closure raises
    # it again when the derived-state pass runs.
    assert installed["VERIFIED_LEMMA"] == "provisional"


def test_a_prenode_keeps_its_kind_against_a_locked_assessment(tmp_path: Path) -> None:
    """The cascade is ordered: the prenode arm is read before the lock arm."""
    source = build_fixture(tmp_path / "source")
    captured = capture(context_for(source))
    prenode_uid = next(
        unit["uid"] for unit in captured["node"].values() if unit["kind"] == "prenode"
    )
    captured = {
        **captured,
        "node_assessment": {
            unit_id: ({**unit, "locked": True} if unit["node"] == prenode_uid else unit)
            for unit_id, unit in captured["node_assessment"].items()
        },
    }
    destination = install(tmp_path, source, captured)
    with destination._connect() as conn:
        status = conn.execute(
            "SELECT status FROM nodes WHERE uid = ?", (prenode_uid,)
        ).fetchone()["status"]
    assert status == "prenode"


# --- the staffing placeholder ---------------------------------------------


#: The `snapshot_json` of a roster row this workspace does not hold, as the
#: contract's bulk-helper step 3 states it.
STAFFING_PLACEHOLDER_JSON = '{"unavailable": true}'


def test_a_session_without_its_roster_keeps_its_published_hash(
    tmp_path: Path,
) -> None:
    """The hash is a snapshot value and is written as carried (ruling R7). The
    roster is local and does not travel, so where no local row holds it the write
    inserts a placeholder row under that hash (sharing.md §"Installing Pull and
    Move Base")."""
    source = build_fixture(tmp_path / "source")
    captured = capture(context_for(source))
    published = {
        unit["session_id"]: unit["staffing_snapshot_hash"]
        for unit in captured["attribution_session"].values()
    }

    destination = install(tmp_path, source, captured, with_roster=False)
    with destination._connect() as conn:
        bound = {
            row["session_id"]: row["staffing_snapshot_hash"]
            for row in conn.execute(
                "SELECT session_id, staffing_snapshot_hash FROM agent_sessions"
            )
        }
        placeholders = {
            row["snapshot_hash"]: row["snapshot_json"]
            for row in conn.execute(
                "SELECT snapshot_hash, snapshot_json FROM staffing_snapshots"
            )
        }
        attribution = conn.execute(
            "SELECT role_attribution, role_attribution_confidence FROM agent_sessions "
            "WHERE session_id = 'sess-main'"
        ).fetchone()
    assert bound == published
    assert placeholders == {
        snapshot_hash: STAFFING_PLACEHOLDER_JSON
        for snapshot_hash in published.values()
    }
    # The imported session keeps the attribution its unit carried.
    assert attribution["role_attribution"] == "calculator"
    assert attribution["role_attribution_confidence"] == "probable"


@pytest.mark.parametrize("hash_value", [None, ""])
def test_a_session_unit_without_a_roster_hash_is_refused(hash_value) -> None:
    """The session row is written under the hash it carried, so a unit must
    carry one."""
    from openphysics.errors import ValidationError

    with pytest.raises(ValidationError, match="staffing_snapshot_hash"):
        attribution_session.FAMILY.deserialize(
            {
                "session_id": "sess-main",
                "display_name": None,
                "session_kind": "main",
                "brief": None,
                "staffing_snapshot_hash": hash_value,
                "role_attribution": None,
                "role_attribution_confidence": "unattributed",
                "provider": None,
                "model": None,
                "started_at": "2026-01-05T00:00:00Z",
                "ended_at": None,
            }
        )


def test_a_materialized_session_publishes_the_hash_it_arrived_with(
    workspace, register_families, publish, origin_store
) -> None:
    """A materialization's database is built fresh and holds no roster, so every
    session in it is one whose roster is not held there: it keeps its recorded
    hash, and a capture of the materialization publishes that hash again."""
    register_families(attribution_session.FAMILY)
    workspace.upsert_session_record(
        {
            "session_id": "sess-main",
            "session_kind": "main",
            "provider": "claude_code",
            "model": "opus",
            "started_at": "2026-01-05T00:00:00Z",
            "staffing_snapshot": [{"role_set": "calculator"}],
        }
    )
    with workspace._connect() as conn:
        recorded = conn.execute(
            "SELECT staffing_snapshot_hash FROM agent_sessions"
        ).fetchone()["staffing_snapshot_hash"]
    checkpoint_id = publish(context_for(workspace))

    materialization = materialize(origin_store, checkpoint_id, workspace.paths)

    paths = materialization_paths(Path(materialization.root))
    materialized = OpenPhysicsStore(paths)
    with materialized._connect() as conn:
        assert conn.execute(
            "SELECT staffing_snapshot_hash FROM agent_sessions"
        ).fetchone()["staffing_snapshot_hash"] == recorded
    context = CaptureContext(store=materialized, paths=paths)
    assert (
        attribution_session.FAMILY.serialize(context, "sess-main")[
            "staffing_snapshot_hash"
        ]
        == recorded
    )
    assert attribution_session.FAMILY.serialize(
        context, "sess-main"
    ) == attribution_session.FAMILY.serialize(context_for(workspace), "sess-main")


def test_a_session_binds_to_a_local_roster_when_it_holds_one(tmp_path: Path) -> None:
    source = build_fixture(tmp_path / "source")
    captured = capture(context_for(source))
    destination = install(tmp_path, source, captured)
    with destination._connect() as conn:
        bound = {
            row["session_id"]: row["staffing_snapshot_hash"]
            for row in conn.execute(
                "SELECT session_id, staffing_snapshot_hash FROM agent_sessions"
            )
        }
    for unit in captured["attribution_session"].values():
        assert bound[unit["session_id"]] == unit["staffing_snapshot_hash"]


# --- the change-log scope rule --------------------------------------------


def _config_subjects(store, scope: tuple[str, ...]) -> set[str]:
    context = context_for(store, scope)
    family = change_event.FAMILY
    return {
        unit["target"]
        for unit in (
            family.serialize(context, unit_id) for unit_id in family.unit_ids(context)
        )
        if unit["target_kind"] == "config"
    }


def test_a_config_change_row_follows_the_category_of_its_setting(
    tmp_path: Path,
) -> None:
    """A `change_event` travels only while the family carrying its subject is in
    scope (data-model.md §"Published Unit Families" / `change_event`)."""
    store = build_fixture(tmp_path / "source")
    assert _config_subjects(store, ()) == {"research_question", "conventions"}
    assert _config_subjects(store, ("preferences",)) == {
        "research_question",
        "conventions",
        "workflow.labels_locked",
        "workflow.auto_guidance",
    }
    # `integration` is local: no family carries it, at any scope.
    every_key = ("preferences", "restricted_literature", "presentation", "bookkeeping")
    assert "integration.transcript_reading" not in _config_subjects(store, every_key)


def test_a_paper_change_row_follows_its_papers_build_policy(tmp_path: Path) -> None:
    store = build_fixture(tmp_path / "source")
    store.upsert_paper_metadata(
        {
            "arxiv_id": "2502.00002",
            "title": "A paper not to build upon",
            "build_policy": "do_not_build",
        },
        actor="human",
    )

    def subjects(scope: tuple[str, ...]) -> set[str]:
        context = context_for(store, scope)
        family = change_event.FAMILY
        return {
            unit["target"]
            for unit in (
                family.serialize(context, unit_id)
                for unit_id in family.unit_ids(context)
            )
            if unit["target_kind"] == "paper"
        }

    assert subjects(()) == {"arxiv:2501.00001"}
    assert subjects(("restricted_literature",)) == {
        "arxiv:2501.00001",
        "arxiv:2502.00002",
    }


# --- the product-kind refusal --------------------------------------------


def test_a_product_judgment_of_an_unknown_kind_is_refused(tmp_path: Path) -> None:
    """Every product kind installs as itself; a kind outside the vocabulary names
    no product the ledger has a row shape for, and is refused before SQLite's
    CHECK would meet it."""
    from openphysics.errors import ValidationError

    source = build_fixture(tmp_path / "source")
    captured = capture(context_for(source))
    unit = next(iter(captured["product_judgment"].values()))
    row = product_judgment.FAMILY.deserialize({**unit, "product_kind": "notebook"})
    with pytest.raises(ValidationError, match="names product kind 'notebook'"):
        source.apply_shared_product_judgments([row])


def test_a_stage_watermark_travels_as_stored_not_as_the_product_now_hashes(
    tmp_path: Path,
) -> None:
    """Resolution hashes and explicit dirty markers both travel as stored.

    Capture does not refresh the saved hash or acknowledge the content edit.
    """
    from openphysics.store.product_judgments import node_unchained_hash

    source = build_fixture(tmp_path / "source")
    source.store_node(
        label="ENTROPY_BOUND",
        content=r"S \le A/4 + O(1)",
        may_update=True,
        actor="human",
        override_review=True,
    )
    with source.read_transaction() as conn:
        node_id = conn.execute(
            "SELECT node_id FROM nodes WHERE label = 'ENTROPY_BOUND'"
        ).fetchone()["node_id"]
        stored = conn.execute(
            "SELECT resolved_hash FROM draft_resolution_targets WHERE resolved_node_id = ?",
            (node_id,),
        ).fetchone()["resolved_hash"]
        live = node_unchained_hash(conn, node_id)
    assert stored is not None and stored != live
    assert source.stage_staleness()["draft:ENTROPY_BOUND"]["stale"] is True

    captured = capture(context_for(source))
    published = [
        product["resolved_hash"]
        for unit in captured["stage"].values()
        for product in unit["products"]
        if product["label_snapshot"] == "ENTROPY_BOUND"
    ]
    assert published == [stored]
    assert [
        product["content_dirty"]
        for unit in captured["stage"].values()
        for product in unit["products"]
        if product["label_snapshot"] == "ENTROPY_BOUND"
    ] == [True]

    destination = install(tmp_path, source, captured)
    assert destination.stage_staleness()["draft:ENTROPY_BOUND"]["stale"] is True


def test_each_product_kind_installs_as_itself(round_trip) -> None:
    """A file and a directory verdict keep their path, a target completion its
    Goal, and every verdict its hash: the install copies the snapshot and never
    recomputes it."""
    captured, reserialized = round_trip
    kinds = {
        unit["product_kind"]: unit
        for unit in reserialized["product_judgment"].values()
        if unit["product_kind"] != "prenode"
    }
    assert kinds["file"]["product_ref"] == "write-up/horizon.tex"
    assert kinds["directory"]["product_ref"] == "code/Horizon-thermodynamics.0"
    assert kinds["target_completion"]["product_ref"] in captured["goal"]
    for unit in kinds.values():
        assert unit["judged_hash"]
        assert unit["judged_hash"] == captured["product_judgment"][unit["judgment_id"]]["judged_hash"]


# --- what the registry reads ---------------------------------------------


@pytest.mark.parametrize("module", APPLY_ORDER + SETTINGS_FAMILIES)
def test_each_family_declares_what_the_registry_dispatches_on(module) -> None:
    from openphysics.sharing.families import (
        RESEARCH_STATE_FAMILIES,
        SHAPE_BY_FAMILY,
        UnitFamily,
    )

    family = module.FAMILY
    assert isinstance(family, UnitFamily)
    assert family.name in RESEARCH_STATE_FAMILIES
    assert family.category == "research_state"
    assert family.shape == SHAPE_BY_FAMILY[family.name] == "unit"
    assert module.APPLY == family.APPLY
    if family.APPLY is None:
        assert module in SETTINGS_FAMILIES
    else:
        assert family.APPLY.startswith("apply_shared_")


def test_every_bulk_helper_is_a_store_method() -> None:
    from openphysics.store import OpenPhysicsStore

    for module in APPLY_ORDER:
        assert callable(getattr(OpenPhysicsStore, module.FAMILY.APPLY))


# --- the upsert -----------------------------------------------------------


def _row_counts(store) -> dict[str, int]:
    tables = (
        "nodes", "dependencies", "tags", "node_variables", "node_assumptions",
        "targets", "communications", "agent_sessions", "delegation_events",
        "draft_handles", "draft_resolution_targets", "node_annotations",
        "provenance", "node_review_judgments", "flag_history",
        "product_judgments", "node_edit_proposals", "cluster_graphs",
        "cluster_nodes", "project_guidance_entries", "change_log",
    )
    with store._connect() as conn:
        return {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in tables
        }


def test_installing_the_same_material_twice_is_an_upsert(tmp_path: Path) -> None:
    """A portable identity is the same object, so the second write updates rather
    than duplicating (sharing.md §"Identity and labels")."""
    source = build_fixture(tmp_path / "source")
    captured = capture(context_for(source))
    destination = install(tmp_path, source, captured)
    once = _row_counts(destination)
    apply(destination, captured)
    twice = _row_counts(destination)

    assert twice == once
    assert capture(context_for(destination)) == captured


def test_install_replaces_the_own_concern_and_invalidates_the_token(tmp_path: Path) -> None:
    """An assessment can replace a concern without adding a flag event."""
    source = build_fixture(tmp_path / "source")
    captured = capture(context_for(source))
    destination = install(tmp_path, source, captured)
    flagged_uid = next(
        unit["node"] for unit in captured["node_assessment"].values() if "concern" in unit
    )
    label = next(node.label for node in destination.list_nodes() if node.uid == flagged_uid)
    old = destination.get_node_full(label).flag_token
    apply(destination, captured)
    detail = destination.get_node_full(label)
    assert detail.node.flag_reason == "the bound is off"
    assert detail.flag_token != old
    assert capture(context_for(destination)) == captured


# --- references this workspace cannot resolve -----------------------------


def test_a_required_node_reference_that_does_not_resolve_is_refused(
    tmp_path: Path,
) -> None:
    """An annotation and a dependency edge cannot be written without their node,
    and the material is substantive, so the write refuses rather than dropping it."""
    from openphysics.errors import ValidationError

    source = build_fixture(tmp_path / "source")
    captured = capture(context_for(source))

    annotation = node_annotation.FAMILY.deserialize(
        {**next(iter(captured["node_annotation"].values())), "node": "node-elsewhere"}
    )
    with pytest.raises(ValidationError, match="not in this workspace"):
        source.apply_shared_node_annotations([annotation])

    dependent = next(
        unit for unit in captured["node"].values() if unit["dependencies"]
    )
    with pytest.raises(ValidationError, match="not in this workspace"):
        source.apply_shared_nodes(
            [node.FAMILY.deserialize({**dependent, "dependencies": ["node-elsewhere"]})]
        )


def test_a_product_this_workspace_lacks_keeps_its_identity_on_the_row(
    tmp_path: Path,
) -> None:
    """`resolved_node_uid` is a stored value rather than a foreign key, so the
    resolution row still names its product with no local node to point at.

    The fabricated product carries its own label snapshot as well as its own
    identity: `(draft_handle, resolved_label_snapshot)` is a local name the plan
    disambiguates before the row reaches the helper, while `(draft_handle,
    resolved_node_uid)` is the identity the write upserts on (sharing.md
    §"Identity and labels").
    """
    source = build_fixture(tmp_path / "source")
    captured = capture(context_for(source))
    resolved = next(
        unit for unit in captured["stage"].values() if unit["products"]
    )
    row = stage.FAMILY.deserialize(
        {
            **resolved,
            "products": [
                {**product, "node": "node-elsewhere", "label_snapshot": "ELSEWHERE"}
                for product in resolved["products"]
            ],
        }
    )
    source.apply_shared_stages([row])

    with source._connect() as conn:
        product = conn.execute(
            "SELECT resolved_node_id, resolved_node_uid FROM "
            "draft_resolution_targets WHERE draft_handle = ?",
            (resolved["handle"],),
        ).fetchall()
    assert ("node-elsewhere", None) in {
        (str(item["resolved_node_uid"]), item["resolved_node_id"]) for item in product
    }


# --- the capture's one read transaction -----------------------------------


def test_a_serializer_reads_the_contexts_connection_when_it_carries_one(
    tmp_path: Path,
) -> None:
    """A Push reads the database inside one read transaction (sharing.md
    §"Capture"), so a context carrying that connection is what every serializer
    reads; the field is U4's to add to `CaptureContext`, and this is the seam."""
    import sqlite3
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class ContextWithConnection(CaptureContext):
        connection: sqlite3.Connection | None = None

    source = build_fixture(tmp_path / "source")
    plain = capture(context_for(source))

    with source.read_transaction() as connection:
        shared = ContextWithConnection(
            store=source, paths=source.paths, scope=(), connection=connection
        )
        assert capture(shared) == plain


# --- a verdict outlives its product ---------------------------------------


def test_a_judgment_whose_product_is_gone_travels_with_its_snapshot(
    tmp_path: Path,
) -> None:
    """`product_ref` is null once the Stage is gone and `product_ref_snapshot`
    says what the verdict was cast against (data-model.md §"Published Unit
    Families" / `product_judgment`). The husk cleanup of a target delete is what
    produces the state."""
    source = build_fixture(tmp_path / "source")
    captured = capture(context_for(source))
    orphan = next(
        unit
        for unit in captured["product_judgment"].values()
        if unit["product_kind"] == "prenode" and unit["product_ref"] is None
    )
    assert orphan["product_ref_snapshot"] == "draft:THIRD_LAW"
    assert orphan["node"] is None
    assert orphan["feedback"] == "this does not follow"

    destination = install(tmp_path, source, captured)
    with destination._connect() as conn:
        row = conn.execute(
            "SELECT product_ref, node_id FROM product_judgments "
            "WHERE judgment_id = ?",
            (orphan["judgment_id"],),
        ).fetchone()
    assert row["product_ref"] == "draft:THIRD_LAW"
    assert row["node_id"] is None


def test_a_judgment_of_a_live_stage_takes_the_handle_that_stage_carries_here(
    tmp_path: Path,
) -> None:
    """The live half is what an install writes: a Stage renamed on arrival is
    named by the handle it carries here, not by the one the sender recorded."""
    source = build_fixture(tmp_path / "source")
    captured = capture(context_for(source))
    judged = next(
        unit
        for unit in captured["product_judgment"].values()
        if unit["product_kind"] == "prenode" and unit["product_ref"] is not None
    )
    stage_uid = judged["product_ref"]
    renamed = {
        **captured,
        "stage": {
            unit_id: (
                {**unit, "handle": "draft:SECOND_LAW_AB12"}
                if unit["uid"] == stage_uid
                else unit
            )
            for unit_id, unit in captured["stage"].items()
        },
    }
    destination = install(tmp_path, source, renamed)
    with destination._connect() as conn:
        handle = conn.execute(
            "SELECT product_ref FROM product_judgments WHERE judgment_id = ?",
            (judged["judgment_id"],),
        ).fetchone()["product_ref"]
    assert judged["product_ref_snapshot"] == "draft:SECOND_LAW"
    assert handle == "draft:SECOND_LAW_AB12"


# --- ordering and the inherited overlay -----------------------------------


def test_a_stages_products_are_published_in_their_stored_order(round_trip) -> None:
    """Ordered by `sort_order`, which the fixture sets against the order the rows
    were written in."""
    captured, _ = round_trip
    resolved = next(
        unit for unit in captured["stage"].values() if len(unit["products"]) > 1
    )
    orders = [product["sort_order"] for product in resolved["products"]]
    assert orders == sorted(orders)
    assert [product["label_snapshot"] for product in resolved["products"]] == [
        "ENTROPY_BOUND_SATURATION",
        "ENTROPY_BOUND",
    ]


def test_an_inherited_flag_publishes_no_concern_and_installs_as_none(
    round_trip,
) -> None:
    """An inherited flag is a derived projection: the assessment of a node
    carrying one names no concern, and its `flag_event` names the source it was
    inherited from."""
    captured, reserialized = round_trip
    inherited = next(
        unit for unit in captured["flag_event"].values() if unit["source_node"]
    )
    assert inherited["source_node"] in captured["node"]
    assessment = captured["node_assessment"][inherited["node"]]
    assert "concern" not in assessment
    assert reserialized["flag_event"][inherited["uid"]]["source_node"] == (
        inherited["source_node"]
    )


def test_every_change_log_target_kind_is_classified_by_the_scope_rule() -> None:
    """A fifth `target_kind` would otherwise make its rows stop travelling in
    silence."""
    from openphysics.vocab import TARGET_KIND

    covered = set(change_event.ALWAYS_IN_SCOPE) | {"paper", "config"}
    assert covered == set(TARGET_KIND.members)


# --- references into another family's table -------------------------------
#
# A published reference whose column carries a foreign key follows the unit's own
# rule rather than SQLite's: a required one refuses with a message naming the
# unit, a nullable one becomes null and the row keeps its snapshots. A constraint
# failure inside the install's one transaction names neither unit nor family.


def _apply_unit(store, module, unit: Mapping[str, Any], **overrides: Any) -> None:
    row = module.FAMILY.deserialize({**unit, **overrides})
    getattr(store, module.FAMILY.APPLY)([row])


def _one(captured, family: str, predicate=lambda unit: True) -> Mapping[str, Any]:
    return next(unit for unit in captured[family].values() if predicate(unit))


@pytest.mark.parametrize(
    "family,overrides,query,key",
    [
        (
            "flag_event",
            {"judgment": "judgment-nope"},
            "SELECT judgment_id FROM flag_history WHERE uid = ?",
            "uid",
        ),
        (
            "communication",
            {"brief": "brief-nope", "target": "target-nope"},
            "SELECT brief_id, target_id FROM communications WHERE id = ?",
            "id",
        ),
        (
            "change_event",
            {"session": "sess-nope"},
            "SELECT session_id FROM change_log WHERE uid = ?",
            "uid",
        ),
        (
            "attribution_delegation",
            {"parent_session": "sess-nope", "child_session": "sess-nope-2"},
            "SELECT parent_session_id, child_session_id FROM delegation_events "
            "WHERE delegation_event_id = ?",
            "delegation_event_id",
        ),
        (
            "attribution_session",
            {"brief": "brief-nope"},
            "SELECT brief_id FROM agent_sessions WHERE session_id = ?",
            "session_id",
        ),
        (
            "node",
            {"provenance_report": "report-nope", "origin_report": "report-nope"},
            "SELECT provenance_report_id, origin_report_id FROM nodes WHERE uid = ?",
            "uid",
        ),
        (
            "product_judgment",
            {"target": "target-nope", "brief": "brief-nope", "report": "report-nope"},
            "SELECT target_id, brief_id, report_id FROM product_judgments "
            "WHERE judgment_id = ?",
            "judgment_id",
        ),
    ],
)
def test_a_nullable_reference_this_workspace_lacks_becomes_null(
    tmp_path: Path, family: str, overrides: Mapping[str, Any], query: str, key: str
) -> None:
    store = build_fixture(tmp_path / "source")
    captured = capture(context_for(store))
    module = next(m for m in APPLY_ORDER if m.FAMILY.name == family)
    unit = _one(captured, family, lambda unit: any(unit[f] for f in overrides))
    with store._connect() as conn:
        before = tuple(conn.execute(query, (unit[key],)).fetchone())
    assert any(value is not None for value in before), (
        f"the fixture's {family} unit names none of {sorted(overrides)}, so the "
        "write below would clear nothing"
    )

    _apply_unit(store, module, unit, **overrides)
    with store._connect() as conn:
        after = tuple(conn.execute(query, (unit[key],)).fetchone())
    assert all(value is None for value in after), after


@pytest.mark.parametrize("family", ["node", "stage"])
def test_a_required_goal_reference_that_does_not_resolve_is_refused(
    tmp_path: Path, family: str
) -> None:
    from openphysics.errors import ValidationError

    store = build_fixture(tmp_path / "source")
    captured = capture(context_for(store))
    module = next(m for m in APPLY_ORDER if m.FAMILY.name == family)
    with pytest.raises(ValidationError, match="not in this workspace"):
        _apply_unit(store, module, _one(captured, family), target="target-nope")
