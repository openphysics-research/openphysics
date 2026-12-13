"""Targets table tests.

Covers schema-shape, lifecycle transitions, and the requirement that every
target-lifecycle event lands in `change_log` (target_kind='target').
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from openphysics.errors import NotFoundError, ValidationError
from openphysics.store import ensure_project
from openphysics.workflow.transitions import (
    inflight_to_blocked,
    inflight_to_completed,
    queued_to_inflight,
    ready_to_queued,
)


def test_target_create_defaults_to_draft(project_root: Path) -> None:
    """A created target is a draft, like every panel path: readying it is the
    user's step, and it gates on a deliverable."""
    store = ensure_project(project_root)
    target = store.target_create(
        label="Toy gauge anomaly",
        deliverables=["derive A_mu", "verify gauge"],
        suggested_stages=["compute commutator", "match boundary"],
    )
    assert target["state"] == "draft"
    assert target["active"] is False
    assert target["type"] == "essential"
    assert target["deliverables"] == ["derive A_mu", "verify gauge"]
    assert target["suggested_stages"] == ["compute commutator", "match boundary"]


def test_suggested_stages_are_plain_ordered_strings(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = store.target_create(
        label="Anomaly", suggested_stages=["first Stage", "second Stage"]
    )
    assert target["suggested_stages"] == ["first Stage", "second Stage"]


def test_suggested_stages_update_replaces_the_ordered_list(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = store.target_create(
        label="Anomaly", suggested_stages=["draft decomposition"]
    )
    updated = store.target_update(
        target["id"], suggested_stages=["regularize", "renormalize"]
    )
    assert updated["suggested_stages"] == ["regularize", "renormalize"]


def test_suggested_stages_drop_empty_and_dedupe(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = store.target_create(
        label="Anomaly",
        suggested_stages=["  ", "same", " same ", "second"],
    )
    assert target["suggested_stages"] == ["same", "second"]


def test_suggested_artifacts_round_trip_and_normalize(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = store.target_create(
        label="Anomaly",
        deliverables=["derive X"],
        suggested_artifacts=[
            "openphysics-imports/paper.pdf",
            "arXiv:2401.01234",
            "  ",
            "openphysics-imports/paper.pdf",
        ],
    )
    # A free string-list (like suggested_nodes): trim + drop-empty + dedupe,
    # order preserved. Workspace-relative file paths and external refs coexist.
    assert target["suggested_artifacts"] == [
        "openphysics-imports/paper.pdf",
        "arXiv:2401.01234",
    ]


def test_suggested_artifacts_defaults_empty(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = store.target_create(label="Anomaly", deliverables=["d"])
    assert target["suggested_artifacts"] == []


def test_suggested_artifacts_update_replaces(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = store.target_create(
        label="Anomaly", deliverables=["d"], suggested_artifacts=["a.md"]
    )
    updated = store.target_update(
        target["id"], suggested_artifacts=["doi:10.1/x", "b.md"]
    )
    assert updated["suggested_artifacts"] == ["doi:10.1/x", "b.md"]


def test_suggested_artifacts_propose_carries_field(project_root: Path) -> None:
    store = ensure_project(project_root)
    proposed = store.target_propose(
        label="Lit-grounded target",
        deliverables=["d"],
        suggested_artifacts=["arXiv:2312.00001"],
    )
    assert proposed["suggested_artifacts"] == ["arXiv:2312.00001"]


def test_target_propose_defaults_to_draft_and_inactive(project_root: Path) -> None:
    store = ensure_project(project_root)
    proposed = store.target_propose(
        label="Mid-project new target", deliverables=["sub-question Y"]
    )
    assert proposed["state"] == "draft"
    assert proposed["active"] is False
    assert proposed["deliverables"] == ["sub-question Y"]


def test_target_state_transitions_via_transition_modules(project_root: Path) -> None:
    """Lifecycle state changes go through the per-transition modules."""
    store = ensure_project(project_root)
    target = store.target_create(label="Anomaly", state="ready")
    queued = ready_to_queued.apply(store, target["id"], actor="system")
    assert queued["state"] == "queued"
    inflight = queued_to_inflight.apply(store, target["id"], actor="system")
    assert inflight["state"] == "inflight"
    store.target_update(target["id"], active=True)
    completed = inflight_to_completed.apply(store, target["id"], actor="system")
    assert completed["state"] == "completed"
    store.target_update(target["id"], active=False)


def test_target_update_rejects_unknown_fields(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = store.target_create(label="X")
    with pytest.raises(ValidationError):
        store.target_update(target["id"], bogus="value")


def test_target_update_rejects_state_field(project_root: Path) -> None:
    """``state`` is not on the content-patch surface; lifecycle goes through
    the per-transition modules."""
    store = ensure_project(project_root)
    target = store.target_create(label="X")
    with pytest.raises(ValidationError):
        store.target_update(target["id"], state="inflight")


def test_target_get_missing(project_root: Path) -> None:
    store = ensure_project(project_root)
    with pytest.raises(NotFoundError):
        store.target_get("does-not-exist")


def test_target_delete_removes_row_and_logs_delete(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = store.target_create(label="Disposable")
    tid = target["id"]

    result = store.target_delete(tid)
    assert result == {
        "id": tid,
        "label": "Disposable",
        "deleted": True,
        "dry_run": False,
        # A target that carried nothing has nothing to remove with it; the husk
        # and Stage cleanup has its own tests
        # (`test_target_delete_husk_cleanup.py`).
        "removes": {"husks": [], "stages": []},
    }
    with pytest.raises(NotFoundError):
        store.target_get(tid)

    deletes = [
        entry
        for entry in store.get_change_log()
        if entry.target_kind == "target" and entry.operation == "delete"
    ]
    assert len(deletes) == 1
    assert deletes[0].target_id == tid
    assert deletes[0].target_label_snapshot == "Disposable"


def test_target_delete_missing(project_root: Path) -> None:
    store = ensure_project(project_root)
    with pytest.raises(NotFoundError):
        store.target_delete("does-not-exist")


def test_target_lifecycle_events_land_in_change_log(project_root: Path) -> None:
    """Every target lifecycle event appears in change_log with target_kind='target'."""
    store = ensure_project(project_root)
    target = store.target_create(label="Anomaly", state="ready")
    ready_to_queued.apply(store, target["id"], actor="system")
    queued_to_inflight.apply(store, target["id"], actor="system")
    store.target_update(target["id"], active=True)
    inflight_to_completed.apply(store, target["id"], actor="system")

    target_changes = [
        entry for entry in store.get_change_log() if entry.target_kind == "target"
    ]
    operations = [(entry.operation, entry.field) for entry in target_changes]
    assert ("create", None) in operations
    assert ("ready_to_queued", "state") in operations
    assert ("queued_to_inflight", "state") in operations
    assert ("inflight_to_completed", "state") in operations
    assert ("update", "active") in operations

    create_entry = next(entry for entry in target_changes if entry.operation == "create")
    assert create_entry.target_label_snapshot == "Anomaly"


def test_target_update_logs_one_change_row_per_edited_field(project_root: Path) -> None:
    """``target_update`` logs each changed field on its own row, carrying the
    value it moved from and to.

    Asserted on fields no lifecycle transition writes — ``active`` gets an
    ``("update", "active")`` row from the completion transition as well, so it
    cannot tell the per-field logging apart from the transition's own.
    """
    store = ensure_project(project_root)
    target = store.target_create(label="Anomaly", one_off_instructions=[])

    store.target_update(
        target["id"],
        label="Anomaly II",
        one_off_instructions=["check the sign"],
        actor="human",
    )

    rows = [
        entry
        for entry in store.get_change_log()
        if entry.target_kind == "target"
        and entry.target_id == target["id"]
        and entry.operation == "update"
    ]
    by_field = {entry.field: entry for entry in rows}
    assert sorted(by_field) == ["label", "one_off_instructions"]
    assert (by_field["label"].old_value, by_field["label"].new_value) == (
        "Anomaly",
        "Anomaly II",
    )
    assert by_field["one_off_instructions"].new_value == '["check the sign"]'
    assert by_field["label"].actor == "human"
    # Every row of one update carries the same label snapshot — the label the
    # edit itself supplies, when it supplies one.
    assert {entry.target_label_snapshot for entry in rows} == {"Anomaly II"}

    # An unchanged field logs nothing: the row set is per *changed* field.
    store.target_update(target["id"], label="Anomaly II", actor="human")
    assert (
        len(
            [
                entry
                for entry in store.get_change_log()
                if entry.target_kind == "target"
                and entry.target_id == target["id"]
                and entry.operation == "update"
            ]
        )
        == 2
    )


def test_target_propose_lifecycle_event_marked_propose(project_root: Path) -> None:
    store = ensure_project(project_root)
    proposed = store.target_propose(label="Mid-project new target")
    proposals = [
        entry
        for entry in store.get_change_log()
        if entry.target_kind == "target" and entry.target_id == proposed["id"]
    ]
    assert any(entry.operation == "propose" for entry in proposals)
    assert len(proposals) == 1
    assert proposals[0].actor == "agent"


def test_list_targets_filters(project_root: Path) -> None:
    store = ensure_project(project_root)
    ready = store.target_create(label="Ready target", active=True)
    store.target_propose(label="Draft target")
    actives = store.list_targets(active=True)
    assert [t["id"] for t in actives] == [ready["id"]]
    drafts = store.list_targets(state="draft")
    assert all(t["state"] == "draft" for t in drafts)


def test_target_dependencies_must_reference_existing_targets(project_root: Path) -> None:
    store = ensure_project(project_root)
    prereq = store.target_create(label="Prereq A", state="completed")
    with pytest.raises(ValidationError, match="unknown target"):
        store.target_create(label="Dependent", dependencies=["No Such Target"])
    # An existing target resolves; the read surface names it by its authored
    # label whatever the casing of the input.
    dependent = store.target_create(label="Dependent", dependencies=["prereq a"])
    assert dependent["dependencies"] == ["Prereq A"]
    # The reference may also be given as the target's id.
    by_id = store.target_create(label="By id", dependencies=[prereq["id"]])
    assert by_id["dependencies"] == ["Prereq A"]


def test_dependencies_are_stored_as_target_ids(project_root: Path) -> None:
    """The column holds `target-<hex>` ids; labels are the read surface only."""
    store = ensure_project(project_root)
    prereq = store.target_create(label="Prereq A")
    dependent = store.target_create(label="Dependent", dependencies=["Prereq A"])
    with sqlite3.connect(store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT dependencies FROM targets WHERE id = ?", (dependent["id"],)
        ).fetchone()
    assert json.loads(row[0]) == [prereq["id"]]


def test_a_label_shaped_like_an_id_resolves_as_a_label(project_root: Path) -> None:
    """Label first: a target whose authored label happens to be another target's
    id still names itself — the precedence the hierarchy projection resolves the
    read surface by (`graph_hierarchy._target_dependency_ids`)."""
    store = ensure_project(project_root)
    id_owner = store.target_create(
        label="ID owner", target_id="target-aaaaaaaaaaaaaaaa", actor="human"
    )
    label_owner = store.target_create(
        label=id_owner["id"], target_id="target-bbbbbbbbbbbbbbbb", actor="human"
    )
    dependent = store.target_create(
        label="Dependent", dependencies=[label_owner["label"]], actor="human"
    )
    with sqlite3.connect(store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT dependencies FROM targets WHERE id = ?", (dependent["id"],)
        ).fetchone()
    assert json.loads(row[0]) == [label_owner["id"]]
    assert store.target_get(dependent["id"])["dependencies"] == [label_owner["label"]]


def test_a_staged_dependency_edit_reads_back_in_labels(project_root: Path) -> None:
    """A staged patch is part of the target payload, so its dependency list is
    named the same way the applied column is."""
    store = ensure_project(project_root)
    prereq = store.target_create(label="Prereq A")
    dependent = store.target_create(label="Dependent")
    staged = store.stage_target_pending_edit(
        dependent["id"], fields={"dependencies": ["prereq a"]}, actor="agent"
    )
    assert staged["pending_edit"]["fields"]["dependencies"] == ["Prereq A"]
    with sqlite3.connect(store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT pending_edit FROM targets WHERE id = ?", (dependent["id"],)
        ).fetchone()
    assert json.loads(row[0])["fields"]["dependencies"] == [prereq["id"]]


def test_target_cannot_depend_on_itself(project_root: Path) -> None:
    store = ensure_project(project_root)
    tid = store.target_create(label="Solo")["id"]
    with pytest.raises(ValidationError, match="depend on itself"):
        store.target_update(tid, dependencies=["Solo"], actor="human")
    # Either reference form is caught, at create as well as on an update: the
    # owner's row does not exist yet there, so the id cannot be resolved first.
    with pytest.raises(ValidationError, match="depend on itself"):
        store.target_update(tid, dependencies=[tid], actor="human")
    with pytest.raises(ValidationError, match="depend on itself"):
        store.target_create(
            label="Solo 2",
            target_id="target-cccccccccccccccc",
            dependencies=["target-cccccccccccccccc"],
            actor="human",
        )


def test_dependency_states_reports_referenced_target_state(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.target_create(label="Done prereq", state="completed")
    store.target_create(label="Open prereq", state="ready")
    store.target_create(
        label="Gated", dependencies=["Done prereq", "Open prereq"]
    )
    assert store.dependency_states(["Done prereq", "Open prereq"]) == {
        "Done prereq": "completed",
        "Open prereq": "ready",
    }


def test_rename_leaves_dependents_stored_rows_untouched(project_root: Path) -> None:
    """Dependencies are stored as target ids, so a rename writes nothing to the
    dependents and their read surface follows the new label."""
    store = ensure_project(project_root)
    a = store.target_create(label="Target A", state="ready")
    b = store.target_create(label="Target B", dependencies=["Target A"])
    c = store.target_create(
        label="Target C", dependencies=["Target A", "Target B"]
    )
    with sqlite3.connect(store.paths.db_path) as conn:
        before = {
            row[0]: row[1]
            for row in conn.execute("SELECT id, dependencies FROM targets").fetchall()
        }

    store.target_update(a["id"], label="Foo", actor="human")

    with sqlite3.connect(store.paths.db_path) as conn:
        after = {
            row[0]: row[1]
            for row in conn.execute("SELECT id, dependencies FROM targets").fetchall()
        }
    assert after == before
    assert store.target_get(b["id"])["dependencies"] == ["Foo"]
    # C keeps order; only the renamed entry reads differently.
    assert store.target_get(c["id"])["dependencies"] == ["Foo", "Target B"]
    # The read labels still resolve to the (renamed) live target.
    assert store.dependency_states(["Foo"]) == {"Foo": "ready"}


def test_rename_logs_no_dependencies_edit_on_the_dependents(project_root: Path) -> None:
    """A rename moves no dependent's stored value, so the audit trail records
    the rename alone — there is no bookkeeping edit to explain."""
    store = ensure_project(project_root)
    a = store.target_create(label="Target A")
    b = store.target_create(label="Target B", dependencies=["Target A"])

    store.target_update(a["id"], label="Foo", actor="human")

    assert not [
        entry
        for entry in store.get_change_log()
        if entry.target_kind == "target"
        and entry.target_id == b["id"]
        and entry.field == "dependencies"
    ]


def test_rename_does_not_bump_dependent_revision(project_root: Path) -> None:
    """A rename is not an edit to the dependent — it still points at the same
    target — so the dependent's revision is untouched even when it has
    current-revision work in flight."""
    store = ensure_project(project_root)
    a = store.target_create(label="Target A")
    b = store.target_create(
        label="Target B", dependencies=["Target A"], state="ready"
    )
    # Drive B into a state that has current-revision work to supersede.
    ready_to_queued.apply(store, b["id"], actor="system")
    queued_to_inflight.apply(store, b["id"], actor="system")
    before = store.target_get(b["id"])["revision"]

    store.target_update(a["id"], label="Foo", actor="human")

    after = store.target_get(b["id"])
    assert after["dependencies"] == ["Foo"]
    assert after["revision"] == before


def test_rename_matches_dependency_case_insensitively(project_root: Path) -> None:
    """Dependencies match on the case/spacing-insensitive label key, so a rename
    repairs a dependent even if its stored label differs only in case."""
    store = ensure_project(project_root)
    a = store.target_create(label="Target A")
    # Stored as the authored label "Target A" regardless of input casing.
    b = store.target_create(label="Dependent", dependencies=["target a"])
    assert store.target_get(b["id"])["dependencies"] == ["Target A"]

    store.target_update(a["id"], label="Renamed A", actor="human")
    assert store.target_get(b["id"])["dependencies"] == ["Renamed A"]


def test_rename_leaves_unrelated_dependents_untouched(project_root: Path) -> None:
    """Renaming a target nobody depends on rewrites no dependency lists."""
    store = ensure_project(project_root)
    store.target_create(label="Target A")
    other = store.target_create(label="Other")
    dependent = store.target_create(label="Dependent", dependencies=["Other"])

    store.target_update(
        store.resolve_target_ref("Target A"), label="Foo", actor="human"
    )

    assert store.target_get(dependent["id"])["dependencies"] == ["Other"]
    # No spurious dependencies change-log entry for the untouched dependent.
    assert not [
        entry
        for entry in store.get_change_log()
        if entry.target_id == dependent["id"] and entry.field == "dependencies"
    ]
    assert other["label"] == "Other"


def test_delete_drops_dangling_dependency_from_dependents(project_root: Path) -> None:
    """Deleting a target removes it from every dependent's stored dependency
    list, so no dependent is left pointing at a target that no longer exists."""
    store = ensure_project(project_root)
    a = store.target_create(label="Target A")
    b = store.target_create(label="Target B", dependencies=["Target A"])
    c = store.target_create(
        label="Target C", dependencies=["Target A", "Target B"]
    )

    store.target_delete(a["id"], actor="human")

    assert store.target_get(b["id"])["dependencies"] == []
    # C keeps its surviving dependency; only the deleted entry is removed.
    assert store.target_get(c["id"])["dependencies"] == ["Target B"]


def test_delete_lets_dependent_still_accept_new_dependencies(project_root: Path) -> None:
    """After the drop, a former dependent can be re-saved with a new dependency —
    it is no longer blocked by a dangling label the resolver would reject."""
    store = ensure_project(project_root)
    a = store.target_create(label="Target A")
    b = store.target_create(label="Target B", dependencies=["Target A"])
    d = store.target_create(label="Target D")

    store.target_delete(a["id"], actor="human")
    # Would raise "unknown target" if the dangling reference survived.
    store.target_update(b["id"], dependencies=["Target D"], actor="human")
    assert store.target_get(b["id"])["dependencies"] == ["Target D"]


def test_delete_logs_dependency_drop_per_dependent(project_root: Path) -> None:
    """Each dependent whose list is trimmed gets its own `dependencies` change-log
    entry, keyed to that dependent."""
    store = ensure_project(project_root)
    a = store.target_create(label="Target A")
    b = store.target_create(label="Target B", dependencies=["Target A"])

    store.target_delete(a["id"], actor="human")

    dep_edits = [
        entry
        for entry in store.get_change_log()
        if entry.target_kind == "target"
        and entry.target_id == b["id"]
        and entry.field == "dependencies"
    ]
    assert len(dep_edits) == 1
    assert dep_edits[0].target_label_snapshot == "Target B"
    assert '"Target A"' in (dep_edits[0].old_value or "")
    assert dep_edits[0].new_value == "[]"


def test_delete_drops_the_deleted_target_from_a_staged_edit(
    project_root: Path,
) -> None:
    """A staged patch applies through the ordinary resolver, so a reference to a
    deleted target would refuse its own acceptance — and reach the pending-edit
    surfaces as a bare id."""
    store = ensure_project(project_root)
    a = store.target_create(label="Target A", actor="human")
    b = store.target_create(label="Target B", actor="human")
    store.target_create(label="Target D", actor="human")
    store.stage_target_pending_edit(
        b["id"], fields={"dependencies": ["Target A", "Target D"]}, actor="agent"
    )

    store.target_delete(a["id"], actor="human")

    staged = store.target_get(b["id"])["pending_edit"]["fields"]["dependencies"]
    assert staged == ["Target D"]
    with sqlite3.connect(store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT pending_edit FROM targets WHERE id = ?", (b["id"],)
        ).fetchone()
    stored_staged = json.loads(row[0])["fields"]["dependencies"]
    assert len(stored_staged) == 1
    assert stored_staged[0].startswith("target-")
    # The patch is acceptable again: nothing in it names a target that is gone.
    accepted = store.resolve_target_pending_edit(b["id"], accept=True, actor="human")
    assert accepted["dependencies"] == ["Target D"]


def test_delete_logs_the_staged_drop_on_the_dependent(project_root: Path) -> None:
    """The staged rewrite is audited on the dependent, in labels, like the
    column's own drop."""
    store = ensure_project(project_root)
    a = store.target_create(label="Target A", actor="human")
    b = store.target_create(label="Target B", actor="human")
    store.stage_target_pending_edit(
        b["id"], fields={"dependencies": ["Target A"]}, actor="agent"
    )

    store.target_delete(a["id"], actor="human")

    edits = [
        entry
        for entry in store.get_change_log()
        if entry.target_kind == "target"
        and entry.target_id == b["id"]
        and entry.field == "pending_edit"
        and entry.operation == "update"
    ]
    assert len(edits) == 1
    assert edits[0].old_value == '["Target A"]'
    assert edits[0].new_value == "[]"


def test_delete_does_not_bump_dependent_revision(project_root: Path) -> None:
    """Dropping a dangling dependency is not a substantive edit to the dependent,
    so its revision (and any in-flight work) is untouched."""
    store = ensure_project(project_root)
    a = store.target_create(label="Target A")
    b = store.target_create(
        label="Target B", dependencies=["Target A"], state="ready"
    )
    ready_to_queued.apply(store, b["id"], actor="system")
    queued_to_inflight.apply(store, b["id"], actor="system")
    before = store.target_get(b["id"])["revision"]

    store.target_delete(a["id"], actor="human")

    after = store.target_get(b["id"])
    assert after["dependencies"] == []
    assert after["revision"] == before


def test_target_update_runs_in_a_single_transaction(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One connection carries the whole update: the row read, the gate
    classification, the write, its `change_log` rows, the revision bump, and the
    row read back. The returned row is therefore the row the write produced, and
    work landing mid-call cannot slip past the gate it opened."""
    store = ensure_project(project_root)
    target = store.target_create(label="Anomaly", deliverables=["d"], state="ready")
    tid = target["id"]
    # `blocked` — the current revision has work, so a content edit gates. Not
    # `inflight`: a live loop refuses the edit outright rather than gating it,
    # so there would be no classification to observe.
    ready_to_queued.apply(store, tid, actor="system")
    queued_to_inflight.apply(store, tid, actor="system")
    brief = store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0,
        round=1, payload={},
    )
    store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0,
        round=1, brief_id=brief["id"],
        payload={"blocked": True, "blocked_on": "an upstream result"},
    )
    inflight_to_blocked.apply(store, tid, actor="system")

    real_connect = sqlite3.connect
    opened: list[str] = []

    def counting_connect(*args, **kwargs):
        opened.append("connect")
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", counting_connect)

    staged = store.target_update(
        tid, actor="agent", stage_when_gated=True, deliverables=["d", "f"]
    )
    assert len(opened) == 1
    assert staged["staged_pending_edit"] is True
    assert staged["deliverables"] == ["d"]
    assert staged["pending_edit"]["fields"] == {"deliverables": ["d", "f"]}

    # The human's own edit applies through the same single connection. It runs
    # second because it bumps: the fresh revision carries no produced work, so a
    # staged classification would have nothing left to observe.
    opened.clear()
    applied = store.target_update(tid, actor="human", deliverables=["d", "e"])
    assert len(opened) == 1
    assert applied["deliverables"] == ["d", "e"]
