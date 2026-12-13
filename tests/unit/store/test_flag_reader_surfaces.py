"""Outward flag readers and their statement and work bounds."""

import sqlite3

import pytest

from openphysics.errors import ConflictError

from openphysics.layout.projection import project_snapshot
from openphysics.layout.transport import default_options
from openphysics.sharing.families.node_assessment import FAMILY
from openphysics.sharing.types import CaptureContext
from openphysics.store import ensure_project


def _put(store, label, *parents):
    store.store_node(
        label=label, description=label, content="$x$", dependencies=list(parents),
        variables_introduced=[], variables_used=[], assumptions=[],
        actor="human", may_update=True,
    )


def _raise_flag(store, label):
    store.flag_node(label=label, reason=f"concern {label}", actor="human")


def test_guard_projection_links_proposals_and_sharing_read_the_live_flag(project_root) -> None:
    store = ensure_project(project_root)
    _put(store, "A")
    _put(store, "B", "A")
    _put(store, "C", "B")
    store.propose_node_edit(label="A", description="change A", rationale="test")
    store.propose_node_edit(label="C", description="change C", rationale="test")
    _raise_flag(store, "A")
    _raise_flag(store, "B")

    scene = project_snapshot(store.get_graph_view_snapshot(), default_options()).scene
    c = next(node for node in scene["nodes"] if node["label"] == "C")
    assert (c["flagged"], c["flag_source"], c["flag_source_label"], c["flag_reason"]) == (
        True, "inherited", "B", "upstream flagged: B"
    )
    (dependency,) = store.get_node_full("C").dependency_details
    (dependent,) = store.get_node_full("B").dependent_details
    assert (dependency.label, dependency.flagged, dependency.flag_reason) == ("B", True, "concern B")
    assert (dependent.label, dependent.flagged, dependent.flag_reason) == ("C", True, "upstream flagged: B")

    def cards():
        return {
            entry["subject"]: (entry["subject_flag"], entry["subject_flag_reason"])
            for entry in store.list_node_edit_proposals()
        }

    def concerns():
        with store.read_transaction() as conn:
            nodes = conn.execute("SELECT label, uid FROM nodes").fetchall()
            context = CaptureContext(store=store, paths=store.paths, connection=conn)
            statements = []
            conn.set_trace_callback(statements.append)
            try:
                result = {
                    row["label"]: FAMILY.serialize(context, row["uid"]).get("concern") for row in nodes
                }
            finally:
                conn.set_trace_callback(None)
            assert len(statements) == len(nodes)
            return result

    expected_concerns = {"A": {"reason": "concern A"}, "B": {"reason": "concern B"}, "C": None}
    assert cards() == {"A": ("direct", "concern A"), "C": ("inherited", None)}
    assert concerns() == expected_concerns
    with pytest.raises(ConflictError, match="C inherits its flag from B"):
        store.flag_node(label="C", flagged=False, actor="human")
    assert cards() == {"A": ("direct", "concern A"), "C": ("inherited", None)}
    assert concerns() == expected_concerns


def test_flagged_labels_select_only_the_matching_rows(project_root, monkeypatch) -> None:
    store = ensure_project(project_root)
    for label in ("A", "B", "C", "D"):
        _put(store, label)
    _raise_flag(store, "C")
    real_connect = store._connect
    statements = []
    rows = []

    def row_factory(cursor, values):
        rows.append(values)
        return sqlite3.Row(cursor, values)

    def connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        conn.set_trace_callback(statements.append)
        conn.row_factory = row_factory
        return conn

    monkeypatch.setattr(store, "_connect", connect)
    assert store.flagged_node_labels() == ["C"]
    assert len([sql for sql in statements if sql.lstrip().upper().startswith(("SELECT", "WITH"))]) == 1
    assert len(rows) == 1


def test_clear_skips_promotion_attempts_for_unreviewed_stamps(project_root, monkeypatch) -> None:
    store = ensure_project(project_root)
    _put(store, "A")
    for label in ("B", "C", "D"):
        _put(store, label, "A")
    _raise_flag(store, "A")
    store.judge_node(label="B", verdict="NOISSUE", feedback="checked", actor="human")

    original = store._verification_closure
    attempts = []

    def closure(graph, rows, candidates, is_flagged, trusted_statuses):
        attempts.append({rows[node_id]["label"] for node_id in candidates})
        return original(graph, rows, candidates, is_flagged, trusted_statuses)

    monkeypatch.setattr(store, "_verification_closure", closure)
    store.flag_node(label="A", flagged=False, actor="human")
    assert store.flagged_node_labels() == []
    assert attempts == [{"B"}]


def test_full_detail_derives_the_subject_and_both_link_lists_once(project_root, monkeypatch):
    store = ensure_project(project_root)
    _put(store, "A")
    _put(store, "B", "A")
    _put(store, "C", "B")
    _raise_flag(store, "A")
    original = store._connect
    queries = []

    def trace(*args, **kwargs):
        conn = original(*args, **kwargs)
        conn.set_trace_callback(queries.append)
        return conn

    monkeypatch.setattr(store, "_connect", trace)
    detail = store.get_node_full("B")
    assert detail.node.flag_inherited_from == "A"
    assert [link.flagged for link in detail.dependency_details + detail.dependent_details] == [True, True]
    assert sum("WITH RECURSIVE ancestors" in query for query in queries) == 1
    assert sum("json_extract(c.new_value, t.path) AS flag_member" in query for query in queries) == 1


def test_snapshot_reuses_the_dependency_rows_for_flags_and_labels(project_root, monkeypatch):
    store = ensure_project(project_root)
    _put(store, "TOP")
    _put(store, "B", "TOP")
    _put(store, "C", "TOP")
    _raise_flag(store, "TOP")
    connect = store._connect
    queries = []

    def trace(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_trace_callback(queries.append)
        return conn

    monkeypatch.setattr(store, "_connect", trace)
    rows = {node.label: node for node in store.get_graph_view_snapshot()["nodes"]}
    assert all(rows[label].dependencies == ["TOP"] and rows[label].flag_inherited_from == "TOP"
               for label in ("B", "C"))
    assert sum("FROM dependencies" in query for query in queries) == 1
    assert any("SELECT d.node_id, d.depends_on_node_id, n.label" in query for query in queries)


def test_reviewing_a_leaf_with_many_parents_does_not_reload_the_graph(project_root, monkeypatch):
    store = ensure_project(project_root)
    parents = [f"P{i}" for i in range(24)]
    for label in parents:
        _put(store, label)
        store.judge_node(label=label, verdict="NOISSUE", feedback="checked", actor="human")
    _put(store, "LEAF", *parents)
    connect = store._connect
    queries = []

    def trace(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_trace_callback(queries.append)
        return conn

    monkeypatch.setattr(store, "_connect", trace)
    assert store.judge_node(label="LEAF", verdict="NOISSUE", feedback="checked")["node"].status == "verified"
    assert sum("WITH RECURSIVE ancestors" in query for query in queries) <= 1
    assert "SELECT node_id, depends_on_node_id FROM dependencies" not in queries


def test_unlock_demotes_a_verified_chain_without_rederiving_each_ancestors_flags(project_root, monkeypatch):
    store = ensure_project(project_root)
    labels = [f"N{i}" for i in range(24)]
    for index, label in enumerate(labels):
        _put(store, label, *labels[max(0, index - 1):index])
    with store._write_transaction() as conn:
        conn.execute("UPDATE nodes SET status = 'verified', review_state = 'local_verified'")
        conn.execute("UPDATE nodes SET status = 'locked' WHERE label = 'N0'")
    _raise_flag(store, "N0")
    connect = store._connect
    queries = []

    def trace(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_trace_callback(queries.append)
        return conn

    monkeypatch.setattr(store, "_connect", trace)
    assert store.unlock_node(label="N0", actor="human").node.status == "provisional"
    assert sum("WITH RECURSIVE ancestors" in query for query in queries) <= 2
    assert all(
        node.status == "provisional" and node.review_state == "local_verified"
        for node in store.list_nodes()
    )
    assert store.get_node_full("N23").change_history[-1].reason == "upstream no longer verified: N22"


def test_review_promotion_verifies_pending_descendants_without_loading_other_components(project_root, monkeypatch):
    store = ensure_project(project_root)
    _put(store, "A")
    _put(store, "B", "A")
    _put(store, "C", "B")
    _put(store, "OTHER")
    with store._write_transaction() as conn:
        conn.execute("UPDATE nodes SET review_state = 'local_verified' WHERE label = 'OTHER'")
    for label in ("B", "C"):
        assert store.judge_node(label=label, verdict="NOISSUE", feedback="checked")["node"].status == "provisional"
    connect = store._connect
    queries = []

    def trace(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_trace_callback(queries.append)
        return conn

    monkeypatch.setattr(store, "_connect", trace)
    assert store.judge_node(label="A", verdict="NOISSUE", feedback="checked")["node"].status == "verified"
    assert "SELECT node_id, depends_on_node_id FROM dependencies" not in queries
    assert store.get_node("C").node.status == "verified"
    assert store.get_node("OTHER").node.status == "provisional"


def test_inbox_skips_the_clear_projection_for_tips_that_still_inherit(project_root, monkeypatch):
    store = ensure_project(project_root)
    _put(store, "TOP")
    _put(store, "TIP", "TOP")
    for label in ("TOP", "TIP"):
        store.judge_node(label=label, verdict="NOISSUE", feedback="checked", actor="human")
    _raise_flag(store, "TOP")
    _raise_flag(store, "TIP")
    store.store_node(label="TIP", content="$y$", actor="human", may_update=True)
    store.judge_node(label="TIP", verdict="NOISSUE", feedback="rechecked")
    monkeypatch.setattr(store, "_released_promotions", lambda *args: pytest.fail("unneeded promotion closure"))
    tips = {row.label: row.repair_pending for row in store.list_flag_tips()}
    assert tips == {"TOP": False, "TIP": False}


@pytest.mark.parametrize("release", ["clear", "review"])
def test_promotion_walk_stops_at_prenodes_but_crosses_a_stable_lock(project_root, release):
    store = ensure_project(project_root)
    _put(store, "A")
    _put(store, "D", "A")
    _put(store, "BLOCKED_LOCK", "D")
    _put(store, "BLOCKED", "BLOCKED_LOCK")
    _put(store, "STABLE_LOCK", "A")
    _put(store, "RELEASED", "STABLE_LOCK")
    with store._write_transaction() as conn:
        conn.execute("UPDATE nodes SET status = 'prenode' WHERE label = 'D'")
        conn.execute("UPDATE nodes SET status = 'locked' WHERE label LIKE '%LOCK'")
        conn.execute("UPDATE nodes SET review_state = 'local_verified' WHERE label IN ('BLOCKED', 'RELEASED')")
    if release == "clear":
        store.judge_node(label="A", verdict="NOISSUE", feedback="checked", actor="human")
        # Set the historical pending state after A's initial pass.
        with store._write_transaction() as conn:
            conn.execute("UPDATE nodes SET status = 'provisional' WHERE label IN ('BLOCKED', 'RELEASED')")
        _raise_flag(store, "A")
        store.flag_node(label="A", flagged=False, actor="human")
    else:
        store.judge_node(label="A", verdict="NOISSUE", feedback="checked", actor="human")
    assert store.get_node("RELEASED").node.status == "verified"
    assert store.get_node("BLOCKED").node.status == "provisional"


def test_inbox_dates_the_standing_flag_generation(project_root, monkeypatch):
    from openphysics.store import flags

    store = ensure_project(project_root)
    for label in ("A", "B"):
        _put(store, label)
    monkeypatch.setattr(flags, "utc_now", lambda: "2099-01-02T00:00:00Z")
    store.flag_node(label="A", reason="older concern", actor="human")
    monkeypatch.setattr(flags, "utc_now", lambda: "2024-01-02T00:00:00Z")
    store.flag_node(label="A", reason="standing concern", actor="human")
    monkeypatch.setattr(flags, "utc_now", lambda: "2024-01-03T00:00:00Z")
    store.flag_node(label="B", reason="standing concern", actor="human")
    assert {tip.label: tip.flagged_at for tip in store.list_flag_tips()} == {
        "A": "2024-01-02T00:00:00Z",
        "B": "2024-01-03T00:00:00Z",
    }


def test_batch_with_no_own_flags_skips_loading_an_overlay_graph(project_root, monkeypatch):
    from openphysics.store import node_writes

    store = ensure_project(project_root)
    _put(store, "A")
    _put(store, "B", "A")
    _put(store, "C", "A")
    monkeypatch.setattr(node_writes, "read_flag_graph", lambda *args: pytest.fail("unneeded graph load"))
    result = store.store_nodes_batch([
        {"label": "B", "dependencies": [], "may_update": True},
        {"label": "C", "dependencies": ["B"], "may_update": True},
    ], actor="human")
    assert [(node.label, node.dependencies, node.flagged) for node in result.nodes] == [
        ("B", [], False), ("C", ["B"], False),
    ]


def test_summary_rows_and_neighborhood_members_expose_both_flags(project_root):
    from openphysics.mcp import graph_tools
    from openphysics.service import BackendService

    store = ensure_project(project_root)
    _put(store, "TOP")
    _put(store, "MIDDLE", "TOP")
    _put(store, "LEAF", "MIDDLE")
    _raise_flag(store, "TOP")
    _raise_flag(store, "MIDDLE")
    backend = BackendService(project_root)

    summaries = {row["label"]: row for row in backend.browse_nodes(flagged=True)}
    assert summaries["MIDDLE"]["flag_source"] == "direct"
    assert summaries["MIDDLE"]["flag_inherited_from"] == "TOP"
    expected = "- MIDDLE [provisional] MIDDLE [FLAGGED: concern MIDDLE] [INHERITED FLAG FROM TOP]"
    assert expected in graph_tools.graph_get_nodes_by_status(backend, flagged=True).splitlines()
    assert expected in graph_tools.graph_get_neighborhood(backend, label="TOP").splitlines()
    link, = store.get_node_full("TOP").dependent_details
    assert (link.flag_source, link.flag_inherited_from) == ("direct", "TOP")
    note = graph_tools.graph_flag_node(backend, label="LEAF", verdict="MINOR", feedback="aside")
    assert "This verdict raised no flag. LEAF still inherits a flag from MIDDLE." in note
