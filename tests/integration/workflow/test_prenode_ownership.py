"""Prenode-loop ownership (PRENODE-OWNERSHIP-1).

A prenode is owned by exactly one author↔critic loop, identified by
``(target_id, origin_role_set)`` snapshotted at emission. ``store_prenode``
revises a prenode in place only for a later round of its originating loop (and
for a later target-revision by the same owner — b-permissive, the revision-scoped
judgment reads re-earn APPROVED per attempt). A re-emission from a different
author, or the same author working a different target, is rejected. The target
half is checked on every emission, since every emission names one; the role-set
half is checked when both the existing node and the emitting brief are
loop-attributed, and a human emission — which carries no role-set — adopts the
loop on its first brief-bound re-emission.

See the data-model contract (data-model.md) §Targets
(the b-permissive prenode-loop ownership guard).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ConflictError
from openphysics.service import BackendService


def _origin(service: BackendService, label: str) -> tuple[str | None, int | None, str | None]:
    with service.store._connect() as conn:
        row = conn.execute(
            "SELECT target_id, revision, origin_role_set FROM nodes WHERE label = ?",
            (label,),
        ).fetchone()
    return row["target_id"], row["revision"], row["origin_role_set"]


def _two_targets(service: BackendService) -> tuple[str, str]:
    a = service.store.target_create(label="A", state="draft", actor="human")["id"]
    b = service.store.target_create(label="B", state="draft", actor="human")["id"]
    return a, b


# --- emission records the loop owner -----------------------------------------


def test_emission_stamps_origin_role_set(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    tid, _ = _two_targets(service)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    assert _origin(service, "draft:P") == (tid, 0, "calculator")


# --- the legitimate in-place revise ------------------------------------------


def test_same_loop_later_round_revises_in_place(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    tid, _ = _two_targets(service)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    # Later round of the same loop: same (target, role_set), content revised.
    res = service.store.store_prenode(
        label_stem="P", description="d2", content="c2",
        target=tid, revision=0, role_set="calculator",
    )
    assert res.node.content == "c2"
    # The loop owner is unchanged (frozen at first emission).
    assert _origin(service, "draft:P") == (tid, 0, "calculator")


def test_cross_revision_same_owner_advances_revision(project_root: Path) -> None:
    """b-permissive: a later target-revision re-attempt by the SAME loop owner
    keeps the same node and advances its `revision` to the re-emitting loop's, so
    the completion gate sees it in the current revision and its round report can
    back-link it. The ownership marker (target, owner) is frozen; `revision` tracks
    the current loop."""
    service = BackendService(project_root)
    service.initialize_project()
    tid, _ = _two_targets(service)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    res = service.store.store_prenode(
        label_stem="P", description="d-rev1", content="c-rev1",
        target=tid, revision=1, role_set="calculator",
    )
    assert res.node.content == "c-rev1"
    # Ownership (target, owner) is frozen; revision advances to the current loop.
    assert _origin(service, "draft:P") == (tid, 1, "calculator")


# --- the rejections ----------------------------------------------------------


def test_cross_agent_emission_rejected(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    tid, _ = _two_targets(service)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    with pytest.raises(ConflictError, match="belongs to loop"):
        service.store.store_prenode(
            label_stem="P", description="x", content="x",
            target=tid, revision=0, role_set="digester",
        )
    # The original content survives the rejected write.
    assert _origin(service, "draft:P") == (tid, 0, "calculator")


def test_same_agent_different_target_rejected(project_root: Path) -> None:
    """The same author working a DIFFERENT target is a different loop — reject."""
    service = BackendService(project_root)
    service.initialize_project()
    tid_a, tid_b = _two_targets(service)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid_a, revision=0, role_set="calculator",
    )
    with pytest.raises(ConflictError, match="was emitted for target"):
        service.store.store_prenode(
            label_stem="P", description="x", content="x",
            target=tid_b, revision=0, role_set="calculator",
        )
    assert _origin(service, "draft:P") == (tid_a, 0, "calculator")


# --- the unattributed / human path -------------------------------------------


def test_unowned_emission_allows_reemission_and_adopts_loop(project_root: Path) -> None:
    """A human emission (the ``POST /prenode-node`` shadow) names a target but no
    role-set, so it carries no owner. The first brief-bound re-emission under
    that target adopts the loop."""
    service = BackendService(project_root)
    service.initialize_project()
    tid, _ = _two_targets(service)
    # The human shadow path: a target, no role-set.
    service.store.store_prenode(
        label_stem="Q", description="d", content="c", target=tid, actor="human"
    )
    assert _origin(service, "draft:Q") == (tid, 0, None)
    # First brief-bound re-emission adopts (revision, owner) together.
    service.store.store_prenode(
        label_stem="Q", description="d2", content="c2",
        target=tid, revision=0, role_set="calculator",
    )
    assert _origin(service, "draft:Q") == (tid, 0, "calculator")
    # Now that it is loop-attributed, a different author is rejected.
    with pytest.raises(ConflictError, match="belongs to loop"):
        service.store.store_prenode(
            label_stem="Q", description="x", content="x",
            target=tid, revision=0, role_set="digester",
        )


def test_unattributed_emitter_allowed_against_owned_node(project_root: Path) -> None:
    """A human re-emission onto an owned prenode is allowed — it carries no
    incoming loop to enforce against (the ``POST /prenode-node`` shadow)."""
    service = BackendService(project_root)
    service.initialize_project()
    tid, _ = _two_targets(service)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    # Same target, no role_set → no incoming loop to check → allowed.
    res = service.store.store_prenode(
        label_stem="P", description="d2", content="c2", target=tid, actor="human"
    )
    assert res.node.content == "c2"
    # The original loop owner is preserved (not cleared by the human write).
    assert _origin(service, "draft:P") == (tid, 0, "calculator")


def test_human_reemission_leaves_the_owning_loops_revision_alone(
    project_root: Path,
) -> None:
    """Only the owning loop re-produces the content, so only it advances the
    revision. A human edit after a bump revises the text in place and leaves the
    prenode — and its Stage — on the loop that produced it, rather than dragging
    a superseded prenode into the current revision's completion gate."""
    service = BackendService(project_root)
    service.initialize_project()
    tid, _ = _two_targets(service)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    with service.store._write_transaction() as conn:
        conn.execute("UPDATE targets SET revision = 1 WHERE id = ?", (tid,))

    # The human route supplies no revision, so the store would otherwise read
    # the target's current one.
    service.store.store_prenode(
        label_stem="P", description="d2", content="c2", target=tid, actor="human"
    )
    assert _origin(service, "draft:P") == (tid, 0, "calculator")
    with service.store._connect() as conn:
        stage = conn.execute(
            "SELECT revision FROM draft_handles WHERE draft_handle = 'draft:P'"
        ).fetchone()
    assert stage["revision"] == 0

    # The owning loop's own re-emission does advance it.
    service.store.store_prenode(
        label_stem="P", description="d3", content="c3",
        target=tid, revision=1, role_set="calculator",
    )
    assert _origin(service, "draft:P") == (tid, 1, "calculator")


# --- the target a prenode names cannot be deleted out from under it ----------


def test_the_target_cannot_be_deleted_while_the_prenode_names_it(
    project_root: Path,
) -> None:
    """``nodes.target_id`` is ON DELETE RESTRICT, so the detargeted prenode the
    ownership guard used to defend against cannot arise: the delete is refused
    while an open prenode names the target. (A target left holding only
    *abandoned* husks is deletable, and takes them with it —
    ``tests/unit/store/test_target_delete_husk_cleanup.py``.)"""
    service = BackendService(project_root)
    service.initialize_project()
    tid, _ = _two_targets(service)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    with pytest.raises(ConflictError, match="still has an open prenode"):
        service.store.target_delete(tid, actor="human")
    assert _origin(service, "draft:P") == (tid, 0, "calculator")


# --- orthogonal: resolved drafts still reject (pre-existing guard) ------------


def test_resolved_draft_rejects_reemission(project_root: Path, make_curatable) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    tid, _ = _two_targets(service)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    # Promote to a stable node and resolve the draft.
    make_curatable(service.store, "draft:P")
    service.store.store_node(
        label="STABLE_P", description="d", content="c", status="provisional",
        variables_introduced=[], variables_used=[], assumptions=[],
        draft_handle="draft:P", actor="agent",
    )
    service.store.mark_draft_resolved(draft_handle="draft:P", resolution_state="resolved")
    # Re-emission onto the now-resolved handle is rejected (resolution guard),
    # ahead of the ownership check. The error is actionable: it names the
    # promoted node and routes the fix through the Curator repair path.
    with pytest.raises(ConflictError) as exc:
        service.store.store_prenode(
            label_stem="P", description="x", content="x",
            target=tid, revision=0, role_set="calculator",
        )
    message = str(exc.value)
    assert "already resolved" in message
    assert "STABLE_P" in message
    assert "Curator repair path" in message


def test_abandoned_draft_rejects_reemission_with_new_handle_hint(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    tid, _ = _two_targets(service)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    service.store.mark_draft_resolved(
        draft_handle="draft:P", resolution_state="abandoned", note="superseded"
    )
    with pytest.raises(ConflictError) as exc:
        service.store.store_prenode(
            label_stem="P", description="x", content="x",
            target=tid, revision=0, role_set="calculator",
        )
    message = str(exc.value)
    assert "already abandoned" in message
    assert "new draft handle" in message


def _row_counts(service: BackendService) -> dict[str, int]:
    with service.store._connect() as conn:
        return {
            table: conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]
            for table in ("nodes", "draft_handles", "change_log")
        }


@pytest.mark.parametrize("resolution_state", ["resolved", "abandoned"])
def test_refused_reemission_mints_nothing(
    project_root: Path, make_curatable, resolution_state: str
) -> None:
    """The resolved/abandoned refusal fires *before* any row is written (C84).

    The guard sits inside the ``node_row is not None`` branch, so the insert
    branch is never entered and no dead prenode row is left behind to suppress.
    Anything a later reader sees on this path is the ordinary post-curation
    husk, not residue of the refused write.
    """
    service = BackendService(project_root)
    service.initialize_project()
    tid, _ = _two_targets(service)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    if resolution_state == "resolved":
        make_curatable(service.store, "draft:P")
        service.store.store_node(
            label="STABLE_P", description="d", content="c", status="provisional",
            variables_introduced=[], variables_used=[], assumptions=[],
            draft_handle="draft:P", actor="agent",
        )
    service.store.mark_draft_resolved(
        draft_handle="draft:P", resolution_state=resolution_state, note="n"
    )

    before = _row_counts(service)
    with pytest.raises(ConflictError):
        service.store.store_prenode(
            label_stem="P", description="x", content="x",
            target=tid, revision=0, role_set="calculator",
        )
    assert _row_counts(service) == before


# --- the handle outlives its node (C85) --------------------------------------


def test_reemission_after_the_husk_node_is_deleted_conflicts(
    project_root: Path, make_curatable
) -> None:
    """A resolved handle whose prenode row was separately deleted still refuses.

    ``draft_handles.origin_node_id`` is ON DELETE SET NULL and ``delete_node``
    refuses only a locked node by its status, so a husk's node row is deletable
    while its handle survives. The re-emit then finds no node and would take the insert
    branch — colliding on the handle's primary key with a raw
    ``sqlite3.IntegrityError`` instead of the actionable refusal.
    """
    service = BackendService(project_root)
    service.initialize_project()
    tid, _ = _two_targets(service)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    make_curatable(service.store, "draft:P")
    service.store.store_node(
        label="STABLE_P", description="d", content="c", status="provisional",
        variables_introduced=[], variables_used=[], assumptions=[],
        draft_handle="draft:P", actor="agent",
    )
    service.store.mark_draft_resolved(draft_handle="draft:P", resolution_state="resolved")
    service.store.delete_node(label="draft:P", actor="human")
    with service.store._connect() as conn:
        orphan = conn.execute(
            "SELECT origin_node_id, resolution_state FROM draft_handles WHERE draft_handle = 'draft:P'"
        ).fetchone()
    assert orphan["origin_node_id"] is None and orphan["resolution_state"] == "resolved"

    with pytest.raises(ConflictError) as exc:
        service.store.store_prenode(
            label_stem="P", description="x", content="x",
            target=tid, revision=0, role_set="calculator",
        )
    message = str(exc.value)
    assert "already resolved" in message
    # The promoted node's label still names the repair path: the resolution
    # target survives the deleted origin (snapshot fallback).
    assert "STABLE_P" in message
    assert "Curator repair path" in message


def test_reemission_after_deleting_an_open_prenode_conflicts(project_root: Path) -> None:
    """The same orphan reached by the ordinary route: deleting an *open*
    prenode abandons its handle and removes the node in one transaction, so
    every orphaned handle is non-open and the refusal covers it."""
    service = BackendService(project_root)
    service.initialize_project()
    tid, _ = _two_targets(service)
    service.store.store_prenode(
        label_stem="P", description="d", content="c",
        target=tid, revision=0, role_set="calculator",
    )
    service.store.delete_node(label="draft:P", actor="human")

    with pytest.raises(ConflictError) as exc:
        service.store.store_prenode(
            label_stem="P", description="x", content="x",
            target=tid, revision=0, role_set="calculator",
        )
    assert "already abandoned" in str(exc.value)
    assert "new draft handle" in str(exc.value)
