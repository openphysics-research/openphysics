from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import time
from pathlib import Path

import pytest

from openphysics.errors import ConflictError, NotFoundError, ValidationError
from openphysics.project import ProjectPaths
from openphysics.navigation import NavigationEngine, PrenodeQueueEntry
from openphysics.service import StoreNavigationView
from openphysics.store import ensure_project


def test_ensure_project_initializes_schema_and_context(project_root: Path) -> None:
    store = ensure_project(project_root)

    assert store.paths.db_path.exists()
    assert store.paths.config_path.exists()
    assert store.paths.project_guidance_path.exists()
    assert store.paths.wolfram_runtime_dir.exists()
    assert store.paths.generated_dir.exists()
    # The user's own read-only-to-agents notes home scaffolds at init.
    assert store.paths.user_notes_dir.exists()

    with sqlite3.connect(store.paths.db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        assert {
            "nodes",
            "draft_handles",
            "change_log",
            "project_state_revisions",
            "papers",
            "paper_authors",
            "paper_tags",
            "paper_old_folders",
            "communications",
            "targets",
            "paper_notes",
        } <= tables
        assert "work_plans" not in tables
        assert "session_briefs" not in tables
        communications_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(communications)").fetchall()
        }
        assert {
            "id",
            "kind",
            "target_id",
            "round",
            "role_set",
            "payload_json",
            "provenance_ids_json",
            "created_at",
        } <= communications_columns
        change_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(change_log)").fetchall()
        }
        assert {"id", "target_kind", "target_id", "target_label_snapshot"} <= change_columns
        revision_keys = {
            row[0] for row in conn.execute("SELECT revision_key FROM project_state_revisions").fetchall()
        }
        assert revision_keys == {
            "settings",
            "staffing",
            "guidance",
            "targets",
            "graph",
            "briefs",
            "cluster_graph",
            "literature",
            "adapter_bundle",
            "changes",
            "attention_ack",
            "liveness",
            "sessions",
            "presentation",
            "sharing_origins",
            "sharing_checkpoints",
            "sharing_draft",
        }

    graph = store.get_graph_index()
    assert graph.summary["total_stable_nodes"] == 0
    assert graph.summary["open_drafts"] == 0


def test_project_config_update_serializes_read_modify_write(project_root: Path) -> None:
    paths = ProjectPaths(project_root)
    paths.ensure_dirs()
    paths.save_config(paths.load_config())

    def increment() -> None:
        def update(config: dict) -> dict:
            probe = config.setdefault("concurrency_probe", {})
            value = int(probe.get("count", 0))
            time.sleep(0.01)
            probe["count"] = value + 1
            return config

        paths.update_config(update)

    threads = [threading.Thread(target=increment) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert paths.load_config()["concurrency_probe"]["count"] == 8
    assert list(paths.openphysics_dir.glob("config.json.*.tmp")) == []


def test_store_prenode_resolve_and_queue(project_root: Path, make_curatable) -> None:
    store = ensure_project(project_root)

    created = store.store_prenode(
        label_stem="tmp proof",
        description="Scratch derivation",
        content="Derived the coefficient semantically.",
        dependencies=[],
    )
    assert created.draft is not None
    assert created.draft.draft_handle == "draft:TMP_PROOF"
    # The prenode queue is derived in navigation; the store's part is
    # `list_drafts`.
    queue_engine = NavigationEngine(StoreNavigationView(store))
    queue = queue_engine.get_prenode_queue()
    assert len(queue) == 1
    assert isinstance(queue[0], PrenodeQueueEntry)
    assert queue[0].draft_handle == "draft:TMP_PROOF"
    assert queue[0].dependency_state == "ready"

    # Canonical promotion: create the stable node(s) with their originating
    # draft_handle (recorded eagerly as resolution targets), then finalize the
    # draft. A prenode may expand into more than one stable node (1:N).
    make_curatable(store, "draft:tmp proof")
    store.store_node(
        label="TMP_COEFF",
        description="coefficient",
        content=r"\alpha^2",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=["D = 4"],
        tags=["checkpoint"],
        draft_handle="draft:tmp proof",
    )
    store.store_node(
        label="TMP_LEMMA",
        description="lemma",
        content=r"\beta",
        variables_introduced=["beta"],
        variables_used=[],
        assumptions=[],
        draft_handle="draft:tmp proof",
    )
    store.mark_draft_resolved(
        draft_handle="draft:tmp proof",
        resolution_state="resolved",
    )

    for label in ("TMP_COEFF", "TMP_LEMMA"):
        detail = store.get_node(label)
        assert detail.node.label == label
        assert detail.node.status == "provisional"

    draft = store.get_node("draft:tmp proof")
    assert draft.resolution_state == "resolved"
    assert draft.target_labels == ["TMP_COEFF", "TMP_LEMMA"]

    # The resolved draft drops off the open prenode queue; the origin prenode is
    # soft-retired (still present, but filtered from prenode reads).
    assert queue_engine.get_prenode_queue() == []
    resolved_queue = queue_engine.get_prenode_queue(include_resolved=True)
    assert resolved_queue[0].resolution_state == "resolved"
    operations = [entry.operation for entry in store.get_change_log(limit=20)]
    assert "resolve_draft" in operations


def test_get_node_surfaces_draft_provenance_for_resolved_target(project_root: Path, make_curatable) -> None:
    """A resolved provisional node surfaces the draft it was resolved from.

    Regression: the node->draft reverse lookup must go through
    ``draft_resolution_targets`` (the 1:N resolution products), not the draft's
    ``origin_node_id``. The origin only ever points at the prenode husk, so
    before the fix ``get_node`` / ``get_node_full`` on a resolved target returned
    no draft provenance at all.
    """
    store = ensure_project(project_root)

    store.store_prenode(
        label_stem="tmp proof",
        description="Scratch derivation",
        content="Derived the coefficient.",
        dependencies=[],
    )
    for label, content in (("TMP_COEFF", r"\alpha^2"), ("TMP_LEMMA", r"\beta")):
        make_curatable(store, "draft:tmp proof")
        store.store_node(
            label=label,
            description="d",
            content=content,
            variables_introduced=[],
            variables_used=[],
            assumptions=[],
            draft_handle="draft:tmp proof",
        )
    store.mark_draft_resolved(
        draft_handle="draft:tmp proof",
        resolution_state="resolved",
    )

    detail = store.get_node("TMP_COEFF")
    assert detail.draft_handle == "draft:TMP_PROOF"
    assert detail.draft_resolution_state == "resolved"
    assert detail.draft_target_labels == ["TMP_COEFF", "TMP_LEMMA"]

    # get_node_full takes the same reverse-lookup path.
    full = store.get_node_full("TMP_LEMMA")
    assert full.draft_handle == "draft:TMP_PROOF"
    assert full.draft_target_labels == ["TMP_COEFF", "TMP_LEMMA"]


def test_draft_resolution_carries_origin_report_and_frees_provenance(
    project_root: Path, make_curatable) -> None:
    """The prenode's author report is carried onto each resolution target's
    ``origin_report_id`` (the derivation-evidence link), while the target's
    ``provenance_report_id`` is left free for the producing (Curator's) report to
    back-fill. The carry is write-once and logs an audit row."""
    store = ensure_project(project_root)
    target = store.target_create(label="Provenance fixture")
    report = store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target["id"],
        round=1,
        payload={"summary": "s"},
    )
    store.store_prenode(
        label_stem="p",
        description="d",
        content="c",
        provenance_report_id=report["id"],
    )
    for label in ("A", "B"):
        make_curatable(store, "draft:P")
        store.store_node(
            label=label,
            description="d",
            content="c",
            variables_introduced=[],
            variables_used=[],
            assumptions=[],
            draft_handle="draft:P",
        )
    store.mark_draft_resolved(
        draft_handle="draft:P",
        resolution_state="resolved",
    )
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT label, origin_report_id, provenance_report_id "
            "FROM nodes WHERE label IN ('A', 'B')"
        ).fetchall()
        # The author report is carried onto origin_report_id; provenance is freed.
        assert {row["label"]: row["origin_report_id"] for row in rows} == {
            "A": report["id"],
            "B": report["id"],
        }
        assert all(row["provenance_report_id"] is None for row in rows)
        # The carry is audited (parity with backfill_provenance_report_id).
        carries = conn.execute(
            "SELECT COUNT(*) AS n FROM change_log "
            "WHERE operation = 'carry_origin_report' AND field = 'origin_report_id'"
        ).fetchone()
        assert carries["n"] == 2


def test_curator_report_backfills_provenance_on_curated_node(
    project_root: Path, make_curatable) -> None:
    """With the author link on ``origin_report_id``, the producing report
    (the Curator's own closing report) can now back-fill ``provenance_report_id``
    on the node it minted — which the old carry blocked."""
    store = ensure_project(project_root)
    target = store.target_create(label="Curation fixture")
    author_report = store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"], round=1,
        payload={"summary": "author"},
    )
    store.store_prenode(
        label_stem="p", description="d", content="c",
        target=target["id"], revision=target["revision"],
        provenance_report_id=author_report["id"],
    )
    make_curatable(store, "draft:P")
    store.store_node(
        label="A", description="d", content="c",
        variables_introduced=[], variables_used=[], assumptions=[],
        draft_handle="draft:P",
    )
    store.mark_draft_resolved(draft_handle="draft:P", resolution_state="resolved")

    curator_report = store.upsert_communication(
        kind="report", role_set="curator", target_id=target["id"], round=1,
        payload={"summary": "curator"},
    )
    assert store.backfill_provenance_report_id(
        label="A", report_id=curator_report["id"]
    ) is True

    with store._connect() as conn:
        row = conn.execute(
            "SELECT origin_report_id, provenance_report_id FROM nodes WHERE label = 'A'"
        ).fetchone()
    assert row["origin_report_id"] == author_report["id"]  # derivation evidence
    assert row["provenance_report_id"] == curator_report["id"]  # producing report


def test_origin_report_carry_is_write_once(project_root: Path, make_curatable) -> None:
    """A target that already carries an ``origin_report_id`` is never
    overwritten by a second carry (per-column write-once guard)."""
    store = ensure_project(project_root)
    target = store.target_create(label="WriteOnce fixture")
    first = store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"], round=1,
        payload={"summary": "first"},
    )
    store.store_prenode(
        label_stem="p", description="d", content="c",
        provenance_report_id=first["id"],
    )
    make_curatable(store, "draft:P")
    store.store_node(
        label="A", description="d", content="c",
        variables_introduced=[], variables_used=[], assumptions=[],
        draft_handle="draft:P",
    )
    store.mark_draft_resolved(draft_handle="draft:P", resolution_state="resolved")

    # A second prenode resolving into the same stable node A must not overwrite
    # the already-carried origin link.
    second = store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"], round=2,
        payload={"summary": "second"},
    )
    store.store_prenode(
        label_stem="q", description="d", content="c",
        provenance_report_id=second["id"],
    )
    make_curatable(store, "draft:Q")
    store.store_node(
        label="A", description="d2", content="c2",
        variables_introduced=[], variables_used=[], assumptions=[],
        draft_handle="draft:Q", may_update=True,
    )
    store.mark_draft_resolved(draft_handle="draft:Q", resolution_state="resolved")

    with store._connect() as conn:
        row = conn.execute(
            "SELECT origin_report_id FROM nodes WHERE label = 'A'"
        ).fetchone()
    assert row["origin_report_id"] == first["id"]  # first carry wins


def test_backlink_raises_on_target_id_mismatch(project_root: Path) -> None:
    """Source-of-truth: a prenode emitted for target T whose back-linking report
    is for target T' raises, and the emission-time target_id is never overwritten."""
    store = ensure_project(project_root)
    t1 = store.target_create(label="T1")
    t2 = store.target_create(label="T2")
    store.store_prenode(
        label_stem="p", description="d", content="c", target=t1["id"]
    )
    # A report bound to a DIFFERENT target.
    report = store.upsert_communication(
        kind="report", role_set="calculator", target_id=t2["id"], round=1,
        payload={"summary": "s"},
    )
    with pytest.raises(ValidationError, match="emitted for target"):
        store.backfill_provenance_report_id(label="draft:P", report_id=report["id"])
    # The emission-time target_id survives; no provenance link was written.
    with store._connect() as conn:
        row = conn.execute(
            "SELECT target_id, provenance_report_id FROM nodes WHERE label = 'draft:P'"
        ).fetchone()
    assert row["target_id"] == t1["id"]
    assert row["provenance_report_id"] is None


def test_backlink_succeeds_on_matching_target_id(project_root: Path) -> None:
    """A matching target_id back-links cleanly (the normal path)."""
    store = ensure_project(project_root)
    t1 = store.target_create(label="T1")
    store.store_prenode(
        label_stem="p", description="d", content="c", target=t1["id"]
    )
    report = store.upsert_communication(
        kind="report", role_set="calculator", target_id=t1["id"], round=1,
        payload={"summary": "s"},
    )
    assert store.backfill_provenance_report_id(
        label="draft:P", report_id=report["id"]
    ) is True
    with store._connect() as conn:
        row = conn.execute(
            "SELECT provenance_report_id FROM nodes WHERE label = 'draft:P'"
        ).fetchone()
    assert row["provenance_report_id"] == report["id"]


def test_store_node_draft_handle_on_existing_node_records_without_retargeting(
    project_root: Path, make_curatable) -> None:
    """A draft resolving into a PRE-EXISTING stable node (the store_node update
    branch): the eager resolution-target row is recorded, and the node stays on
    the target it was created for — the emission-time target is the record of
    which loop produced the node, and a later Stage updating it does not move
    that."""
    store = ensure_project(project_root)
    home = store.target_create(label="Home of the existing node")
    stage_target = store.target_create(label="T")
    store.store_node(
        label="EXISTING",
        description="d",
        content="c",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        target=home["id"],
    )
    # A prenode emitted for the other target.
    store.store_prenode(
        label_stem="p", description="d", content="c", target=stage_target["id"]
    )
    # Resolve the draft into the EXISTING node (update branch, draft_handle passed).
    make_curatable(store, "draft:P")
    store.store_node(
        label="EXISTING",
        content="c2",
        draft_handle="draft:P",
        may_update=True,
    )
    store.mark_draft_resolved(draft_handle="draft:P", resolution_state="resolved")

    draft = store.get_node("draft:P")
    assert draft.resolution_state == "resolved"
    assert draft.target_labels == ["EXISTING"]
    with store._connect() as conn:
        row = conn.execute(
            "SELECT target_id FROM nodes WHERE label = 'EXISTING'"
        ).fetchone()
    assert row["target_id"] == home["id"]


def test_store_node_draft_handle_on_locked_node_raises_without_mutation(
    project_root: Path, make_curatable) -> None:
    """The editability check runs before the draft-handle target backfill and
    resolution-row insert, so resolving a draft onto a LOCKED node (otherwise
    unchanged payload) raises with zero mutation — no silent noop that stamps a
    resolution link onto an immutable node."""
    store = ensure_project(project_root)
    home = store.target_create(label="Home of the locked node")
    target = store.target_create(label="T")
    store.store_node(
        label="LOCKED", description="d", content="c",
        variables_introduced=[], variables_used=[], assumptions=[],
        target=home["id"],
    )
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="LOCKED", actor="human")  # -> verified (no deps)
    store.lock_node(label="LOCKED", actor="human")
    store.store_prenode(
        label_stem="p", description="d", content="c", target=target["id"]
    )
    make_curatable(store, "draft:P")

    with pytest.raises(ConflictError, match="Locked nodes are immutable"):
        store.store_node(
            label="LOCKED", draft_handle="draft:P", actor="human", may_update=True
        )

    with store._connect() as conn:
        resolution_rows = conn.execute(
            "SELECT COUNT(*) FROM draft_resolution_targets WHERE draft_handle = 'draft:P'"
        ).fetchone()[0]
        node = conn.execute(
            "SELECT status, target_id FROM nodes WHERE label = 'LOCKED'"
        ).fetchone()
    assert resolution_rows == 0
    assert node["status"] == "locked"
    assert node["target_id"] == home["id"]


def test_backfill_provenance_writes_change_log_row(project_root: Path) -> None:
    """The after-the-fact provenance back-link is an audited mutation."""
    store = ensure_project(project_root)
    t1 = store.target_create(label="T1")
    store.store_prenode(
        label_stem="p", description="d", content="c", target=t1["id"]
    )
    report = store.upsert_communication(
        kind="report", role_set="calculator", target_id=t1["id"], round=1,
        payload={"summary": "s"},
    )
    assert store.backfill_provenance_report_id(
        label="draft:P", report_id=report["id"]
    ) is True
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT operation, actor, field, old_value, new_value FROM change_log "
            "WHERE operation = 'backfill_provenance'"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["actor"] == "system"
    assert rows[0]["field"] == "provenance_report_id"
    assert rows[0]["old_value"] is None
    assert rows[0]["new_value"] == report["id"]


def test_store_prenode_ownership_backfill_writes_change_log_row(
    project_root: Path,
) -> None:
    """Adopting the emission-time loop identity onto a still-unowned prenode
    (first brief-bound re-emission) is an audited mutation."""
    store = ensure_project(project_root)
    target = store.target_create(label="T")
    # First emission carries no role_set (the human route): origin_role_set stays
    # NULL, so the prenode is targeted but unowned.
    store.store_prenode(
        label_stem="Q", description="d", content="c", target=target["id"]
    )
    # Re-emit under a brief; the loop's owner is adopted.
    store.store_prenode(
        label_stem="Q", description="d2", content="c2",
        target=target["id"], revision=target["revision"], role_set="calculator",
    )
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT operation, actor, field, new_value FROM change_log "
            "WHERE operation = 'adopt_ownership'"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["actor"] == "system"
    assert rows[0]["field"] == "origin_role_set"
    assert rows[0]["new_value"] == "calculator"


def test_rename_node_respects_label_lock_preserves_graph_and_audits(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.store_node(
        label="ROOT",
        description="Root checkpoint",
        content=r"\alpha",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
    )
    store.store_node(
        label="CHILD",
        description="Depends on root",
        content=r"\beta = \alpha",
        dependencies=["ROOT"],
        variables_introduced=["beta"],
        variables_used=["alpha"],
        assumptions=[],
    )

    with pytest.raises(ConflictError, match="Labels are locked"):
        store.rename_node(label="ROOT", new_label="RENAMED_ROOT")

    store.update_labels_locked(False)
    renamed = store.rename_node(label="root", new_label="renamed root")

    assert renamed.operation == "rename"
    assert renamed.node is not None
    assert renamed.node.label == "RENAMED_ROOT"
    with pytest.raises(NotFoundError):
        store.get_node("ROOT")
    assert store.get_node("RENAMED_ROOT").node.label == "RENAMED_ROOT"
    assert store.get_node("CHILD").node.dependencies == ["RENAMED_ROOT"]

    change = store.get_change_log(limit=1)[0]
    assert change.operation == "rename"
    assert change.node_label_snapshot == "RENAMED_ROOT"
    assert change.target_kind == "node"
    assert change.target_id == str(change.node_id)
    assert change.target_label_snapshot == "RENAMED_ROOT"
    assert change.old_value == "ROOT"
    assert change.new_value == "RENAMED_ROOT"
    assert change.actor == "human"

    noop = store.rename_node(label="RENAMED_ROOT", new_label="renamed root")
    assert noop.operation == "noop"
    with sqlite3.connect(store.paths.db_path) as conn:
        change_count = conn.execute(
            "SELECT COUNT(*) FROM change_log WHERE operation = 'rename'"
        ).fetchone()[0]
    assert change_count == 1


def test_rename_node_rejects_invalid_or_nonstable_targets(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.store_node(
        label="ROOT",
        description="Root checkpoint",
        content=r"\alpha",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
    )
    store.store_node(
        label="OTHER",
        description="Other checkpoint",
        content=r"\beta",
        variables_introduced=["beta"],
        variables_used=[],
        assumptions=[],
    )
    draft = store.store_prenode(
        label_stem="tmp proof",
        description="Scratch derivation",
        content="Semantic scratch.",
        dependencies=[],
    )
    assert draft.draft is not None
    store.update_labels_locked(False)

    with pytest.raises(ConflictError, match="already exists"):
        store.rename_node(label="ROOT", new_label="OTHER")
    with pytest.raises(ValidationError, match="normalize to a non-empty"):
        store.rename_node(label="ROOT", new_label="!!!")
    with pytest.raises(ValidationError, match="draft handles"):
        store.rename_node(label=draft.draft.draft_handle, new_label="STABLE_NAME")


def test_review_pass_auto_promotes_through_closure(project_root: Path) -> None:
    store = ensure_project(project_root)

    store.store_node(
        label="ROOT",
        description="Root checkpoint",
        content=r"\alpha",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
    )
    store.store_node(
        label="CHILD",
        description="Depends on root",
        content=r"\beta = \alpha^2",
        dependencies=["ROOT"],
        variables_introduced=["beta"],
        variables_used=["alpha"],
        assumptions=[],
    )

    child_review = store.judge_node(verdict="NOISSUE", feedback="review pass", label="CHILD")
    assert child_review["effects"] == ["review_pass"]
    assert child_review["node"].status == "provisional"
    assert child_review["node"].review_state == "local_verified"

    root_review = store.judge_node(verdict="NOISSUE", feedback="review pass", label="ROOT")
    assert root_review["node"].status == "verified"

    child_detail = store.get_node("CHILD")
    assert child_detail.node.status == "verified"
    assert child_detail.node.review_state == "local_verified"

    changes = store.get_change_log(limit=20)
    verify_rows = [entry for entry in changes if entry.operation == "verify" and entry.node_label_snapshot == "CHILD"]
    assert verify_rows
    assert verify_rows[0].actor == "system"


def test_substantive_upstream_edit_invalidates_downstream_review(project_root: Path) -> None:
    store = ensure_project(project_root)

    store.store_node(
        label="BASE",
        description="Base result",
        content=r"\alpha",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
    )
    store.store_node(
        label="DERIVED",
        description="Derived result",
        content=r"\beta = \alpha^2",
        dependencies=["BASE"],
        variables_introduced=["beta"],
        variables_used=["alpha"],
        assumptions=[],
    )
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="BASE")
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="DERIVED")

    updated = store.store_node(
        label="BASE",
        content=r"\alpha_1",
        actor="human",
        may_update=True,
    )
    assert updated.node is not None
    assert updated.node.status == "provisional"
    assert updated.node.review_state == "unreviewed"

    derived = store.get_node("DERIVED")
    assert derived.node.status == "provisional"
    assert derived.node.review_state == "unreviewed"
    # BASE was unflagged, so it is no tip and nothing downstream is stamped;
    # the demotion and the review reset are the cascade here.
    assert derived.node.flagged is False

    # The agent-facing write result must surface what was affected so the
    # caller can pass that information along (or just present the warning).
    assert updated.operation == "update"
    assert updated.direct_downstream == ["DERIVED"]
    # The listing travels ONLY as the structured field; a stringified copy in
    # warnings rendered the same list twice under a failure heading.
    assert not any("DERIVED" in warning for warning in updated.warnings)


def test_update_warning_lists_only_direct_downstream_children(project_root: Path) -> None:
    """Updating a node should hint the agent at *immediate* dependents only —
    not the full transitive subgraph. The convenience listing in the write
    result stays at depth 1 so it doesn't waterboard the agent on every edit;
    and a provisional edit stamps no flag overlay at all (no verified trust to
    invalidate — an overlay is only clearable through a direct-flag tip)."""
    store = ensure_project(project_root)

    store.store_node(label="ROOT", description="Root.", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.store_node(label="CHILD_A", description="Direct child A.",
                     content=r"$y_a = x$", dependencies=["ROOT"],
                     variables_introduced=["y_a"], variables_used=["x"], assumptions=[])
    store.store_node(label="CHILD_B", description="Direct child B.",
                     content=r"$y_b = x^2$", dependencies=["ROOT"],
                     variables_introduced=["y_b"], variables_used=["x"], assumptions=[])
    # Grandchild — depth 2 from ROOT, depends only on CHILD_A
    store.store_node(label="GRANDCHILD", description="Depth-2 dependent.",
                     content=r"$z = y_a + 1$", dependencies=["CHILD_A"],
                     variables_introduced=["z"], variables_used=["y_a"], assumptions=[])

    updated = store.store_node(label="ROOT", content=r"$x_{\text{new}}$", actor="human", may_update=True)

    # Hint to the agent: only direct children
    assert sorted(updated.direct_downstream) == ["CHILD_A", "CHILD_B"]
    assert "GRANDCHILD" not in updated.direct_downstream
    # A provisional ROOT carried no verified trust: no overlay anywhere.
    assert store.get_node("CHILD_A").node.flagged is False
    assert store.get_node("GRANDCHILD").node.flagged is False


def test_agent_edit_on_flagged_verified_node_requires_flag_repair_mode(project_paths) -> None:
    store = ensure_project(project_paths)
    store.store_node(
        label="SUSPECT",
        description="Candidate result",
        content=r"\gamma",
        variables_introduced=["gamma"],
        variables_used=[],
        assumptions=[],
    )
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="SUSPECT")
    store.flag_node(label="SUSPECT", reason="Needs repair")

    with pytest.raises(ConflictError):
        store.store_node(label="SUSPECT", content=r"\gamma_1", actor="agent", may_update=True)

    config = project_paths.load_config()
    config["workflow"]["flag_repair_mode"] = True
    project_paths.save_config(config)

    repaired = store.store_node(label="SUSPECT", content=r"\gamma_1", actor="agent", may_update=True)
    assert repaired.node is not None
    assert repaired.node.status == "provisional"
    assert repaired.node.review_state == "unreviewed"
    assert repaired.node.flagged is True
    assert repaired.node.flag_reason == "Needs repair"


def test_flag_overlay_carries_source_and_tips_query(project_root: Path) -> None:
    """A direct flag is a tip; its propagated downstream flags are `inherited`
    and name the originating node. `list_flag_tips` surfaces only the tip, with a
    downstream-affected count, off the live overlay (no flag_history walk)."""
    store = ensure_project(project_root)

    store.store_node(label="BASE", description="Base.", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.store_node(label="MID", description="Mid.", content=r"$y = x$",
                     dependencies=["BASE"], variables_introduced=["y"],
                     variables_used=["x"], assumptions=[])
    store.store_node(label="LEAF", description="Leaf.", content=r"$z = y$",
                     dependencies=["MID"], variables_introduced=["z"],
                     variables_used=["y"], assumptions=[])

    store.flag_node(label="BASE", reason="Suspect derivation", actor="human")

    base = store.get_node("BASE").node
    mid = store.get_node("MID").node
    leaf = store.get_node("LEAF").node

    assert base.flagged is True
    assert base.flag_source == "direct"
    assert base.flag_source_label is None

    # The whole downstream closure inherits, naming the originating node — not just
    # the direct child.
    assert mid.flag_source == "inherited"
    assert mid.flag_source_label == "BASE"
    assert leaf.flag_source == "inherited"
    assert leaf.flag_source_label == "BASE"

    tips = store.list_flag_tips()
    assert [tip.label for tip in tips] == ["BASE"]
    assert tips[0].reason == "Suspect derivation"
    assert tips[0].downstream_affected == 2
    assert tips[0].flagged_at is not None

    # Clearing the tip flag empties the overlay and the tips query.
    store.flag_node(label="BASE", flagged=False, actor="human")
    cleared = store.get_node("BASE").node
    assert cleared.flagged is False
    assert cleared.flag_source is None
    assert store.list_flag_tips() == []


def test_unflagging_a_tip_clears_inherited_descendants(project_root: Path) -> None:
    """Clearing a source-flag tip reverses its propagation: the inherited overlay
    it stamped downstream clears too (an inherited flag must never outlive its
    tip), while a descendant's own *direct* flag is preserved."""
    store = ensure_project(project_root)

    store.store_node(label="BASE", description="b", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.store_node(label="MID", description="m", content=r"$y = x$",
                     dependencies=["BASE"], variables_introduced=["y"],
                     variables_used=["x"], assumptions=[])
    store.store_node(label="LEAF", description="l", content=r"$z = y$",
                     dependencies=["MID"], variables_introduced=["z"],
                     variables_used=["y"], assumptions=[])

    store.flag_node(label="BASE", reason="suspect", actor="human")
    # LEAF gains its own direct flag, overwriting the inherited one.
    store.flag_node(label="LEAF", reason="own issue", actor="human")
    assert store.get_node("MID").node.flag_source == "inherited"
    assert store.get_node("LEAF").node.flag_source == "direct"

    store.flag_node(label="BASE", flagged=False, actor="human")

    assert store.get_node("BASE").node.flagged is False
    # the inherited descendant clears...
    mid = store.get_node("MID").node
    assert mid.flagged is False
    assert mid.flag_source is None
    # ...but LEAF's independent direct flag survives and remains the only tip.
    leaf = store.get_node("LEAF").node
    assert leaf.flagged is True
    assert leaf.flag_source == "direct"
    assert [tip.label for tip in store.list_flag_tips()] == ["LEAF"]


def test_clearing_one_of_two_flagged_ancestors_keeps_the_other_source(
    project_root: Path,
) -> None:
    """Either own flag covers C. Its remaining source is B after A clears."""
    store = ensure_project(project_root)
    store.store_node(label="A", description="a", content=r"$a$",
                     variables_introduced=["a"], variables_used=[], assumptions=[])
    store.store_node(label="B", description="b", content=r"$b$",
                     variables_introduced=["b"], variables_used=[], assumptions=[])
    store.store_node(label="C", description="c", content=r"$c = a + b$",
                     dependencies=["A", "B"], variables_introduced=["c"],
                     variables_used=["a", "b"], assumptions=[])

    store.flag_node(label="A", reason="suspect A", actor="human")
    store.flag_node(label="B", reason="suspect B", actor="human")
    assert store.get_node("C").node.flag_source_label in {"A", "B"}

    store.flag_node(label="A", flagged=False, actor="human")

    c = store.get_node("C").node
    assert c.flagged is True
    assert c.flag_source == "inherited"
    assert c.flag_source_label == "B"
    tips = {tip.label: tip.downstream_affected for tip in store.list_flag_tips()}
    assert tips == {"B": 1}


def test_clearing_root_keeps_flag_via_mid_chain_direct_flag(
    project_root: Path,
) -> None:
    """E inherits from its nearest own-flagged ancestor before and after the clear."""
    store = ensure_project(project_root)
    store.store_node(label="T", description="t", content=r"$t$",
                     variables_introduced=["t"], variables_used=[], assumptions=[])
    store.store_node(label="M", description="m", content=r"$m = t$", dependencies=["T"],
                     variables_introduced=["m"], variables_used=["t"], assumptions=[])
    store.store_node(label="E", description="e", content=r"$e = m$", dependencies=["M"],
                     variables_introduced=["e"], variables_used=["m"], assumptions=[])

    store.flag_node(label="T", reason="suspect T", actor="human")
    store.flag_node(label="M", reason="M has its own defect", actor="human")
    assert store.get_node("M").node.flag_source == "direct"
    assert store.get_node("E").node.flag_source_label == "M"

    store.flag_node(label="T", flagged=False, actor="human")

    assert store.get_node("T").node.flagged is False
    e = store.get_node("E").node
    assert e.flagged is True
    assert e.flag_source == "inherited"
    assert e.flag_source_label == "M"
    assert {tip.label for tip in store.list_flag_tips()} == {"M"}


def test_substantive_edit_of_a_flagged_node_keeps_it_a_clearable_tip(
    project_root: Path,
) -> None:
    """A substantive edit of a node that is already flagged leaves it the direct
    tip, so its edit cascade is discoverable in list_flag_tips and clearable from
    one real tip. The edited node's re-promotion waits on the human clearing that
    flag; clearing it releases the subtree to re-promote per closure.

    An *unflagged* subject is the other arm and stamps nothing at all —
    `test_edit_cascade_scope.py` owns that half."""
    store = ensure_project(project_root)
    store.store_node(label="X", description="x", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.store_node(label="Y", description="y", content=r"$y = x$", dependencies=["X"],
                     variables_introduced=["y"], variables_used=["x"], assumptions=[])
    store.store_node(label="Z", description="z", content=r"$z = y$", dependencies=["Y"],
                     variables_introduced=["z"], variables_used=["y"], assumptions=[])
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="X")
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="Y")
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="Z")
    store.flag_node(label="X", reason="sign flip suspected", actor="human")

    store.store_node(label="X", content=r"$x + 1$", actor="human", may_update=True)  # substantive edit

    tips = store.list_flag_tips()
    assert [tip.label for tip in tips] == ["X"]
    # Already a direct tip, so the human's own reason is the one that stands.
    assert tips[0].reason == "sign flip suspected"
    assert tips[0].downstream_affected == 2
    assert store.get_node("Y").node.flag_source_label == "X"
    assert store.get_node("Z").node.flag_source_label == "X"

    # Re-promotion of the edited node is gated on clearing its own flag.
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="X")
    assert store.get_node("X").node.status == "provisional"

    # Clearing the tip clears the subtree overlay; X re-promotes here (its review pass
    # survived) and the subtree follows per closure once re-reviewed.
    store.flag_node(label="X", flagged=False, actor="human")
    assert store.get_node("X").node.status == "verified"
    assert store.get_node("Y").node.flagged is False
    assert store.get_node("Z").node.flagged is False
    assert store.list_flag_tips() == []

    # Y is the direct dependent and lost its pass to the cascade; Z kept its own,
    # so one review pass heals the rest of the chain.
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="Y")
    assert store.get_node("Y").node.status == "verified"
    assert store.get_node("Z").node.status == "verified"


def test_repair_pending_flag_tip_marked_ready_for_sign_off(project_root: Path) -> None:
    """A re-reviewed repair edit is ``repair_pending`` so the dashboard can surface
    it as 'ready for sign-off'. Exercises the REAL Salvage flow: a verified node is
    human-flagged, then edited by an agent under flag repair mode (which PRESERVES the
    human flag reason — so the marker is the node's own `unverify`, not the flag
    reason), then re-reviewed. An ordinary flag / a not-yet-re-reviewed edit is not."""
    import json

    store = ensure_project(project_root)
    store.store_node(label="X", description="x", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.judge_node(label="X", verdict="NOISSUE", feedback="derivation checks out")
    assert store.get_node("X").node.status == "verified"

    # The human flags the verified node, then enables flag repair mode (the two
    # gates that let an agent edit a flagged verified node at all).
    store.flag_node(label="X", flagged=True, reason="sign flip suspected", actor="human")
    cfg = project_root / ".openphysics" / "config.json"
    conf = json.loads(cfg.read_text())
    conf.setdefault("workflow", {})["flag_repair_mode"] = True
    cfg.write_text(json.dumps(conf))

    # Agent repair edit -> provisional, flag PRESERVED (still the human's reason),
    # not yet re-reviewed -> NOT repair_pending.
    store.store_node(label="X", content=r"$x + 1$", actor="agent", may_update=True)
    tip = store.list_flag_tips()[0]
    assert tip.reason == "sign flip suspected"  # preserved, NOT "substantive edit:"
    assert tip.repair_pending is False

    # Re-review -> local_verified + still flagged -> now repair_pending. The pass
    # verdict lands on a direct-flagged node with agent clearing disabled, so the
    # flag stands for the human and the review pass records underneath it.
    store.judge_node(label="X", verdict="NOISSUE", feedback="sign now consistent")
    tip = store.list_flag_tips()[0]
    assert tip.repair_pending is True

    # An unrelated human flag on a plain (never-verified) provisional node is NOT
    # repair_pending — it has no own-`unverify` demotion event.
    store.store_node(label="P", description="p", content=r"$p$",
                     variables_introduced=["p"], variables_used=[], assumptions=[])
    store.flag_node(label="P", flagged=True, reason="citation unclear", actor="human")
    p_tip = next(t for t in store.list_flag_tips() if t.label == "P")
    assert p_tip.repair_pending is False


def test_clearing_flag_repromotes_behind_already_verified_descendant(
    project_root: Path,
) -> None:
    """Clearing an upstream flag must re-check pending-closure dependents that
    sit behind an *already-verified* cleared descendant — not only behind ones that
    themselves promote during the clear. T(verified) <- D(verified); flag T so D
    inherits the overlay (a flag does not demote); a new E depends on D and passes
    review but cannot promote while D is flagged. Clearing T leaves D verified (it
    does not re-promote), so unless D still seeds the reevaluation E stays stuck."""
    store = ensure_project(project_root)
    store.store_node(label="T", description="t", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.store_node(label="D", description="d", content=r"$y = x$", dependencies=["T"],
                     variables_introduced=["y"], variables_used=["x"], assumptions=[])
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="T")
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="D")
    assert store.get_node("D").node.status == "verified"

    store.flag_node(label="T", reason="suspect", actor="human")
    assert store.get_node("D").node.flagged is True
    assert store.get_node("D").node.status == "verified"  # flag does not demote

    store.store_node(label="E", description="e", content=r"$w = y$", dependencies=["D"],
                     variables_introduced=["w"], variables_used=["y"], assumptions=[])
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="E")
    assert store.get_node("E").node.status == "provisional"  # blocked by D's flag

    store.flag_node(label="T", flagged=False, actor="human")
    assert store.get_node("D").node.flagged is False
    assert store.get_node("E").node.status == "verified"


def test_unlock_rederives_verified_when_closure_holds(project_root: Path) -> None:
    """Unlock lands the node in provisional and lets the closure machinery
    re-derive verified. With an intact closure — dependency verified, the local
    review pass surviving the lock — the node auto-promotes back to verified in the
    same transaction, writing an `unlock` row then a `verify` row."""
    store = ensure_project(project_root)
    store.store_node(label="DEP", description="d", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.store_node(label="L", description="l", content=r"$y = x$", dependencies=["DEP"],
                     variables_introduced=["y"], variables_used=["x"], assumptions=[])
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="DEP")
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="L")
    store.lock_node(label="L", actor="human")

    unlocked = store.unlock_node(label="L", actor="human")
    assert unlocked.node is not None
    assert unlocked.node.status == "verified"

    ops = [
        entry.operation
        for entry in store.get_change_log(limit=40)
        if entry.node_label_snapshot == "L"
    ]
    assert "unlock" in ops
    assert "verify" in ops


def test_unlock_stays_provisional_when_closure_broken(project_root: Path) -> None:
    """A node whose dependency closure broke while it was locked must not be
    blindly restored to verified on unlock, and must not cascade-promote a
    local_verified dependent. Isolates the closure check — L keeps its review pass,
    only the dependency is provisional — so the outcome turns on closure, not review."""
    store = ensure_project(project_root)
    store.store_node(label="DEP", description="d", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.store_node(label="L", description="l", content=r"$y = x$", dependencies=["DEP"],
                     variables_introduced=["y"], variables_used=["x"], assumptions=[])
    store.store_node(label="E", description="e", content=r"$w = y$", dependencies=["L"],
                     variables_introduced=["w"], variables_used=["y"], assumptions=[])
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="DEP")
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="L")
    store.lock_node(label="L", actor="human")

    # Break L's closure (DEP -> provisional) and pin E as a blocked local_verified
    # dependent, leaving L's own review state (local_verified) intact.
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute(
            "UPDATE nodes SET status='provisional', review_state='unreviewed' WHERE label='DEP'"
        )
        conn.execute("UPDATE nodes SET review_state='local_verified' WHERE label='E'")
        conn.commit()

    store.unlock_node(label="L", actor="human")

    assert store.get_node("L").node.status == "provisional"  # re-derived, not blind verify
    assert store.get_node("E").node.status == "provisional"  # no cascade promotion


def test_unlock_demotes_verified_dependent_whose_closure_rested_on_the_lock(
    project_root: Path,
) -> None:
    """Follow-through: a dependent that verified against the *locked* trust
    demotes when unlock lands the node provisional — status only, review kept —
    and re-promotes through closure once upstream trust is restored."""
    store = ensure_project(project_root)
    store.store_node(label="DEP", description="d", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.store_node(label="L", description="l", content=r"$y = x$", dependencies=["DEP"],
                     variables_introduced=["y"], variables_used=["x"], assumptions=[])
    store.store_node(label="D", description="e", content=r"$w = y$", dependencies=["L"],
                     variables_introduced=["w"], variables_used=["y"], assumptions=[])
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="DEP")
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="L")
    store.lock_node(label="L", actor="human")
    # Open the window through the real flow: a substantive edit of verified DEP
    # demotes it to an unreviewed direct tip; clearing that tip lifts the
    # overlay while DEP is still untrusted. D then verifies against L's locked
    # trust with L's own closure broken underneath.
    store.store_node(label="DEP", content=r"$x + 1$", actor="human", may_update=True)
    store.flag_node(label="DEP", flagged=False, actor="human")
    dep = store.get_node("DEP").node
    assert dep.status == "provisional"
    assert dep.review_state == "unreviewed"
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="D")
    assert store.get_node("D").node.status == "verified"

    store.unlock_node(label="L", actor="human")

    assert store.get_node("L").node.status == "provisional"
    demoted = store.get_node("D").node
    assert demoted.status == "provisional"  # closure rested on the lock
    assert demoted.review_state == "local_verified"  # review survives the demotion

    # Restoring upstream trust re-promotes the chain. L's review was reset by
    # the edit walk, so its own re-review is the trigger; D re-promotes with no
    # re-review of its own.
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="DEP")
    assert store.get_node("L").node.status == "provisional"
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="L")
    assert store.get_node("L").node.status == "verified"
    assert store.get_node("D").node.status == "verified"


def test_unlock_demotes_diamond_of_dependents_recursively(project_root: Path) -> None:
    """Follow-through, diamond shape: unlock demotes the whole cone that
    verified against the locked trust — reaching the join through both branches
    exactly once — and restoring upstream trust re-promotes it with no
    re-review."""
    store = ensure_project(project_root)
    store.store_node(label="DEP", description="d", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.store_node(label="L", description="l", content=r"$y = x$", dependencies=["DEP"],
                     variables_introduced=["y"], variables_used=["x"], assumptions=[])
    store.store_node(label="D1", description="d1", content=r"$u = y$", dependencies=["L"],
                     variables_introduced=["u"], variables_used=["y"], assumptions=[])
    store.store_node(label="D2", description="d2", content=r"$v = y$", dependencies=["L"],
                     variables_introduced=["v"], variables_used=["y"], assumptions=[])
    store.store_node(label="T", description="t", content=r"$w = u v$", dependencies=["D1", "D2"],
                     variables_introduced=["w"], variables_used=["u", "v"], assumptions=[])
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="DEP")
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="L")
    store.lock_node(label="L", actor="human")
    store.store_node(label="DEP", content=r"$x + 1$", actor="human", may_update=True)
    store.flag_node(label="DEP", flagged=False, actor="human")
    for label in ("D1", "D2", "T"):
        store.judge_node(verdict="NOISSUE", feedback="review pass", label=label)
        assert store.get_node(label).node.status == "verified"

    store.unlock_node(label="L", actor="human")

    for label in ("D1", "D2", "T"):
        node = store.get_node(label).node
        assert node.status == "provisional"
        assert node.review_state == "local_verified"

    store.judge_node(verdict="NOISSUE", feedback="review pass", label="DEP")
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="L")
    for label in ("L", "D1", "D2", "T"):
        assert store.get_node(label).node.status == "verified"


def test_provisional_edit_resets_downstream_review_without_overlay(project_root: Path) -> None:
    """A substantive edit of an unflagged provisional node resets stale downstream
    reviews but stamps no overlay: no trust was published and no issue was recorded,
    and an overlay without a direct tip could never be cleared."""
    store = ensure_project(project_root)
    store.store_node(label="E", description="e", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.store_node(label="D", description="d", content=r"$y = x$", dependencies=["E"],
                     variables_introduced=["y"], variables_used=["x"], assumptions=[])
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="D")  # local_verified; waits on E for closure

    store.store_node(label="E", content=r"$x + 1$", actor="human", may_update=True)

    node = store.get_node("D").node
    assert node.review_state == "unreviewed"
    assert node.flagged is False
    assert store.get_node("E").node.flagged is False
    assert store.list_flag_tips() == []


def test_repair_edit_inside_flagged_region_keeps_its_live_inheritance(project_root: Path) -> None:
    """An edit keeps A's own flag. B and C continue to inherit from A until its clear."""
    store = ensure_project(project_root)
    store.store_node(label="A", description="a", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.store_node(label="B", description="b", content=r"$y = x$", dependencies=["A"],
                     variables_introduced=["y"], variables_used=["x"], assumptions=[])
    store.store_node(label="C", description="c", content=r"$z = y$", dependencies=["B"],
                     variables_introduced=["z"], variables_used=["y"], assumptions=[])
    store.judge_node(label="A", verdict="WARNING", feedback="sign slip in step 2")

    # Salvage A: already a direct tip, so its own flag and reason survive the edit.
    store.store_node(label="A", content=r"$-x$", actor="agent", may_update=True)
    assert store.get_node("A").node.flag_reason == "sign slip in step 2"
    # Carry the correction into B without adding an own flag.
    store.store_node(label="B", content=r"$y = -x$", actor="agent", may_update=True)
    b_node = store.get_node("B").node
    assert b_node.flagged is True
    assert b_node.flag_inherited_from == "A"
    assert [tip.label for tip in store.list_flag_tips()] == ["A"]

    store.flag_node(label="A", flagged=False, actor="human")

    assert store.get_node("B").node.flagged is False
    assert store.get_node("C").node.flagged is False
    assert store.list_flag_tips() == []


def test_delete_repair_derives_inheritance_in_the_downstream_cone(project_root: Path) -> None:
    """Deleting a node costs its whole cone an input, not just the dependents that
    lose an edge: the direct dependent is flagged as a tip and the nodes below it
    inherit from that tip."""
    store = ensure_project(project_root)
    store.store_node(label="X", description="x", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.store_node(label="Y", description="y", content=r"$y = x$", dependencies=["X"],
                     variables_introduced=["y"], variables_used=["x"], assumptions=[])
    store.store_node(label="Z", description="z", content=r"$z = y$", dependencies=["Y"],
                     variables_introduced=["z"], variables_used=["y"], assumptions=[])
    store.patch_config("workflow.auto_node_edits", True)

    store.delete_node(label="X", repair=True, actor="agent")

    y_node = store.get_node("Y").node
    z_node = store.get_node("Z").node
    assert (y_node.flagged, y_node.flag_reason) == (True, "upstream deleted: X")
    assert (z_node.flagged, z_node.flag_reason) == (True, "upstream flagged: Y")
    assert [(tip.label, tip.downstream_affected) for tip in store.list_flag_tips()] == [("Y", 1)]

    store.flag_node(label="Y", flagged=False, actor="human")

    assert store.get_node("Z").node.flagged is False


def test_delete_repair_makes_an_inherited_flagged_dependent_its_own_tip(
    project_root: Path,
) -> None:
    """A repair delete owns its direct dependents even when one already carries an
    *inherited* overlay from an unrelated tip: the dependent is re-stamped as a
    direct tip reading `upstream deleted: <label>`, with flag_history and change_log
    evidence, so clearing the unrelated tip re-derives the cone onto it instead of
    releasing a node that just lost a declared dependency. Mirrors the repair-edit
    tip ownership (`test_repair_edit_inside_flagged_region_keeps_its_live_inheritance`)."""
    store = ensure_project(project_root)
    store.store_node(label="T", description="t", content=r"$t$",
                     variables_introduced=["t"], variables_used=[], assumptions=[])
    store.store_node(label="A", description="a", content=r"$a$",
                     variables_introduced=["a"], variables_used=[], assumptions=[])
    store.store_node(label="B", description="b", content=r"$b = t + a$",
                     dependencies=["T", "A"], variables_introduced=["b"],
                     variables_used=["t", "a"], assumptions=[])
    store.store_node(label="D", description="d", content=r"$d = b$", dependencies=["B"],
                     variables_introduced=["d"], variables_used=["b"], assumptions=[])

    store.flag_node(label="T", reason="bad T", actor="human")
    assert store.get_node("B").node.flag_source == "inherited"

    store.patch_config("workflow.auto_node_edits", True)
    store.delete_node(label="A", repair=True, actor="human")

    # The dependent is now a tip in its own right, not an inherited passenger.
    b_node = store.get_node("B").node
    assert (b_node.flagged, b_node.flag_reason) == (True, "upstream deleted: A")
    assert b_node.flag_source == "direct"
    assert {tip.label for tip in store.list_flag_tips()} == {"B", "T"}

    # The signal is evidenced in both audit surfaces, not just the live column.
    b_events = [
        (entry.action, entry.reason)
        for entry in store.get_node_full("B").flag_history
    ]
    assert ("flagged", "upstream deleted: A") in b_events
    changes = store.get_change_log(limit=None)
    assert any(
        entry.node_label_snapshot == "B"
        and entry.operation == "flag"
        and entry.new_value == "upstream deleted: A"
        for entry in changes
    )

    # Clearing the unrelated tip re-derives the cone onto B rather than releasing it.
    store.flag_node(label="T", flagged=False, actor="human")

    assert store.get_node("B").node.flagged is True
    d_node = store.get_node("D").node
    assert (d_node.flagged, d_node.flag_reason) == (True, "upstream flagged: B")
    assert d_node.flag_source_label == "B"
    assert [tip.label for tip in store.list_flag_tips()] == ["B"]

    # B is the only remaining gate; clearing it releases the cone.
    store.flag_node(label="B", flagged=False, actor="human")
    assert store.get_node("D").node.flagged is False
    assert store.list_flag_tips() == []


def test_prenode_reemission_stamps_no_overlay(project_root: Path) -> None:
    """Re-emitting a prenode resets dependents' stale reviews through the same
    walk as a node edit, but stamps no overlay — a prenode is never a tip."""
    store = ensure_project(project_root)
    store.store_prenode(label_stem="base idea", description="scratch", content="v1")
    store.store_prenode(label_stem="dependent idea", description="scratch",
                        content="uses base", dependencies=["draft:base idea"])

    store.store_prenode(label_stem="base idea", description="scratch", content="v2")

    with sqlite3.connect(store.paths.db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT label, flagged FROM nodes WHERE status = 'prenode'"
        ).fetchall()
    assert {row["label"]: row["flagged"] for row in rows} == {
        "draft:BASE_IDEA": 0,
        "draft:DEPENDENT_IDEA": 0,
    }


def test_delete_prenode_gates_on_emitting_session_and_abandons(project_root: Path) -> None:
    """delete_prenode is owner-only: the dispatch whose artifact record covers the
    handle may delete; anyone else (or no session) is refused. Deletion is the
    open → abandoned flip — the row survives, the queue drops it."""
    store = ensure_project(project_root)
    store.store_prenode(label_stem="dead branch", description="d", content="c")
    store.record_session_artifact(
        subagent_session_id="sess-a", artifact_kind="prenode", artifact_ref="draft:DEAD_BRANCH"
    )

    with pytest.raises(ConflictError):
        store.delete_prenode(draft_handle="draft:DEAD_BRANCH", session_key="sess-b")
    with pytest.raises(ConflictError):
        store.delete_prenode(draft_handle="draft:DEAD_BRANCH", session_key=None)

    result = store.delete_prenode(draft_handle="draft:DEAD_BRANCH", session_key="sess-a")
    assert result.draft is not None and result.draft.resolution_state == "abandoned"
    # Gone from the queue and from open-draft listings; the record survives.
    assert all(
        e.draft_handle != "draft:DEAD_BRANCH"
        for e in NavigationEngine(StoreNavigationView(store)).get_prenode_queue()
    )
    assert all(d.draft_handle != "draft:DEAD_BRANCH" for d in store.list_drafts())
    assert any(
        d.draft_handle == "draft:DEAD_BRANCH"
        for d in store.list_drafts(include_resolved=True)
    )
    # A second delete refuses: the draft is no longer open.
    with pytest.raises(ConflictError):
        store.delete_prenode(draft_handle="draft:DEAD_BRANCH", session_key="sess-a")


def test_prenode_ownership_is_the_targets_open_set(project_root: Path) -> None:
    """Under a targeted dispatch the author owns the target's whole open prenode
    set: an earlier round's prenode lists and deletes, another target's is
    refused — the per-dispatch bucket does not scope either read."""
    store = ensure_project(project_root)
    mine = store.target_create(label="Owned target")
    other = store.target_create(label="Other target")
    for stem, target in (("round one", mine), ("round two", mine), ("elsewhere", other)):
        store.store_prenode(
            label_stem=stem, description=stem, content="c",
            target=target["id"], revision=target["revision"],
        )
    # Round one's emission bucket; round two dispatches under a fresh key.
    store.record_session_artifact(
        subagent_session_id="sess-round-1", artifact_kind="prenode",
        artifact_ref="draft:ROUND_ONE",
    )

    listed = store.list_my_prenodes(session_key="sess-round-2", target_id=mine["id"])
    assert [d.draft_handle for d in listed] == ["draft:ROUND_ONE", "draft:ROUND_TWO"]

    result = store.delete_prenode(
        draft_handle="draft:ROUND_ONE", session_key="sess-round-2", target_id=mine["id"]
    )
    assert result.draft is not None and result.draft.resolution_state == "abandoned"
    assert [
        d.draft_handle
        for d in store.list_my_prenodes(session_key="sess-round-2", target_id=mine["id"])
    ] == ["draft:ROUND_TWO"]

    # Another target's prenode is outside the caller's set, in the same refusal.
    with pytest.raises(ConflictError):
        store.delete_prenode(
            draft_handle="draft:ELSEWHERE", session_key="sess-round-2",
            target_id=mine["id"],
        )


def test_prenode_ownership_falls_back_to_the_dispatchs_own_bucket(
    project_root: Path,
) -> None:
    """The target's open set and the dispatch's own bucket are a union: a caller
    that names no target still lists and deletes the prenodes its own dispatch
    recorded."""
    store = ensure_project(project_root)
    target = store.target_create(label="Owned target")
    store.store_prenode(
        label_stem="mine", description="mine", content="c",
        target=target["id"], revision=target["revision"],
    )
    store.record_session_artifact(
        subagent_session_id="sess-1", artifact_kind="prenode",
        artifact_ref="draft:MINE",
    )

    listed = store.list_my_prenodes(session_key="sess-1")
    assert [d.draft_handle for d in listed] == ["draft:MINE"]
    result = store.delete_prenode(draft_handle="draft:MINE", session_key="sess-1")
    assert result.draft is not None and result.draft.resolution_state == "abandoned"


def test_list_my_prenodes_scopes_to_session_and_drops_deleted(project_root: Path) -> None:
    """list_my_prenodes returns the calling dispatch's open prenodes in emission
    order; other sessions' prenodes never appear, deleted ones drop out, and a
    re-emission dedupes to its first position."""
    store = ensure_project(project_root)
    for stem, sess in (("first", "sess-a"), ("second", "sess-a"), ("other", "sess-b")):
        store.store_prenode(label_stem=stem, description=stem, content="c")
        store.record_session_artifact(
            subagent_session_id=sess, artifact_kind="prenode",
            artifact_ref=f"draft:{stem.upper()}",
        )
    # Re-emission records a second artifact for the same handle.
    store.store_prenode(label_stem="first", description="first v2", content="c2")
    store.record_session_artifact(
        subagent_session_id="sess-a", artifact_kind="prenode", artifact_ref="draft:FIRST"
    )

    mine = store.list_my_prenodes(session_key="sess-a")
    assert [d.draft_handle for d in mine] == ["draft:FIRST", "draft:SECOND"]
    assert store.list_my_prenodes(session_key=None) == []

    store.delete_prenode(draft_handle="draft:SECOND", session_key="sess-a")
    assert [d.draft_handle for d in store.list_my_prenodes(session_key="sess-a")] == ["draft:FIRST"]


def test_two_tip_overlay_clears_fully_in_either_order(project_root: Path) -> None:
    """The lower UID wins a tie. Clearing it records a re-pointing; clearing
    the other tip preserves the source. Either second clear removes the flag."""
    store = ensure_project(project_root)
    store.store_node(label="T1", description="t1", content=r"$a$",
                     variables_introduced=["a"], variables_used=[], assumptions=[])
    store.store_node(label="T2", description="t2", content=r"$b$",
                     variables_introduced=["b"], variables_used=[], assumptions=[])
    store.store_node(label="D", description="d", content=r"$c = a b$",
                     dependencies=["T1", "T2"], variables_introduced=["c"],
                     variables_used=["a", "b"], assumptions=[])
    source, survivor = sorted(("T1", "T2"), key=lambda label: store.get_node(label).node.uid)
    store.flag_node(label=survivor, reason="suspect", actor="human")
    store.flag_node(label=source, reason="also suspect", actor="human")
    assert store.get_node("D").node.flag_source_label == source

    # Clear the recorded source first: D re-stamps onto the survivor.
    store.flag_node(label=source, flagged=False, actor="human")
    node = store.get_node("D").node
    assert node.flagged is True
    assert node.flag_source_label == survivor
    assert node.flag_reason == f"upstream flagged: {survivor}"
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.row_factory = sqlite3.Row
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM change_log WHERE operation = 'reflag'"
        ).fetchone()["n"] == 0
        clears = conn.execute(
            "SELECT node_label_snapshot, new_value FROM change_log WHERE operation = 'unflag_cascade'"
        ).fetchall()
    assert len(clears) == 1
    assert clears[0]["node_label_snapshot"] == source
    payload = json.loads(clears[0]["new_value"])
    assert payload["cleared"] == []
    assert [(m["label"], m["reason"], m["old_reason"]) for m in payload["repointed"]] == [
        ("D", f"upstream flagged: {survivor}", f"upstream flagged: {source}")
    ]

    # Clear the survivor: D finally unflags.
    store.flag_node(label=survivor, flagged=False, actor="human")
    assert store.get_node("D").node.flagged is False

    # Reverse order on a fresh pair: clearing the tip that is *not* the
    # recorded source leaves the overlay in place, untouched.
    store.store_node(label="U1", description="u1", content=r"$p$",
                     variables_introduced=["p"], variables_used=[], assumptions=[])
    store.store_node(label="U2", description="u2", content=r"$q$",
                     variables_introduced=["q"], variables_used=[], assumptions=[])
    store.store_node(label="E", description="e", content=r"$r = p q$",
                     dependencies=["U1", "U2"], variables_introduced=["r"],
                     variables_used=["p", "q"], assumptions=[])
    source, other = sorted(("U1", "U2"), key=lambda label: store.get_node(label).node.uid)
    store.flag_node(label=source, reason="suspect", actor="human")
    store.flag_node(label=other, reason="also suspect", actor="human")
    assert store.get_node("E").node.flag_source_label == source
    store.flag_node(label=other, flagged=False, actor="human")
    node = store.get_node("E").node
    assert node.flagged is True
    assert node.flag_source_label == source
    with sqlite3.connect(store.paths.db_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM change_log WHERE operation = 'unflag_cascade' AND node_label_snapshot = ?",
            (other,),
        ).fetchone()[0] == 0
    store.flag_node(label=source, flagged=False, actor="human")
    assert store.get_node("E").node.flagged is False


def test_edit_of_direct_flagged_verified_node_keeps_reason(project_root: Path) -> None:
    """A substantive edit of a verified node that already carries a direct flag
    keeps the human's reason — the edit must not overwrite why it was flagged."""
    store = ensure_project(project_root)
    store.store_node(label="X", description="x", content=r"$a$",
                     variables_introduced=["a"], variables_used=[], assumptions=[])
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="X")
    store.flag_node(label="X", reason="manual concern", actor="human")

    store.store_node(label="X", content=r"$a + 1$", actor="human", may_update=True)

    node = store.get_node("X").node
    assert node.flagged is True
    assert node.flag_source == "direct"
    assert node.flag_reason == "manual concern"
    assert [tip.label for tip in store.list_flag_tips()] == ["X"]


def test_edit_of_inherited_flagged_verified_node_keeps_inheritance(project_root: Path) -> None:
    """An edit demotes the subject but keeps the upstream source of its flag."""
    store = ensure_project(project_root)
    store.store_node(label="BASE", description="b", content=r"$a$",
                     variables_introduced=["a"], variables_used=[], assumptions=[])
    store.store_node(label="X", description="x", content=r"$b = a$", dependencies=["BASE"],
                     variables_introduced=["b"], variables_used=["a"], assumptions=[])
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="BASE")
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="X")
    store.flag_node(label="BASE", reason="suspect", actor="human")
    assert store.get_node("X").node.flag_source_label == "BASE"

    store.store_node(label="X", content=r"$b = a + 1$", actor="human", may_update=True)

    node = store.get_node("X").node
    assert node.flagged is True
    assert node.flag_source == "inherited"
    assert node.flag_source_label == "BASE"
    assert {tip.label: tip.downstream_affected for tip in store.list_flag_tips()} == {"BASE": 1}


def test_downstream_affected_counts_a_diamond_descendant_once(project_root: Path) -> None:
    """`A -> B -> E`, `A -> C -> E`: E is reachable from A by two paths and must
    count once.

    This does not discriminate the fix from the overlay-column query it replaced
    (that was already a set count, and also gives 3 here) — it guards the *new*
    traversal against a dedup regression, i.e. a future rewrite that sums paths
    instead of counting reachable nodes."""
    store = ensure_project(project_root)
    store.store_node(label="A", description="a", content=r"$a$",
                     variables_introduced=["a"], variables_used=[], assumptions=[])
    for label in ("B", "C"):
        store.store_node(label=label, description=label, content=r"$x = a$",
                         dependencies=["A"], variables_introduced=[label.lower()],
                         variables_used=["a"], assumptions=[])
    store.store_node(label="E", description="e", content=r"$e = b + c$",
                     dependencies=["B", "C"], variables_introduced=["e"],
                     variables_used=["b", "c"], assumptions=[])

    store.flag_node(label="A", reason="suspect", actor="human")

    tips = {tip.label: tip.downstream_affected for tip in store.list_flag_tips()}
    assert tips == {"A": 3}
    # The node-detail surface shares the implementation, so it cannot disagree.
    assert store.get_node_full("A").downstream_affected == 3


def test_downstream_affected_terminates_on_a_dependency_cycle(project_root: Path) -> None:
    """`dependency-graph-model.md`: "Traversals must be cycle-safe." The write path
    forbids cycles, so one is injected at the DB layer to exercise the guard: the
    walk must terminate and count each node once rather than spinning."""
    store = ensure_project(project_root)
    store.store_node(label="A", description="a", content=r"$a$",
                     variables_introduced=["a"], variables_used=[], assumptions=[])
    store.store_node(label="B", description="b", content=r"$b = a$",
                     dependencies=["A"], variables_introduced=["b"],
                     variables_used=["a"], assumptions=[])
    store.flag_node(label="A", reason="suspect", actor="human")

    # Close the loop behind the write validators: B -> A as well as A -> B.
    with store._connect() as conn:  # noqa: SLF001 - deliberate invariant violation
        ids = {
            row["label"]: row["node_id"]
            for row in conn.execute("SELECT label, node_id FROM nodes").fetchall()
        }
        conn.execute(
            "INSERT OR IGNORE INTO dependencies (node_id, depends_on_node_id) VALUES (?, ?)",
            (ids["A"], ids["B"]),
        )
        conn.commit()

    # Terminates, and A does not count itself despite being reachable from B.
    assert {tip.label: tip.downstream_affected for tip in store.list_flag_tips()} == {"A": 1}


def test_node_detail_downstream_affected_is_zero_for_an_inherited_node(
    project_root: Path,
) -> None:
    """`daemon-api-contract.md` §Graph Reads: `downstream_affected` is "nonzero only
    for a source tip". An inherited node's flag is not the one whose clearing
    releases anything, so it reads 0 even with flagged nodes below it. Pins the
    tip-gate on the node-detail surface: `B` is inherited-flagged and has flagged
    `E` downstream, so an ungated count would wrongly report 1."""
    store = ensure_project(project_root)
    store.store_node(label="A", description="a", content=r"$a$",
                     variables_introduced=["a"], variables_used=[], assumptions=[])
    for label in ("B", "C"):
        store.store_node(label=label, description=label, content=r"$x = a$",
                         dependencies=["A"], variables_introduced=[label.lower()],
                         variables_used=["a"], assumptions=[])
    store.store_node(label="E", description="e", content=r"$e = b + c$",
                     dependencies=["B", "C"], variables_introduced=["e"],
                     variables_used=["b", "c"], assumptions=[])

    store.flag_node(label="A", reason="suspect", actor="human")

    assert store.get_node("B").node.flag_source == "inherited"
    assert store.get_node_full("B").downstream_affected == 0
    assert store.get_node_full("C").downstream_affected == 0
    # The tip itself still reports its full blast radius, deduped over the diamond.
    assert store.get_node_full("A").downstream_affected == 3


def test_downstream_affected_counts_a_self_flagged_descendant(project_root: Path) -> None:
    """A node flagged on its own merits never receives an inherited stamp, so the
    overlay column loses it from its upstream tip's blast radius. The count is
    order-independent: either flag order yields the same answer."""
    for order in (("B", "A"), ("A", "B")):
        with tempfile.TemporaryDirectory() as tmp:
            store = ensure_project(Path(tmp))
            store.store_node(label="A", description="a", content=r"$a$",
                             variables_introduced=["a"], variables_used=[], assumptions=[])
            store.store_node(label="B", description="b", content=r"$b = a$",
                             dependencies=["A"], variables_introduced=["b"],
                             variables_used=["a"], assumptions=[])
            for label in order:
                store.flag_node(label=label, reason=f"own defect {label}", actor="human")

            tips = {tip.label: tip.downstream_affected for tip in store.list_flag_tips()}
            assert tips == {"A": 1, "B": 0}, f"flag order {order}"


def test_node_detail_carries_downstream_affected_count(project_root: Path) -> None:
    """The human node detail (`get_node_full`) surfaces `downstream_affected` so
    the node inspector's flag-resolution flow can show 'N downstream affected' on a
    source tip; an inherited node counts zero (it is not a tip)."""
    store = ensure_project(project_root)

    store.store_node(label="BASE", description="Base.", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.store_node(label="MID", description="Mid.", content=r"$y = x$",
                     dependencies=["BASE"], variables_introduced=["y"],
                     variables_used=["x"], assumptions=[])
    store.store_node(label="LEAF", description="Leaf.", content=r"$z = y$",
                     dependencies=["MID"], variables_introduced=["z"],
                     variables_used=["y"], assumptions=[])
    store.flag_node(label="BASE", reason="Suspect derivation", actor="human")

    base = store.get_node_full("BASE")
    assert base.downstream_affected == 2
    assert base.node.flag_source == "direct"

    leaf = store.get_node_full("LEAF")
    assert leaf.downstream_affected == 0
    assert leaf.node.flag_source_label == "BASE"


def test_delete_node_repair_rewrites_dependents(project_root: Path) -> None:
    store = ensure_project(project_root)

    store.store_node(
        label="UPSTREAM",
        description="Upstream node",
        content=r"\delta",
        variables_introduced=["delta"],
        variables_used=[],
        assumptions=[],
    )
    store.store_node(
        label="DOWNSTREAM",
        description="Downstream node",
        content=r"\epsilon = \delta^2",
        dependencies=["UPSTREAM"],
        variables_introduced=["epsilon"],
        variables_used=["delta"],
        assumptions=[],
    )
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="DOWNSTREAM")

    with pytest.raises(ConflictError):
        store.delete_node(label="UPSTREAM")

    with pytest.raises(ConflictError):
        store.delete_node(label="UPSTREAM", actor="agent", repair=True)

    deleted = store.delete_node(label="UPSTREAM", actor="human", repair=True)
    assert deleted.deleted_label == "UPSTREAM"
    assert deleted.affected_dependents == ["DOWNSTREAM"]
    with pytest.raises(NotFoundError):
        store.get_node("UPSTREAM")

    downstream = store.get_node("DOWNSTREAM")
    assert downstream.node.dependencies == []
    assert downstream.node.review_state == "unreviewed"
    assert downstream.node.flagged is True
    assert downstream.node.flag_reason == "upstream deleted: UPSTREAM"
    changes = store.get_change_log(limit=None)
    assert any(
        entry.node_label_snapshot == "DOWNSTREAM" and entry.field == "dependencies"
        for entry in changes
    )
    assert any(entry.node_label_snapshot == "DOWNSTREAM" and entry.operation == "flag" for entry in changes)


def test_save_node_layouts_saves_stable_nodes(project_root: Path) -> None:
    store = ensure_project(project_root)

    store.store_node(
        label="NODE_A",
        description="First node",
        content=r"\[ \alpha \]",
        status="provisional",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
    )
    store.store_node(
        label="NODE_B",
        description="Second node",
        content=r"\[ \beta \]",
        status="provisional",
        variables_introduced=["beta"],
        variables_used=[],
        assumptions=[],
    )
    draft = store.store_prenode(
        label_stem="draft layout",
        description="Draft layout node",
        content="Semantic scratch.",
        dependencies=[],
    )
    assert draft.draft is not None

    result = store.save_node_layouts([
        {"label": "NODE_A", "x": 10.0, "y": 20.0},
        {"label": "NODE_B", "x": 30.0, "y": 40.0},
        {"label": draft.draft.draft_handle, "x": 50.0, "y": 60.0},
    ])

    assert result["count"] == 3
    assert set(result["saved"]) == {"NODE_A", "NODE_B", draft.draft.draft_handle}
    layout = store.get_node_layouts()
    assert layout["NODE_A"] == {"x": 10.0, "y": 20.0}
    assert layout["NODE_B"] == {"x": 30.0, "y": 40.0}
    assert layout[draft.draft.draft_handle] == {"x": 50.0, "y": 60.0}


def test_store_node_collects_all_validation_errors(project_root: Path) -> None:
    """A single failing call should report every missing/invalid field at once,
    not surface one error per round-trip."""
    store = ensure_project(project_root)

    with pytest.raises(ValidationError) as excinfo:
        store.store_node(
            label="GAUSSIAN",
            description="",
            content="Has unclosed math $x = 1",
            actor="agent",
        )
    msg = str(excinfo.value)
    # Description, content shape, and the three list fields should all be flagged
    # in a single error.
    assert "description" in msg
    assert "content" in msg and "TeX" in msg
    assert "variables_introduced" in msg
    assert "variables_used" in msg
    assert "assumptions" in msg


def test_store_node_accepts_empty_lists_for_required_list_fields(project_root: Path) -> None:
    """The list fields are required (cannot be omitted) but empty lists are valid
    — needed for nodes that introduce no variables or rest on no assumptions."""
    store = ensure_project(project_root)

    result = store.store_node(
        label="EMPTY_LISTS_OK",
        description="A node with no variables or assumptions.",
        content=r"$\sqrt{\pi}$",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )
    assert result.node is not None
    assert result.node.status == "provisional"


def test_store_nodes_batch_lands_the_independent_items_and_reports_the_failure(
    project_root: Path,
) -> None:
    """Items land independently: one node's validation failure costs that node,
    not the batch. The failure is reported by input index with its reason, and
    the item nothing depended on is committed."""
    store = ensure_project(project_root)
    result = store.store_nodes_batch(
        [
            {
                "label": "good.node",
                "description": "fine",
                "content": "x = 1",
                "variables_introduced": ["x"],
                "variables_used": [],
                "assumptions": [],
            },
            {
                # Omits variables_used — the failure.
                "label": "bad.node",
                "description": "missing metadata",
                "content": "y = 2",
                "variables_introduced": ["y"],
                "assumptions": [],
            },
        ]
    )
    assert [node.label for node in result.nodes] == ["GOOD_NODE"]
    assert [(item.index, item.label) for item in result.failed] == [(1, "BAD_NODE")]
    assert "variables_used" in result.failed[0].reason
    assert result.skipped == []
    # The independent item is committed, not rolled back with its neighbour.
    assert store.get_node("good.node").node is not None
    with pytest.raises(NotFoundError):
        store.get_node("bad.node")


def test_store_nodes_batch_names_every_failing_node_in_one_attempt(project_root: Path) -> None:
    """The whole list is attempted before the result is returned, so three bad
    nodes cost one attempt rather than three: the result names every failing
    node and the field each one is missing."""
    store = ensure_project(project_root)
    result = store.store_nodes_batch(
        [
            {
                # Omits variables_introduced.
                "label": "N_ONE",
                "description": "one",
                "content": "x = 1",
                "variables_used": [],
                "assumptions": [],
            },
            {
                # Omits variables_used.
                "label": "N_TWO",
                "description": "two",
                "content": "y = 2",
                "variables_introduced": ["y"],
                "assumptions": [],
            },
            {
                # Omits assumptions.
                "label": "N_THREE",
                "description": "three",
                "content": "z = 3",
                "variables_introduced": ["z"],
                "variables_used": [],
            },
        ]
    )
    assert result.nodes == []
    assert [(item.index, item.label) for item in result.failed] == [
        (0, "N_ONE"),
        (1, "N_TWO"),
        (2, "N_THREE"),
    ]
    for item, field in zip(result.failed, ("variables_introduced", "variables_used", "assumptions")):
        assert f"{field} is required" in item.reason
    for label in ("N_ONE", "N_TWO", "N_THREE"):
        with pytest.raises(NotFoundError):
            store.get_node(label)


def test_store_nodes_batch_skips_the_dependent_of_a_failed_sibling(
    project_root: Path,
) -> None:
    """A node depending on a failed sibling is never attempted: it is skipped,
    named against the sibling that stopped it. The caller reads the cause, not
    the follow-on ``NotFoundError`` the attempt would have produced."""
    store = ensure_project(project_root)
    result = store.store_nodes_batch(
        [
            {
                # Omits assumptions.
                "label": "UPSTREAM",
                "description": "one",
                "content": "x = 1",
                "variables_introduced": ["x"],
                "variables_used": [],
            },
            {
                "label": "DOWNSTREAM",
                "description": "two",
                "content": "y = x",
                "variables_introduced": ["y"],
                "variables_used": ["x"],
                "assumptions": [],
                "dependencies": ["UPSTREAM"],
            },
        ]
    )
    assert result.nodes == []
    assert [(item.index, item.label) for item in result.failed] == [(0, "UPSTREAM")]
    assert "assumptions is required" in result.failed[0].reason
    assert [(item.index, item.label) for item in result.skipped] == [(1, "DOWNSTREAM")]
    assert result.skipped[0].reason == "depends on failed item UPSTREAM."


def _chain_item(label: str, dependencies: list[str] | None = None) -> dict[str, object]:
    return {
        "label": label,
        "description": f"{label} description",
        "content": f"$ {label} $",
        "variables_introduced": [],
        "variables_used": [],
        "assumptions": [],
        "dependencies": dependencies or [],
    }


def test_store_nodes_batch_stores_an_unordered_chain_whole(project_root: Path) -> None:
    """The papercut shape: eight curated steps, each depending on the previous,
    sent in the order the curator wrote them rather than dependencies-first. The
    server orders the batch, so the whole chain lands in one attempt and the
    caller never topologically sorts by hand."""
    store = ensure_project(project_root)
    steps = [f"STEP_{n}" for n in range(1, 9)]
    # Reverse order: every item but the last names a label the caller has not
    # sent yet, which is exactly what used to fail.
    batch = [
        _chain_item(label, [steps[index - 1]] if index else [])
        for index, label in enumerate(steps)
    ][::-1]

    result = store.store_nodes_batch(batch)

    assert result.failed == []
    assert result.skipped == []
    # Reported in the caller's own order, not the server's storage order.
    assert [node.label for node in result.nodes] == steps[::-1]
    for index, label in enumerate(steps):
        node = store.get_node(label).node
        assert node.dependencies == ([steps[index - 1]] if index else [])


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        # Iterated by the writer: a raw TypeError.
        ("tags", 5, "tags must be a list of strings."),
        # Tested for membership against {None, 'provisional'}: an unhashable
        # value raises before it can be refused as a status.
        ("status", [1, 2], "status must be a string."),
    ],
)
def test_store_nodes_batch_keeps_its_stored_items_when_one_value_is_malformed(
    project_root: Path, field: str, value: object, reason: str
) -> None:
    """An off-type value used to raise from inside the transaction — outside the
    domain-error hierarchy, so it took every already-stored item down with it
    and reached the caller as a traceback. It is now that item's own failure:
    the items before it stay written, the items behind it skip."""
    store = ensure_project(project_root)
    result = store.store_nodes_batch(
        [
            _chain_item("FIRST"),
            dict(_chain_item("SECOND"), **{field: value}),
            _chain_item("THIRD", ["SECOND"]),
            _chain_item("FOURTH", ["THIRD"]),
        ]
    )

    assert [node.label for node in result.nodes] == ["FIRST"]
    assert [(item.index, item.label, item.reason) for item in result.failed] == [
        (1, "SECOND", reason)
    ]
    assert [(item.index, item.label) for item in result.skipped] == [
        (2, "THIRD"),
        (3, "FOURTH"),
    ]
    assert result.skipped[0].reason == "depends on failed item SECOND."
    # The committed item is really in the graph — the guarantee the raw
    # exception broke.
    assert store.get_node("FIRST").node is not None
    for label in ("SECOND", "THIRD", "FOURTH"):
        with pytest.raises(NotFoundError):
            store.get_node(label)


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("dependencies", 5, "dependencies must be a list of strings."),
        ("dependencies", ["OK", 5], "dependencies must be a list of strings."),
        ("dependencies", "SINGLE_LABEL", "dependencies must be a list of strings."),
        ("tags", {"a": 1}, "tags must be a list of strings."),
        ("variables_introduced", [None], "variables_introduced must be a list of strings."),
        ("variables_used", 0.5, "variables_used must be a list of strings."),
        ("assumptions", [["nested"]], "assumptions must be a list of strings."),
        ("paper_references", [5], "paper_references must be a list of strings."),
        ("draft_handle", 5, "draft_handle must be a string."),
        ("description", [1, 2], "description must be a string."),
        ("content", {"a": 1}, "content must be a string."),
        ("status", [1, 2], "status must be a string."),
        ("status", 5, "status must be a string."),
    ],
)
def test_store_nodes_batch_fails_the_item_carrying_an_off_shape_value(
    project_root: Path, field: str, value: object, reason: str
) -> None:
    """Every batch-item field is held to its declared shape before anything is
    written, so none of them can reach the writer as something it will iterate,
    strip, hash, or bind."""
    store = ensure_project(project_root)
    result = store.store_nodes_batch(
        [_chain_item("SOUND"), dict(_chain_item("OFF_SHAPE"), **{field: value})]
    )
    assert [node.label for node in result.nodes] == ["SOUND"]
    assert [(item.index, item.label, item.reason) for item in result.failed] == [
        (1, "OFF_SHAPE", reason)
    ]


def test_store_nodes_batch_holds_every_admitted_key_to_a_declared_shape(
    project_root: Path,
) -> None:
    """The shape check has to cover the whole surface, not the fields that
    happened to be reported: a key either write surface admits but nobody holds
    to a type reaches the writer as whatever the caller sent."""
    from openphysics.daemon import _HTTP_BATCH_NODE_KEYS
    from openphysics.store.node_writes import (
        _NODE_BOOL_FIELDS,
        _NODE_LIST_FIELDS,
        _NODE_TEXT_FIELDS,
    )

    # `label` is checked ahead of the rest: without one an item has no identity
    # to report an outcome against, so it refuses the whole batch.
    checked = (
        set(_NODE_LIST_FIELDS)
        | set(_NODE_TEXT_FIELDS)
        | set(_NODE_BOOL_FIELDS)
        | {"label"}
    )
    assert not set(_HTTP_BATCH_NODE_KEYS) - checked


def test_store_nodes_batch_fails_a_human_item_carrying_malformed_notes(
    project_root: Path,
) -> None:
    """`notes` is human-only — the MCP tool refuses it outright — but the human
    HTTP route passes it legitimately, and a value sqlite cannot bind used to
    abort the whole call from inside the transaction."""
    store = ensure_project(project_root)
    result = store.store_nodes_batch(
        [
            _chain_item("HUMAN_FIRST"),
            dict(_chain_item("HUMAN_SECOND"), notes=[1, 2]),
        ],
        actor="human",
    )
    assert [node.label for node in result.nodes] == ["HUMAN_FIRST"]
    assert [(item.index, item.label, item.reason) for item in result.failed] == [
        (1, "HUMAN_SECOND", "notes must be a string.")
    ]
    assert store.get_node("HUMAN_FIRST").node is not None


def test_store_nodes_batch_still_refuses_a_status_string_it_does_not_write(
    project_root: Path,
) -> None:
    """The shape check is a type gate, not a value gate: a `status` that is a
    string but not one this surface writes keeps the writer's own refusal."""
    store = ensure_project(project_root)
    result = store.store_nodes_batch(
        [_chain_item("SOUND"), dict(_chain_item("WRONG_STATUS"), status="verified")]
    )
    assert [node.label for node in result.nodes] == ["SOUND"]
    assert result.failed[0].reason == (
        "store_node only creates or updates stable provisional nodes."
    )


def test_store_nodes_batch_fails_an_item_that_names_itself_as_a_dependency(
    project_root: Path,
) -> None:
    """A new node naming its own label resolves to nothing yet, so it used to
    fail as a missing dependency and be told the label was not in the batch — of
    the one label that certainly is. It gets the dependency seam's own answer,
    the same one an existing node's self-reference already gets."""
    store = ensure_project(project_root)
    result = store.store_nodes_batch(
        [_chain_item("SELF_DEP", ["SELF_DEP"]), _chain_item("AFTER", ["SELF_DEP"])]
    )
    assert [(item.label, item.reason) for item in result.failed] == [
        ("SELF_DEP", "Nodes cannot depend on themselves.")
    ]
    assert [(item.label, item.reason) for item in result.skipped] == [
        ("AFTER", "depends on failed item SELF_DEP.")
    ]


def test_store_nodes_batch_keeps_input_order_among_independent_items(
    project_root: Path,
) -> None:
    """The sort is stable: it moves an item only when a dependency forces it.
    Independent items interleaved with a dependent chain keep the order the
    caller wrote them in, so the batch reads back as it was sent."""
    store = ensure_project(project_root)
    result = store.store_nodes_batch(
        [
            _chain_item("LOOSE_ONE"),
            _chain_item("CHAIN_TAIL", ["CHAIN_HEAD"]),
            _chain_item("LOOSE_TWO"),
            _chain_item("CHAIN_HEAD"),
            _chain_item("LOOSE_THREE"),
        ]
    )
    assert result.failed == []
    assert [node.label for node in result.nodes] == [
        "LOOSE_ONE",
        "CHAIN_TAIL",
        "LOOSE_TWO",
        "CHAIN_HEAD",
        "LOOSE_THREE",
    ]
    # Storage order is the caller's too, except where the chain forces a move:
    # CHAIN_HEAD is written before CHAIN_TAIL, and nothing else is disturbed.
    written = [
        row.node_label_snapshot
        # Newest first; the write order is the reverse.
        for row in reversed(store.get_change_log(limit=50, operations=["create"]))
    ]
    assert written == [
        "LOOSE_ONE",
        "LOOSE_TWO",
        "CHAIN_HEAD",
        "CHAIN_TAIL",
        "LOOSE_THREE",
    ]


def test_store_nodes_batch_refuses_a_whole_batch_naming_the_in_batch_cycle(
    project_root: Path,
) -> None:
    """A batch whose own labels form a cycle has no storable order at all, so it
    is refused whole and named as a cycle — the one write-path cycle refusal
    ``dependency-graph-model.md`` carves out."""
    store = ensure_project(project_root)
    with pytest.raises(ValidationError) as exc:
        store.store_nodes_batch(
            [
                _chain_item("CY_A", ["CY_B"]),
                _chain_item("CY_B", ["CY_A"]),
            ]
        )
    assert "cycle: CY_A → CY_B → CY_A" in str(exc.value)
    for label in ("CY_A", "CY_B"):
        with pytest.raises(NotFoundError):
            store.get_node(label)


def test_store_nodes_batch_refuses_a_whole_batch_naming_the_duplicate_label(
    project_root: Path,
) -> None:
    """Two items claiming one label leave every in-batch reference to it
    ambiguous, so the batch is refused whole with both positions named."""
    store = ensure_project(project_root)
    with pytest.raises(ValidationError) as exc:
        store.store_nodes_batch(
            [_chain_item("F2_NORM"), _chain_item("X_ONE"), _chain_item("F2_NORM")]
        )
    message = str(exc.value)
    assert "label F2_NORM appears at nodes[0] and nodes[2]" in message
    for label in ("F2_NORM", "X_ONE"):
        with pytest.raises(NotFoundError):
            store.get_node(label)


def test_store_nodes_batch_reports_stored_failed_and_skipped_by_input_index(
    project_root: Path,
) -> None:
    """One genuinely-missing dependency costs its own item and the items behind
    it, nothing else. The failure names the item and says the label is in
    neither the graph nor the batch, so the reader does not re-read it as the
    ordering failure it used to be; the skips name the ancestor that stopped
    them, transitively."""
    store = ensure_project(project_root)
    result = store.store_nodes_batch(
        [
            _chain_item("G_INDEPENDENT"),
            _chain_item("F2_NORM", ["F9"]),
            _chain_item("F2_APPLY", ["F2_NORM"]),
            _chain_item("F2_COROLLARY", ["F2_APPLY"]),
        ]
    )

    assert [node.label for node in result.nodes] == ["G_INDEPENDENT"]
    assert [(item.index, item.label) for item in result.failed] == [(1, "F2_NORM")]
    assert result.failed[0].reason == (
        "Stable dependency not found: F9 — not in the graph and not among "
        "this batch's labels."
    )
    assert [(item.index, item.label, item.reason) for item in result.skipped] == [
        (2, "F2_APPLY", "depends on failed item F2_NORM."),
        (
            3,
            "F2_COROLLARY",
            "depends on skipped item F2_APPLY (root failure: F2_NORM).",
        ),
    ]
    # The independent item committed; nothing behind the failure was attempted.
    assert store.get_node("G_INDEPENDENT").node is not None
    for label in ("F2_NORM", "F2_APPLY", "F2_COROLLARY"):
        with pytest.raises(NotFoundError):
            store.get_node(label)


def test_store_nodes_batch_names_every_root_failure_behind_a_skipped_item(
    project_root: Path,
) -> None:
    """An item sitting behind two independent failures names both roots, so one
    read tells the caller everything that has to be fixed before it can land."""
    store = ensure_project(project_root)
    result = store.store_nodes_batch(
        [
            _chain_item("F2_NORM", ["MISSING_ONE"]),
            _chain_item("G1_SETUP", ["MISSING_TWO"]),
            _chain_item("F2_APPLY", ["F2_NORM"]),
            _chain_item("JOIN", ["F2_APPLY", "G1_SETUP"]),
        ]
    )
    assert [item.label for item in result.failed] == ["F2_NORM", "G1_SETUP"]
    assert result.skipped[-1].label == "JOIN"
    assert "(root failures: F2_NORM, G1_SETUP)" in result.skipped[-1].reason


def test_store_nodes_batch_resubmission_lands_the_failed_and_skipped_items(
    project_root: Path,
) -> None:
    """The corrected resubmission carries the items that did not land, not the
    whole batch again: an item that already stored is a collision on a re-send,
    and its same-batch dependents skip behind it even though the label stands
    fine in the graph. The graph is unharmed either way — the work simply does
    not land — which is why the curation guidance names the failed and skipped
    items as what to resubmit."""
    store = ensure_project(project_root)
    batch = [
        _chain_item("G_INDEPENDENT"),
        _chain_item("F2_NORM", ["F9"]),
        _chain_item("F2_APPLY", ["F2_NORM"]),
    ]
    first = store.store_nodes_batch(batch)
    assert [node.label for node in first.nodes] == ["G_INDEPENDENT"]

    # The fix: the missing dependency is written, and the items that did not
    # land are resubmitted.
    store.store_node(
        label="F9",
        description="the dependency the first attempt could not resolve",
        content="$ F9 $",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
    )
    second = store.store_nodes_batch(batch[1:])

    assert second.failed == []
    assert second.skipped == []
    assert [node.label for node in second.nodes] == ["F2_NORM", "F2_APPLY"]
    assert second.per_node_operation["F2_NORM"] == "create"
    assert store.get_node("F2_APPLY").node.dependencies == ["F2_NORM"]

    # The shape the guidance steers away from: the whole batch once more, with
    # every item now standing in the graph.
    third = store.store_nodes_batch(batch)

    assert [item.label for item in third.failed] == ["G_INDEPENDENT", "F2_NORM"]
    assert [(item.label, item.reason) for item in third.skipped] == [
        ("F2_APPLY", "depends on failed item F2_NORM.")
    ]


def test_node_minted_downstream_of_flagged_tip_inherits_immediately(project_root: Path) -> None:
    """Tip-time propagation only reaches nodes that exist when the flag lands;
    a node minted afterwards under the tip must inherit the overlay at creation,
    and the tip's clear must release it like any other inherited descendant."""
    store = ensure_project(project_root)

    store.store_node(label="BASE", description="Base.", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.flag_node(label="BASE", reason="Suspect derivation", actor="human")

    store.store_node(label="LATE_CHILD", description="Minted after the flag.",
                     content=r"$y = x$", dependencies=["BASE"],
                     variables_introduced=["y"], variables_used=["x"], assumptions=[])
    store.store_node(label="LATE_LEAF", description="Grandchild via inherited parent.",
                     content=r"$z = y$", dependencies=["LATE_CHILD"],
                     variables_introduced=["z"], variables_used=["y"], assumptions=[])

    child = store.get_node("LATE_CHILD").node
    leaf = store.get_node("LATE_LEAF").node
    assert child.flagged is True
    assert child.flag_source == "inherited"
    assert child.flag_source_label == "BASE"
    # The walk passes through the inherited parent to the direct tip.
    assert leaf.flagged is True
    assert leaf.flag_source == "inherited"
    assert leaf.flag_source_label == "BASE"

    tips = store.list_flag_tips()
    assert [t.label for t in tips] == ["BASE"]
    assert tips[0].downstream_affected == 2

    store.flag_node(label="BASE", flagged=False, actor="human")
    assert store.get_node("LATE_CHILD").node.flagged is False
    assert store.get_node("LATE_LEAF").node.flagged is False


def test_dependency_rewire_pulls_node_and_dependents_under_existing_tip(project_root: Path) -> None:
    """Re-wiring dependencies under an already-flagged tip stamps the inherited
    overlay onto the edited node and its whole downstream closure."""
    store = ensure_project(project_root)

    store.store_node(label="BASE", description="Base.", content=r"$x$",
                     variables_introduced=["x"], variables_used=[], assumptions=[])
    store.store_node(label="ISLAND", description="Unrelated island.", content=r"$a$",
                     variables_introduced=["a"], variables_used=[], assumptions=[])
    store.store_node(label="ISLAND_LEAF", description="Island leaf.", content=r"$b = a$",
                     dependencies=["ISLAND"], variables_introduced=["b"],
                     variables_used=["a"], assumptions=[])
    store.flag_node(label="BASE", reason="Suspect derivation", actor="human")

    island = store.get_node("ISLAND").node
    assert island.flagged is False

    store.store_node(label="ISLAND", dependencies=["BASE"], may_update=True)

    island = store.get_node("ISLAND").node
    island_leaf = store.get_node("ISLAND_LEAF").node
    assert island.flagged is True
    assert island.flag_source == "inherited"
    assert island.flag_source_label == "BASE"
    assert island_leaf.flagged is True
    assert island_leaf.flag_source == "inherited"
    assert island_leaf.flag_source_label == "BASE"


# --- may_update: an existing label is addressed deliberately or not at all ---


_COLLISION = "Label {label} already exists — pass may_update: true to modify it."


def _create_node(store, label: str, **overrides: object) -> object:
    """One new stable node, with the create path's required fields supplied."""
    payload: dict[str, object] = {
        "label": label,
        "description": f"{label} description",
        "content": f"$ {label} $",
        "variables_introduced": [],
        "variables_used": [],
        "assumptions": [],
    }
    payload.update(overrides)
    return store.store_node(**payload)


def test_store_node_refuses_an_existing_label_without_may_update(
    project_root: Path,
) -> None:
    """A write that would land on an existing node is refused rather than
    performed: the node an agent believed it was creating is somebody's stored
    work, and overwriting it silently is the failure mode the flag exists to
    stop."""
    store = ensure_project(project_root)
    _create_node(store, "HORIZON_AREA")

    with pytest.raises(ValidationError) as excinfo:
        store.store_node(label="HORIZON_AREA", description="A second thought.")

    assert str(excinfo.value) == _COLLISION.format(label="HORIZON_AREA")
    assert (
        store.get_node("HORIZON_AREA").node.description == "HORIZON_AREA description"
    )


def test_store_node_refuses_a_resubmission_that_would_change_nothing(
    project_root: Path,
) -> None:
    """Refusal is by label match alone. A byte-identical resubmission — the
    silent `noop` of the old behavior — is refused like any other collision,
    because the flag marks intent to address an existing node, not a content
    diff: an author who resends work they think is new has still lost track of
    the graph, whatever the values say."""
    store = ensure_project(project_root)
    _create_node(store, "HORIZON_AREA")

    with pytest.raises(ValidationError) as excinfo:
        _create_node(store, "HORIZON_AREA")

    assert str(excinfo.value) == _COLLISION.format(label="HORIZON_AREA")


def test_may_update_keeps_both_the_update_and_the_noop(project_root: Path) -> None:
    """With the flag, the write behaves exactly as it did before it existed —
    including the unchanged resubmission's `noop`."""
    store = ensure_project(project_root)
    _create_node(store, "HORIZON_AREA")

    updated = store.store_node(
        label="HORIZON_AREA", description="Revised statement.", may_update=True
    )
    assert updated.operation == "update"
    assert updated.node.description == "Revised statement."

    unchanged = store.store_node(
        label="HORIZON_AREA", description="Revised statement.", may_update=True
    )
    assert unchanged.operation == "noop"
    assert unchanged.node.description == "Revised statement."


def test_may_update_is_permission_to_update_not_a_requirement_to_find(
    project_root: Path,
) -> None:
    """The flag reads "may update", not "must exist": it lifts the refusal and
    leaves the create path untouched, so a batch may carry it on every item."""
    store = ensure_project(project_root)

    result = _create_node(store, "BRAND_NEW", may_update=True)

    assert result.operation == "create"


@pytest.mark.parametrize("value", ["false", "true", 1, 0, [], {"on": True}])
def test_store_node_refuses_a_may_update_that_is_not_a_boolean(
    project_root: Path, value: object
) -> None:
    """The gate is only a gate if a non-bool cannot walk through it: the string
    `"false"` is truthy, so a lenient check would read a caller's explicit "no"
    as permission."""
    store = ensure_project(project_root)
    _create_node(store, "HORIZON_AREA")

    with pytest.raises(ValidationError) as excinfo:
        store.store_node(
            label="HORIZON_AREA", description="A second thought.", may_update=value
        )

    assert str(excinfo.value) == "may_update must be a boolean."
    assert (
        store.get_node("HORIZON_AREA").node.description == "HORIZON_AREA description"
    )


def test_store_nodes_batch_fails_a_colliding_item_and_skips_its_dependents(
    project_root: Path,
) -> None:
    """The collision is raised inside the item's own savepoint, so the batch's
    existing machinery reports it per item and cascades the skip — no batch-side
    collision handling of its own."""
    store = ensure_project(project_root)
    store.store_nodes_batch([_chain_item("LANDED")])

    result = store.store_nodes_batch(
        [_chain_item("LANDED"), _chain_item("AFTER", ["LANDED"]), _chain_item("APART")]
    )

    assert [node.label for node in result.nodes] == ["APART"]
    assert [(item.index, item.label, item.reason) for item in result.failed] == [
        (0, "LANDED", _COLLISION.format(label="LANDED"))
    ]
    assert [(item.index, item.label, item.reason) for item in result.skipped] == [
        (1, "AFTER", "depends on failed item LANDED.")
    ]


def test_store_nodes_batch_mixes_creates_with_flagged_updates(
    project_root: Path,
) -> None:
    """The flag is per item: one batch revises an existing node and mints a new
    one that depends on it."""
    store = ensure_project(project_root)
    store.store_nodes_batch([_chain_item("EXISTING")])

    result = store.store_nodes_batch(
        [
            dict(_chain_item("EXISTING"), may_update=True, description="Revised."),
            _chain_item("BRAND_NEW", ["EXISTING"]),
        ]
    )

    assert result.failed == []
    assert result.skipped == []
    assert result.per_node_operation == {"EXISTING": "update", "BRAND_NEW": "create"}
    assert store.get_node("EXISTING").node.description == "Revised."


def test_store_nodes_batch_fails_an_item_whose_may_update_is_not_a_boolean(
    project_root: Path,
) -> None:
    """The shared shape validator answers for the batch as it does for the
    single write, so the off-shape item costs itself and nothing else."""
    store = ensure_project(project_root)

    result = store.store_nodes_batch(
        [_chain_item("SOUND"), dict(_chain_item("OFF_SHAPE"), may_update="false")]
    )

    assert [node.label for node in result.nodes] == ["SOUND"]
    assert [(item.index, item.label, item.reason) for item in result.failed] == [
        (1, "OFF_SHAPE", "may_update must be a boolean.")
    ]


def _off_shape_cases() -> list[tuple[str, object, str]]:
    """One off-shape value per checked field, derived from the validator's own
    field tuples rather than restated here.

    That derivation is the anti-rot guard: `store_node` hands the validator a
    payload it assembles from its own parameters, so a field added to a tuple
    and forgotten there would be checked for the batch and silently skipped for
    the single write. These cases fail the moment that happens."""
    from openphysics.store.node_writes import (
        _NODE_BOOL_FIELDS,
        _NODE_LIST_FIELDS,
        _NODE_TEXT_FIELDS,
    )

    cases: list[tuple[str, object, str]] = []
    for field in _NODE_LIST_FIELDS:
        cases.append((field, 5, f"{field} must be a list of strings."))
    for field in _NODE_TEXT_FIELDS:
        cases.append((field, [1, 2], f"{field} must be a string."))
    for field in _NODE_BOOL_FIELDS:
        cases.append((field, "false", f"{field} must be a boolean."))
    return cases


@pytest.mark.parametrize(("field", "value", "reason"), _off_shape_cases())
def test_store_node_refuses_an_off_shape_value_on_the_create_path(
    project_root: Path, field: str, value: object, reason: str
) -> None:
    """The single write is held to the same declared shapes the batch is: an
    off-type value reaches code that strips, iterates, hashes or binds it, and
    the raw exception that follows wears no error envelope."""
    store = ensure_project(project_root)

    with pytest.raises(ValidationError) as excinfo:
        _create_node(store, "FRESH", **{field: value})

    assert str(excinfo.value) == reason


@pytest.mark.parametrize(("field", "value", "reason"), _off_shape_cases())
def test_store_node_refuses_an_off_shape_value_on_the_update_path(
    project_root: Path, field: str, value: object, reason: str
) -> None:
    """The update path used to `.strip()` whatever it was handed: a non-string
    `description` raised a bare `AttributeError` that no envelope caught. Both
    paths now answer from the same validator, before any database work — and
    before the existing-label refusal, which this payload also carries."""
    store = ensure_project(project_root)
    _create_node(store, "HORIZON_AREA")

    with pytest.raises(ValidationError) as excinfo:
        store.store_node(label="HORIZON_AREA", **{field: value})

    assert str(excinfo.value) == reason
    assert (
        store.get_node("HORIZON_AREA").node.description == "HORIZON_AREA description"
    )


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("dependencies", ["OK", 5], "dependencies must be a list of strings."),
        ("tags", {"a": 1}, "tags must be a list of strings."),
        ("variables_introduced", [None], "variables_introduced must be a list of strings."),
        ("assumptions", [["nested"]], "assumptions must be a list of strings."),
        ("content", {"a": 1}, "content must be a string."),
        ("description", 5, "description must be a string."),
        ("tags", [5], "tags must be a list of strings."),
    ],
)
def test_store_node_no_longer_coerces_an_off_shape_value(
    project_root: Path, field: str, value: object, reason: str
) -> None:
    """The harmonization ruling: the single write refused its leniency rather
    than the batch relaxing. `tags=[5]` used to store `["5"]` and
    `description=5` used to store `"5"` — a value the caller never wrote,
    landing in the graph without a word."""
    store = ensure_project(project_root)

    with pytest.raises(ValidationError) as excinfo:
        _create_node(store, "FRESH", **{field: value})

    assert str(excinfo.value) == reason


def test_store_node_answers_the_self_dependency_from_the_shared_validator(
    project_root: Path,
) -> None:
    """A new node naming its own label gets the dependency seam's own answer
    rather than being told the label it just sent is not in the graph."""
    store = ensure_project(project_root)

    with pytest.raises(ValidationError) as excinfo:
        _create_node(store, "SELF_DEP", dependencies=["SELF_DEP"])

    assert str(excinfo.value) == "Nodes cannot depend on themselves."


def test_an_uneditable_node_answers_editability_before_the_collision(
    project_root: Path,
) -> None:
    """A write that cannot land at all says why in one trip.

    The collision refusal names `may_update` as the way forward, so it must not
    be the answer to a write that `may_update` would not rescue: following it
    against a locked node only earns "Locked nodes are immutable." on the next
    call. Editability is settled first whenever the payload actually changes
    something."""
    store = ensure_project(project_root)
    _create_node(store, "LOCKED_RESULT")
    store.judge_node(
        verdict="NOISSUE", feedback="review pass", label="LOCKED_RESULT", actor="human"
    )
    store.lock_node(label="LOCKED_RESULT", actor="human")

    with pytest.raises(ConflictError) as excinfo:
        store.store_node(label="LOCKED_RESULT", content="tampered")

    assert "Locked nodes are immutable." in str(excinfo.value)
    assert store.get_node("LOCKED_RESULT").node.content == "$ LOCKED_RESULT $"


def test_an_uneditable_node_still_answers_the_collision_when_nothing_changes(
    project_root: Path,
) -> None:
    """The editability check fires only on an actual attempted change, so a
    byte-identical resubmission against a locked node keeps the label-match
    refusal — and that refusal's advice works: with the flag the write is the
    same `noop` it would have been on any other node."""
    store = ensure_project(project_root)
    _create_node(store, "LOCKED_RESULT")
    store.judge_node(
        verdict="NOISSUE", feedback="review pass", label="LOCKED_RESULT", actor="human"
    )
    store.lock_node(label="LOCKED_RESULT", actor="human")

    with pytest.raises(ValidationError) as excinfo:
        _create_node(store, "LOCKED_RESULT")

    assert str(excinfo.value) == _COLLISION.format(label="LOCKED_RESULT")
    assert _create_node(store, "LOCKED_RESULT", may_update=True).operation == "noop"


def test_an_editable_node_answers_the_collision_not_an_editability_error(
    project_root: Path,
) -> None:
    """The control for the ordering: on a node the caller may edit, a changing
    write with no flag is still answered by the collision refusal."""
    store = ensure_project(project_root)
    _create_node(store, "HORIZON_AREA")

    with pytest.raises(ValidationError) as excinfo:
        store.store_node(label="HORIZON_AREA", content="revised")

    assert str(excinfo.value) == _COLLISION.format(label="HORIZON_AREA")


def test_a_read_only_verified_node_answers_the_repair_gate_before_the_collision(
    project_root: Path,
) -> None:
    """The locked case is not the only write `may_update` cannot rescue.

    A verified node is read-only to agents while both edit permissions are off,
    whatever the flag says. Editability is settled first, so the agent hears the
    gate it actually has to clear rather than advice that would fail on the next
    call."""
    store = ensure_project(project_root)
    _create_node(store, "SUSPECT")
    store.judge_node(verdict="NOISSUE", feedback="review pass", label="SUSPECT")
    store.flag_node(label="SUSPECT", reason="Needs repair", actor="human")
    assert store.get_node("SUSPECT").node.status == "verified"

    with pytest.raises(ConflictError) as excinfo:
        store.store_node(label="SUSPECT", content="revised", actor="agent")

    assert str(excinfo.value) == (
        "Node SUSPECT is verified and closed to agent edits: "
        "workflow.auto_node_edits is off (workflow.full_auto also turns it on), "
        "and workflow.flag_repair_mode opens a flagged node only. Until the user "
        "enables one, put the edit to them with graph.propose_node_edit: their "
        "accept applies it."
    )
    assert store.get_node("SUSPECT").node.content == "$ SUSPECT $"


def test_an_unresolvable_dependency_answers_before_the_collision(
    project_root: Path,
) -> None:
    """The dependency seam runs during the field diff, which now precedes the
    existing-label gate, so a payload naming a label that is in neither the
    graph nor the batch hears that first. `may_update` would not rescue it
    either: the flag admits the write, and the write would still have nothing
    to point the edge at."""
    store = ensure_project(project_root)
    _create_node(store, "HORIZON_AREA")

    with pytest.raises(NotFoundError) as excinfo:
        store.store_node(label="HORIZON_AREA", dependencies=["NO_SUCH_NODE"])

    assert str(excinfo.value) == "Stable dependency not found: NO_SUCH_NODE"
    assert store.get_node("HORIZON_AREA").node.dependencies == []


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (5, "label must be a string."),
        ([1, 2], "label must be a string."),
        (None, "label must be a string."),
        ("", "label must be non-empty."),
        ("   ", "label must be non-empty."),
        ("!!!", "label must be non-empty."),
    ],
)
def test_store_node_holds_the_label_to_its_shape(
    project_root: Path, value: object, reason: str
) -> None:
    """`label` is the one admitted field the shape sweep did not cover, and a
    non-string reached `_is_draft_label`'s `.strip()` as a bare
    `AttributeError` — outside the domain hierarchy, so the HTTP route answered
    `500` where the contract promises a typed refusal. A label that survives
    normalization as nothing is refused for the same reason the batch refuses
    it: there is no name to store the node under."""
    store = ensure_project(project_root)

    with pytest.raises(ValidationError) as excinfo:
        store.store_node(
            label=value,
            description="d",
            content="c",
            variables_introduced=[],
            variables_used=[],
            assumptions=[],
        )

    assert str(excinfo.value) == reason


def test_the_batch_keeps_its_own_label_refusal(project_root: Path) -> None:
    """The single write's label check is its own, placed so the batch's
    `_batch_labels` still answers first there: a batch names the offending
    item's position, because an item with no usable label has no identity to
    report a per-item outcome against and refuses the whole batch."""
    store = ensure_project(project_root)

    with pytest.raises(ValidationError) as excinfo:
        store.store_nodes_batch([_chain_item("SOUND"), dict(_chain_item("X"), label=5)])

    assert str(excinfo.value) == "nodes[1] is missing required fields: ['label']."
    with pytest.raises(NotFoundError):
        store.get_node("SOUND")
