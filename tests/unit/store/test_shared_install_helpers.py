"""The owner helpers a sharing install coordinates (sharing.md §"Bulk helpers and their order").

The deletion helpers, the child-collection replace, the stable status a node
write keeps, the derived-state pass, and the `sessions` bump every session-row
insert makes (§"Preview validity").
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import ValidationError
from openphysics.sharing.families import family_for
from openphysics.sharing.types import CaptureContext
from openphysics.store import OpenPhysicsStore, ensure_project


FIELDS: dict[str, Any] = {
    "description": "a statement",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
    "actor": "human",
}


def _node(store: OpenPhysicsStore, label: str, target: str, **fields: Any) -> dict[str, Any]:
    store.store_node(label=label, content=fields.pop("content", label.lower()), target=target, **{**FIELDS, **fields})
    return _row(store, label)


def _row(store: OpenPhysicsStore, label: str) -> dict[str, Any]:
    with store.read_transaction() as conn:
        row = conn.execute("SELECT * FROM nodes WHERE label = ?", (label,)).fetchone()
    assert row is not None, label
    return dict(row)


def _edges(store: OpenPhysicsStore) -> set[tuple[str, str]]:
    with store.read_transaction() as conn:
        rows = conn.execute(
            "SELECT n.label, d.label FROM dependencies e JOIN nodes n ON n.node_id = e.node_id "
            "JOIN nodes d ON d.node_id = e.depends_on_node_id"
        ).fetchall()
    return {(row[0], row[1]) for row in rows}


def _revision(store: OpenPhysicsStore, key: str) -> int:
    return int(store.get_project_state_revision_snapshot()[key]["revision"])


def _verify(store: OpenPhysicsStore, label: str) -> None:
    store.judge_node(label=label, verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")


@pytest.fixture()
def store(tmp_path: Path) -> OpenPhysicsStore:
    return ensure_project(tmp_path / "project")


@pytest.fixture()
def goal(store: OpenPhysicsStore) -> str:
    return store.target_create(label="G", deliverables=["x"], actor="human")["id"]


# --- the sessions bump -------------------------------------------------------


def test_every_session_row_insert_bumps_sessions(store: OpenPhysicsStore) -> None:
    writers = [
        lambda: store.mark_turn_running(session_id="main-a"),
        lambda: store.mark_session_served_full_snapshot("main-b"),
        lambda: store.write_serve_cursor("main-c", revisions={}, settings={}),
        lambda: store.upsert_session_record({"session_id": "sess-d"}),
        lambda: store.upsert_delegation_events(
            [{"delegation_event_id": "deleg-1", "provider": "claude_code",
              "parent_session_id": "sess-e", "observed_at": "2026-01-01T00:00:00Z"}]
        ),
    ]
    for write in writers:
        before = _revision(store, "sessions")
        write()
        assert _revision(store, "sessions") > before


def test_a_turn_boundary_on_a_known_session_moves_liveness_alone(store: OpenPhysicsStore) -> None:
    store.mark_turn_running(session_id="main-a")
    store.mark_turn_idle(session_id="main-a")
    sessions, liveness = _revision(store, "sessions"), _revision(store, "liveness")

    store.mark_turn_running(session_id="main-a")
    store.write_serve_cursor("main-a", revisions={}, settings={})
    assert store.main_sessions_in_turn() == ["main-a"]
    store.mark_turn_idle(session_id="main-a")

    assert _revision(store, "sessions") == sessions
    assert _revision(store, "liveness") > liveness
    assert store.main_sessions_in_turn() == []


# --- what a node write keeps and replaces --------------------------------------


def test_a_node_write_replaces_its_child_collections_and_keeps_a_lock(
    store: OpenPhysicsStore, goal: str
) -> None:
    a = _node(store, "A", goal, tags=["t1", "t2"], assumptions=["one", "two"])
    b = _node(store, "B", goal, dependencies=["A"])
    _verify(store, "A")
    store.lock_node(label="A", actor="human")

    store.apply_shared_nodes([
        {**_unit(store, "node", a["uid"]), "tags": ["t1"], "node_assumptions": ["one"]},
        {**_unit(store, "node", b["uid"]), "dependencies": []},
    ])

    assert _row(store, "A")["status"] == "locked"
    assert _edges(store) == set()
    with store.read_transaction() as conn:
        assert [row[0] for row in conn.execute("SELECT tag FROM tags")] == ["t1"]
        assert [row[0] for row in conn.execute("SELECT assumption FROM node_assumptions")] == ["one"]


def _unit(store: OpenPhysicsStore, family: str, unit_id: str) -> dict[str, Any]:
    """One unit as its family publishes it and the install deserializes it."""
    serializer = family_for(family)
    context = CaptureContext(store=store, paths=store.paths)
    return dict(serializer.deserialize(serializer.serialize(context, unit_id)))


def _published(store: OpenPhysicsStore, family: str, unit_id: str) -> dict[str, Any]:
    """One unit as its family publishes it."""
    context = CaptureContext(store=store, paths=store.paths)
    return dict(family_for(family).serialize(context, unit_id))




def test_a_stage_write_replaces_its_products(store: OpenPhysicsStore, goal: str) -> None:
    draft = store.store_prenode(
        label_stem="bound", description="d", content="c", target=goal,
        role_set="calculator", actor="agent",
    )
    handle = draft.draft.draft_handle
    for label in ("P1", "P2"):
        store.store_node(label=label, content=label, draft_handle=handle, override_review=True, **FIELDS)
    with store.read_transaction() as conn:
        stage_uid = conn.execute(
            "SELECT uid FROM draft_handles WHERE draft_handle = ?", (handle,)
        ).fetchone()[0]
    stage = _unit(store, "stage", stage_uid)
    assert len(stage["products"]) == 2
    first = stage["products"][0]["resolved_node_uid"]

    store.apply_shared_stages([{**stage, "products": stage["products"][:1]}])

    with store.read_transaction() as conn:
        products = conn.execute(
            "SELECT resolved_node_uid FROM draft_resolution_targets WHERE draft_handle = ?", (handle,)
        ).fetchall()
    assert [row[0] for row in products] == [first]


# --- a held unit arriving under another local name ----------------------------


def _stage(store: OpenPhysicsStore, goal: str, stem: str, products: tuple[str, ...]) -> tuple[str, str]:
    """A Stage with ``products`` curated into it: ``(handle, uid)``."""
    handle = store.store_prenode(
        label_stem=stem, description="d", content="c", target=goal,
        role_set="calculator", actor="agent",
    ).draft.draft_handle
    for label in products:
        store.store_node(label=label, content=label, draft_handle=handle, override_review=True, **FIELDS)
    with store.read_transaction() as conn:
        uid = conn.execute(
            "SELECT uid FROM draft_handles WHERE draft_handle = ?", (handle,)
        ).fetchone()[0]
    return handle, uid


def _handles(store: OpenPhysicsStore) -> dict[str, str]:
    """``{stage uid: handle}``."""
    with store.read_transaction() as conn:
        return {row[0]: row[1] for row in conn.execute("SELECT uid, draft_handle FROM draft_handles")}


def _products_by_stage(store: OpenPhysicsStore) -> dict[str, list[str]]:
    """``{handle: [product labels in order]}``."""
    with store.read_transaction() as conn:
        rows = conn.execute(
            "SELECT draft_handle, resolved_label_snapshot FROM draft_resolution_targets "
            "ORDER BY draft_handle, sort_order"
        ).fetchall()
    out: dict[str, list[str]] = {}
    for handle, label in rows:
        out.setdefault(handle, []).append(label)
    return out


def test_a_stage_arriving_under_another_handle_takes_its_products_and_verdicts(
    store: OpenPhysicsStore, goal: str
) -> None:
    """A collaborator's install disambiguated the Stage's handle, and the
    result writes it back here: the product rows key on the handle and follow
    it; the verdicts on its prenode hold the Stage by `uid` and take the handle
    it is written under. The handle is a published field of the verdict, so
    `briefs` moves with it."""
    handle, uid = _stage(store, goal, "entropy bound", ("P1", "P2"))
    store.judge_product(
        product_kind="prenode", product_ref=handle, hash=store.prenode_live_hash(handle),
        critic_role_set="calculator-critic", verdict="MINOR", feedback="tighten it",
        round=0, target_id=goal, revision=0,
    )
    stage = _unit(store, "stage", uid)
    (verdict,) = _judgment_ids(store)
    assert _published(store, "product_judgment", verdict)["product_ref"] == uid
    briefs = _revision(store, "briefs")

    store.apply_shared_stages([{**stage, "draft_handle": f"{handle}_AB12CD"}])

    assert _handles(store) == {uid: f"{handle}_AB12CD"}
    assert _products_by_stage(store) == {f"{handle}_AB12CD": ["P1", "P2"]}
    with store.read_transaction() as conn:
        refs = [tuple(row) for row in conn.execute("SELECT product_ref, stage_uid FROM product_judgments")]
    assert refs == [(f"{handle}_AB12CD", uid)]
    # The verdict still names its Stage, so a later Push publishes it as the
    # Stage's rather than as a verdict on nothing held.
    assert _published(store, "product_judgment", verdict)["product_ref"] == uid
    assert _published(store, "product_judgment", verdict)["product_ref_snapshot"] == f"{handle}_AB12CD"
    assert _revision(store, "briefs") == briefs + 1


def _judgment_ids(store: OpenPhysicsStore) -> list[str]:
    with store.read_transaction() as conn:
        return [row[0] for row in conn.execute("SELECT judgment_id FROM product_judgments")]


def test_two_stages_exchange_handles_in_one_write(store: OpenPhysicsStore, goal: str) -> None:
    """With no verdict on either prenode, the exchange publishes no verdict
    change and `briefs` stays where it was."""
    first, first_uid = _stage(store, goal, "first", ("P1",))
    second, second_uid = _stage(store, goal, "second", ("P2",))
    briefs = _revision(store, "briefs")

    store.apply_shared_stages([
        {**_unit(store, "stage", first_uid), "draft_handle": second},
        {**_unit(store, "stage", second_uid), "draft_handle": first},
    ])

    assert _handles(store) == {first_uid: second, second_uid: first}
    assert _products_by_stage(store) == {second: ["P1"], first: ["P2"]}
    assert _revision(store, "briefs") == briefs


def test_two_nodes_exchange_labels_in_one_write(store: OpenPhysicsStore, goal: str) -> None:
    a = _node(store, "A", goal)
    b = _node(store, "B", goal, dependencies=["A"])

    store.apply_shared_nodes([
        {**_unit(store, "node", a["uid"]), "label": "B"},
        {**_unit(store, "node", b["uid"]), "label": "A", "dependencies": [a["uid"]]},
    ])

    assert _row(store, "B")["uid"] == a["uid"]
    assert _row(store, "A")["uid"] == b["uid"]
    assert _edges(store) == {("A", "B")}


def _graphs(store: OpenPhysicsStore) -> dict[str, str]:
    """``{graph uid: cluster_graph_id}``."""
    with store.read_transaction() as conn:
        return {row[0]: row[1] for row in conn.execute("SELECT uid, cluster_graph_id FROM cluster_graphs")}


def _clusters(store: OpenPhysicsStore) -> dict[str, tuple[str, str, str | None]]:
    """``{cluster uid: (cluster_id, cluster_graph_id, parent_cluster_id)}``."""
    with store.read_transaction() as conn:
        return {
            row[0]: (row[1], row[2], row[3])
            for row in conn.execute(
                "SELECT uid, cluster_id, cluster_graph_id, parent_cluster_id FROM cluster_nodes"
            )
        }


def _nest(store: OpenPhysicsStore, *, child: str, parent: str) -> None:
    """Give ``child`` a parent. No local writer takes one; an install does."""
    with store._write_transaction() as conn:
        conn.execute(
            "UPDATE cluster_nodes SET parent_cluster_id = ? WHERE cluster_id = ?",
            (parent, child),
        )


def test_a_cluster_graph_arriving_under_another_id_keeps_its_clusters(
    store: OpenPhysicsStore, goal: str
) -> None:
    _node(store, "N1", goal)
    store.store_cluster_node(cluster_id="cluster:c1", summary="s", member_ids=["N1"])
    ((graph_uid, graph_id),) = _graphs(store).items()
    ((cluster_uid, _),) = _clusters(store).items()

    store.apply_shared_cluster_graphs([
        {**_unit(store, "cluster_graph", graph_uid), "cluster_graph_id": f"{graph_id}_ab12cd"}
    ])

    assert _graphs(store) == {graph_uid: f"{graph_id}_ab12cd"}
    assert _clusters(store) == {cluster_uid: ("cluster:c1", f"{graph_id}_ab12cd", None)}


def test_two_cluster_graphs_exchange_ids_in_one_write(store: OpenPhysicsStore, goal: str) -> None:
    _node(store, "N1", goal)
    store.store_cluster_node(cluster_id="cluster:c1", summary="s", member_ids=["N1"])
    ((first_uid, first),) = _graphs(store).items()
    with store._write_transaction() as conn:
        conn.execute(
            "INSERT INTO cluster_graphs (cluster_graph_id, uid, label, created_at, updated_at) "
            "VALUES ('cluster_graph:other', 'cg-0000000000000002', 'Other', 't', 't')"
        )
    ((cluster_uid, _),) = _clusters(store).items()

    store.apply_shared_cluster_graphs([
        {**_unit(store, "cluster_graph", first_uid), "cluster_graph_id": "cluster_graph:other"},
        {**_unit(store, "cluster_graph", "cg-0000000000000002"), "cluster_graph_id": first},
    ])

    assert _graphs(store) == {first_uid: "cluster_graph:other", "cg-0000000000000002": first}
    assert _clusters(store) == {cluster_uid: ("cluster:c1", "cluster_graph:other", None)}


def test_a_cluster_arriving_under_another_id_keeps_the_clusters_nested_in_it(
    store: OpenPhysicsStore, goal: str
) -> None:
    _node(store, "N1", goal)
    store.store_cluster_node(cluster_id="cluster:outer", summary="o", member_ids=["N1"])
    store.store_cluster_node(cluster_id="cluster:inner", summary="i", member_ids=["N1"])
    _nest(store, child="cluster:inner", parent="cluster:outer")
    uids = {cluster_id: uid for uid, (cluster_id, _, _) in _clusters(store).items()}
    ((_, graph_id),) = _graphs(store).items()

    store.apply_shared_cluster_nodes([
        {**_unit(store, "cluster_node", uids["cluster:outer"]), "cluster_id": "cluster:outer_ab12cd"}
    ])

    assert _clusters(store) == {
        uids["cluster:outer"]: ("cluster:outer_ab12cd", graph_id, None),
        uids["cluster:inner"]: ("cluster:inner", graph_id, "cluster:outer_ab12cd"),
    }


def test_two_clusters_exchange_ids_in_one_write(store: OpenPhysicsStore, goal: str) -> None:
    _node(store, "N1", goal)
    store.store_cluster_node(cluster_id="cluster:outer", summary="o", member_ids=["N1"])
    store.store_cluster_node(cluster_id="cluster:inner", summary="i", member_ids=["N1"])
    _nest(store, child="cluster:inner", parent="cluster:outer")
    uids = {cluster_id: uid for uid, (cluster_id, _, _) in _clusters(store).items()}
    ((_, graph_id),) = _graphs(store).items()

    store.apply_shared_cluster_nodes([
        {**_unit(store, "cluster_node", uids["cluster:outer"]), "cluster_id": "cluster:inner"},
        {**_unit(store, "cluster_node", uids["cluster:inner"]), "cluster_id": "cluster:outer"},
    ])

    assert _clusters(store) == {
        uids["cluster:outer"]: ("cluster:inner", graph_id, None),
        uids["cluster:inner"]: ("cluster:outer", graph_id, "cluster:inner"),
    }


def test_a_cluster_unit_with_no_parent_leaves_the_row_unnested(
    store: OpenPhysicsStore, goal: str
) -> None:
    """The written row equals the written unit, its parent included."""
    _node(store, "N1", goal)
    store.store_cluster_node(cluster_id="cluster:outer", summary="o", member_ids=["N1"])
    store.store_cluster_node(cluster_id="cluster:inner", summary="i", member_ids=["N1"])
    _nest(store, child="cluster:inner", parent="cluster:outer")
    inner = next(uid for uid, (cluster_id, _, _) in _clusters(store).items() if cluster_id == "cluster:inner")

    unit = _unit(store, "cluster_node", inner)
    store.apply_shared_cluster_nodes([{**unit, "parent_cluster_id": None, "summary": "un-nested"}])

    assert _clusters(store)[inner][2] is None
    assert _unit(store, "cluster_node", inner)["parent_cluster_id"] is None


# --- what an import write keeps --------------------------------------------------


def test_an_imported_material_write_keeps_the_rows_machine_local_source(
    store: OpenPhysicsStore,
) -> None:
    """`origin` and `input_url` are local (data-model.md §Coverage): no unit
    carries them, so an update to an import this workspace made keeps them,
    while the published fields become the unit's."""
    store.set_onboarded_files([
        {"import_id": "imp-1111111111111111", "path": "openphysics-imports/a",
         "build_policy": "do_not_build", "origin": "/elsewhere/a"},
    ])
    store.set_onboarded_transcripts([
        {"import_id": "imp-2222222222222222", "share_url": "https://x/s",
         "input_url": "https://x/s?utm=local", "source": "claude", "status": "imported",
         "build_policy": "do_not_build", "title": "Before",
         "dir": "openphysics-imports/transcripts/c",
         "transcript": "openphysics-imports/transcripts/c/transcript.md",
         "raw": "openphysics-imports/transcripts/c/raw.json"},
    ])

    store.apply_shared_imported_materials([
        {"import_id": "imp-1111111111111111", "source": "copy",
         "root": "openphysics-imports/a", "build_policy": "buildable"},
        {"import_id": "imp-2222222222222222", "source": "share",
         "root": "openphysics-imports/transcripts/c", "build_policy": "buildable",
         "share_url": "https://x/s", "share_source": "claude", "title": "After"},
    ])

    assert store.get_onboarded_files() == [
        {"import_id": "imp-1111111111111111", "path": "openphysics-imports/a",
         "build_policy": "buildable", "origin": "/elsewhere/a"},
    ]
    (share,) = store.get_onboarded_transcripts()
    assert share["input_url"] == "https://x/s?utm=local"
    assert (share["build_policy"], share["title"], share["status"]) == ("buildable", "After", "imported")


# --- what a paper write keeps ----------------------------------------------------


_LITERATURE = {"buildable": "literature_entry", "do_not_build": "restricted_literature_entry"}


def _sender_row(tmp_path: Path, build_policy: str = "buildable", **fields: Any) -> dict[str, Any]:
    """The paper as a workspace holding it at tier 1 publishes it and the
    install deserializes it."""
    sender = ensure_project(tmp_path / "sender")
    sender.upsert_paper_metadata(
        {"arxiv_id": "2501.00001", "title": "Theirs", "authors": ["Ada"], "tier": 1,
         "build_policy": build_policy, **fields},
        actor="human",
    )
    return _unit(sender, _LITERATURE[build_policy], "arxiv:2501.00001")


@pytest.mark.parametrize(
    "tier", [None, 1, 2, 3], ids=["no-tier-key", "tier-1", "tier-2", "tier-3"]
)
@pytest.mark.parametrize("build_policy", ["buildable", "do_not_build"])
def test_a_paper_write_keeps_the_tier_and_the_fetched_columns_the_row_holds(
    store: OpenPhysicsStore, tmp_path: Path, build_policy: str, tier: int | None
) -> None:
    """A paper's `tier`, `main_tex` and `eq_index_status` are this workspace's
    own: a write on a row held at tier 2 keeps all three whatever the row's
    `tier` key holds, while the published fields become the unit's."""
    store.upsert_paper_metadata(
        {"arxiv_id": "2501.00001", "title": "Ours", "authors": ["Ada"], "relevance": "ours",
         "tier": 2, "main_tex": "main.tex", "eq_index_status": "ready",
         "build_policy": build_policy},
        actor="human",
    )
    helper = getattr(store, family_for(_LITERATURE[build_policy]).APPLY)
    row = {
        key: value
        for key, value in _sender_row(tmp_path, build_policy, relevance="theirs").items()
        if key != "tier"
    }
    if tier is not None:
        row["tier"] = tier

    helper([row])

    held = store.find_paper({"arxiv_id": "2501.00001"})
    assert (held["tier"], held["main_tex"], held["eq_index_status"]) == (2, "main.tex", "ready")
    assert (held["title"], held["relevance"]) == ("Theirs", "theirs")


@pytest.mark.parametrize("tier", [None, 2, 3], ids=["no-tier-key", "tier-2", "tier-3"])
def test_a_registered_paper_lands_at_tier_1_whatever_the_rows_tier_key_holds(
    store: OpenPhysicsStore, tmp_path: Path, tier: int | None
) -> None:
    """The helper reads no `tier` key of a row: a paper it registers takes the
    column's default."""
    row = {key: value for key, value in _sender_row(tmp_path).items() if key != "tier"}
    if tier is not None:
        row["tier"] = tier

    store.apply_shared_literature_entries([row])

    assert store.find_paper({"arxiv_id": "2501.00001"})["tier"] == 1


# --- deletions -----------------------------------------------------------------


def test_a_node_deletion_repairs_the_dependents_it_does_not_rewrite(
    store: OpenPhysicsStore, goal: str
) -> None:
    a = _node(store, "A", goal)
    _node(store, "KEPT", goal, dependencies=["A"])
    _node(store, "REWIRED", goal, dependencies=["A"])
    rewired = _row(store, "REWIRED")["uid"]

    store.delete_shared_nodes([a["uid"]], rewired=[rewired])

    assert _edges(store) == set()
    kept, other = _row(store, "KEPT"), _row(store, "REWIRED")
    assert (kept["flagged"], kept["flag_reason"]) == (1, "upstream deleted: A")
    assert other["flagged"] == 0
    operations = [row.operation for row in store.get_change_log(limit=20)]
    assert "delete" in operations


def test_a_goal_something_still_belongs_to_is_refused(store: OpenPhysicsStore, goal: str) -> None:
    _node(store, "A", goal)
    with pytest.raises(ValidationError, match=goal):
        store.delete_shared_goals([goal])


def test_the_row_deletions_remove_their_units(store: OpenPhysicsStore, goal: str) -> None:
    a = _node(store, "A", goal)
    store.annotate_node(label="A", content="a note", actor="human")
    with store.read_transaction() as conn:
        annotation = conn.execute("SELECT uid FROM node_annotations").fetchone()[0]
    store.upsert_session_record({"session_id": "sess-x"})
    store.stage_target_pending_edit(goal, fields={"deliverables": ["y"]}, actor="agent")

    store.delete_shared_node_annotations([annotation])
    store.delete_shared_goal_edit_proposals([goal])
    store.delete_shared_attribution_sessions(["sess-x"])
    store.delete_shared_nodes([a["uid"]])
    store.delete_shared_goals([goal])

    with store.read_transaction() as conn:
        for table in ("node_annotations", "nodes", "targets"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM agent_sessions WHERE session_id = 'sess-x'"
        ).fetchone()[0] == 0


def test_a_paper_deletion_returns_its_projection_folder(store: OpenPhysicsStore) -> None:
    row = store.upsert_paper_metadata(
        {"arxiv_id": "2501.00001", "title": "t", "authors": ["Ada"], "tier": 2}, actor="human"
    )
    assert store.delete_shared_literature_entries([{"arxiv_id": "2501.00001"}]) == (row["folder"],)
    assert store.find_paper({"arxiv_id": "2501.00001"}) is None


def test_an_imported_material_deletion_drops_its_manifest_row(store: OpenPhysicsStore) -> None:
    store.set_onboarded_files([
        {"import_id": "imp-1111111111111111", "path": "openphysics-imports/a", "build_policy": "buildable"},
        {"import_id": "imp-2222222222222222", "path": "openphysics-imports/b", "build_policy": "buildable"},
    ])
    store.delete_shared_imported_materials(["imp-1111111111111111"])
    assert [row["import_id"] for row in store.get_onboarded_files()] == ["imp-2222222222222222"]


def test_bump_revisions_refuses_an_unknown_key(store: OpenPhysicsStore) -> None:
    before = _revision(store, "graph")
    store.bump_revisions(["graph"])
    assert _revision(store, "graph") == before + 1
    with pytest.raises(ValidationError):
        store.bump_revisions(["no-such-key"])


# --- the derived-state pass ------------------------------------------------------


def test_the_derived_pass_stores_only_own_concerns(
    store: OpenPhysicsStore, goal: str
) -> None:
    _node(store, "A", goal)
    _node(store, "B", goal, dependencies=["A"])
    _node(store, "C", goal, dependencies=["B"])
    _node(store, "LONE", goal)
    a_unit = _unit(store, "node_assessment", _row(store, "A")["uid"])
    store.apply_shared_node_assessments([{**a_unit, "flagged": 1, "flag_reason": "wrong"}])

    store.apply_shared_derived_state(reason="r")

    for label in ("B", "C"):
        row = _row(store, label)
        assert (row["flagged"], row["flag_reason"]) == (0, None)
        assert store.get_node(label).node.flag_inherited_from == "A"
    assert _row(store, "LONE")["flagged"] == 0


def test_the_derived_pass_verifies_the_least_fixed_point(store: OpenPhysicsStore, goal: str) -> None:
    for label in ("A", "B", "C"):
        _node(store, label, goal, dependencies=[] if label == "A" else ["A" if label == "B" else "B"])
    for label in ("A", "B"):
        _verify(store, label)
    # A node the install writes arrives provisional; a stable row keeps
    # `verified` on the write, so model the fresh row the pass promotes.
    store.apply_shared_nodes([_unit(store, "node", _row(store, label)["uid"]) for label in ("A", "B")])
    with store.atomic_write_batch():
        for label in ("A", "B"):
            store.apply_shared_node_assessments([_unit(store, "node_assessment", _row(store, label)["uid"])])
    # A written node whose status the pass moves keeps the stamp its unit carried.
    stamp = _row(store, "B")["status_changed_at"]

    store.apply_shared_derived_state(written=[_row(store, "B")["uid"]], reason="r")

    assert [_row(store, label)["status"] for label in ("A", "B", "C")] == ["verified", "verified", "provisional"]
    assert _row(store, "B")["status_changed_at"] == stamp


def test_the_derived_pass_clears_a_stale_review_with_a_change_row(
    store: OpenPhysicsStore, goal: str
) -> None:
    _node(store, "A", goal)
    _verify(store, "A")
    uid = _row(store, "A")["uid"]

    store.apply_shared_derived_state(stale_reviews=[uid], reason="dependencies moved")

    row = _row(store, "A")
    assert (row["review_state"], row["status"]) == ("unreviewed", "provisional")
    (entry,) = store.get_change_log(limit=5, operations=["clear_review_pass"])
    assert entry.reason == "dependencies moved"


def test_the_identity_bind_bumps_sessions_only_where_it_changes_a_row(
    store: OpenPhysicsStore,
) -> None:
    """The every-turn `workflow.get_status` bind of an unchanged identity moves no
    revision a preview signs; a first bind, a role change and a supersession do."""
    before = _revision(store, "sessions")
    store.bind_main_session_role(session_id="main-a", role_set="orchestrator")
    first = _revision(store, "sessions")
    assert first > before

    store.bind_main_session_role(session_id="main-a", role_set="orchestrator")
    assert _revision(store, "sessions") == first

    store.bind_main_session_role(session_id="main-a", role_set="assistant")
    changed = _revision(store, "sessions")
    assert changed > first

    store.bind_main_session_role(session_id="main-b", role_set="assistant")
    assert _revision(store, "sessions") > changed
