"""The staged install of a Pull or a Move Base (sharing.md §"Installing Pull and Move Base").

Every scenario runs through real workspaces sharing one origin folder: a Push
through `publish.py`, a Pull or a Move Base through `operations.py`, and the
install through its three phases. Crashes are injected by raising from a
monkeypatched write, with the in-process cleanup a dead process would never
reach switched off, and recovery then runs as it would at daemon start.
"""

from __future__ import annotations

import errno
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from openphysics.common import utc_seconds_ago
from openphysics.errors import (
    ConflictError,
    CaptureUnstableError,
    InstallIncompleteError,
    InstallInProgressError,
    PreviewStaleError,
    PublicationInProgressError,
    ValidationError,
)
from openphysics.sharing import bookkeeping, install as install_module, operations
from openphysics.sharing import origin as origin_module
from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.diff import (
    changed_fields,
    comparable_checkpoint,
    comparable_workspace,
    diff_states,
    state_payloads,
)
from openphysics.sharing.families import APPLY_ORDER, SETTINGS_FAMILIES, family_for
from openphysics.sharing.materialize import materialize
from openphysics.sharing.install import (
    build_install_plan,
    commit_install,
    finish_install,
    recover_install,
    stage_install,
    staging_directory,
    staging_root,
)
from openphysics.sharing.publish import prepare_push, publish_attempt
from openphysics.sharing.reconcile import apply_choices
from openphysics.sharing.types import FileAnchor, FileEntry, InstallPlan, ReconciliationPlan, UnitRef
from openphysics.store import OpenPhysicsStore, ensure_project
from openphysics.store import _internal as store_internal
from openphysics.store import papers as papers_module
from openphysics.workflow.transitions import inflight_to_ready, queued_to_inflight, ready_to_queued

import checkpoint_lab
from install_lab import (
    Share,
    WindowsOs,
    conversation,
    conversation_rows,
    destination,
    edges,
    node_rows,
    verify,
)
from sharing_lab import (
    file_import,
    goal,
    import_rows,
    imported,
    node,
    paper,
    record_directory,
    uid,
    write,
)
from test_graph_family_round_trip import build_fixture


PERSONAL = ("main_agent", "preferences", "presentation", "restricted_literature", "user_notes")

#: How long a crossing test waits for its install thread to start and to end.
#: Each wait returns as soon as the thread gets there, so the bound only keeps
#: a deadlock from holding the run.
_INSTALL_THREAD_WAIT_SECONDS = 60


def _incoming_answers(preview: Any) -> dict[str, str]:
    """Every unresolved choice answered with the incoming side."""
    return {choice_id: preview.plan.sources[0] for choice_id in preview.plan.unresolved}


def _roster(store: OpenPhysicsStore):
    return lambda staff: store.update_staff_setting(list(staff))


def _accept(staff: Any) -> None:
    """A roster validation that accepts every roster."""


def _full_share(tmp_path: Path) -> tuple[Share, OpenPhysicsStore, str]:
    """A personal origin whose one checkpoint carries a unit of every family."""
    share = Share(tmp_path, audience="personal")
    source = share.workspace("source", build_fixture)
    write(source, "write-up/intro.tex", "\\section{Intro}")
    write(source, "user-notes/idea.md", "an idea")
    write(source, ".openphysics/main_agent/roadmap.md", "# Roadmap")
    record_directory(source, "calc.1_R1", {"run.py": "print(1)", "out/result.txt": "1"})
    write(source, "openphysics-imports/notes/a.md", "an import")
    source.set_onboarded_files(
        [{"import_id": "imp-1111111111111111", "path": "openphysics-imports/notes",
          "build_policy": "buildable", "origin": "/elsewhere"}]
    )
    paper(source, {"arxiv_id": "2501.00001"}, note="a buildable read")
    paper(source, {"doi": "10.1000/xyz"}, build_policy="do_not_build", note="a restricted read")
    return share, source, share.push(source, PERSONAL)


def _instrument(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int | None, str | None]]:
    """Record each owner helper, bookkeeping and marker call: its batch and the marker phase."""
    calls: list[tuple[str, int | None, str | None]] = []
    names = [
        name
        for name in dir(OpenPhysicsStore)
        if name.startswith(("apply_shared_", "delete_shared_"))
    ] + ["set_sharing_install_phase", "upsert_sharing_pending_source", "bump_revisions"]
    for name in names:
        original = getattr(OpenPhysicsStore, name)

        def wrapper(self: OpenPhysicsStore, *args: Any, _name: str = name, _original: Any = original, **kwargs: Any) -> Any:
            batch = getattr(self._write_batch_local, "conn", None)
            marker = self.get_sharing_install_state()
            calls.append((
                _name if _name != "set_sharing_install_phase" else f"phase:{args[0]}",
                None if batch is None else id(batch),
                None if marker is None else marker["phase"],
            ))
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(OpenPhysicsStore, name, wrapper)
    return calls


# --- the commit ------------------------------------------------------------


def test_a_pull_runs_every_helper_in_the_contract_order_in_one_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every bulk helper in `APPLY_ORDER`, the derived-state pass, the draft and the
    marker's move to `finishing` share one batch while the marker reads
    `committing`; the result is the checkpoint, family for family."""
    share, _, checkpoint = _full_share(tmp_path)
    receiver = share.workspace("receiver")
    bookkeeping.select_scope(receiver, share.origin_id, PERSONAL)
    preview = share.preview_pull(receiver, checkpoint)
    calls = _instrument(monkeypatch)

    assert operations.apply_preview(
        receiver, receiver.paths, preview, _incoming_answers(preview),
        set_roster=_roster(receiver), validate_roster=_accept,
    ) is None

    helpers = [
        family_for(name).APPLY
        for name in APPLY_ORDER
        if getattr(family_for(name), "APPLY", None) is not None
    ]
    written = {
        family_for(key.partition(":")[0]).APPLY for key in preview.plan.writes
    } - {None}
    applied = [name for name, _, _ in calls if name in helpers]
    assert applied == [helper for helper in helpers if helper in applied]
    assert set(applied) == written
    assert len(written) >= 20
    committed = calls[: [name for name, _, _ in calls].index("phase:finishing") + 1]
    batches = {batch for name, batch, _ in committed if name != "phase:committing"}
    assert len(batches) == 1 and None not in batches
    assert {phase for name, _, phase in committed if name != "phase:committing"} == {"committing"}
    order = [name for name, _, _ in committed]
    assert order.index(applied[-1]) < order.index("apply_shared_derived_state")
    assert order.index("apply_shared_derived_state") < order.index("upsert_sharing_pending_source")
    assert order[-1] == "phase:finishing"

    result = diff_states(
        comparable_workspace(receiver, receiver.paths, PERSONAL),
        comparable_checkpoint(preview.materializations[checkpoint], PERSONAL),
    )
    assert {
        name for name, family in result.families.items()
        if family.added or family.removed or family.changed
    } == set()
    assert receiver.get_sharing_install_state() is None
    assert not staging_root(receiver.paths).exists() or not any(staging_root(receiver.paths).iterdir())
    pending = share.draft(receiver).pending_sources
    assert [row.source_checkpoint for row in pending] == [checkpoint]


def test_each_written_unit_is_installed_as_the_plan_wrote_it(tmp_path: Path) -> None:
    """A written unit is the unit's whole result: an edge, a tag or a Stage product
    the plan no longer lists goes, and a lock the plan leaves alone stays."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "A", "a", g, tags=["t1", "t2"])
    node(theirs, "B", "b", g, dependencies=["A"])
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    verify(ours, "A")
    ours.lock_node(label="A", actor="human")

    node(theirs, "A", "a", g, tags=["t1"], notes="annotated", update=True)
    node(theirs, "B", "b", g, dependencies=[], update=True)
    second = share.push(theirs)
    preview = share.pull(ours, second)

    assert ("B", "A") not in edges(ours)
    assert node_rows(ours)["A"]["status"] == "locked"
    installed = state_payloads(comparable_workspace(ours, ours.paths, ()))
    for key, payload in preview.plan.writes.items():
        name, _, unit_id = key.partition(":")
        assert changed_fields(name, installed[name][unit_id], payload) == (), key
    for unit in preview.plan.deletions:
        assert unit.unit_id not in installed.get(unit.family, {})


# --- product judgments ------------------------------------------------------


def _standing(store: OpenPhysicsStore, goal: str) -> dict[tuple[str, str], bool]:
    """Whether each judged product's standing verdict counts, by (kind, ref), read
    through the derivation the completion gate reads."""
    standing: dict[tuple[str, str], bool] = {}
    for critic in store.critic_role_sets_for_target(target_id=goal, revision=0):
        for row in store.open_product_approval_rows_for_target(
            target_id=goal, critic_role_set=critic, verdict_threshold="WARNING", revision=0
        ):
            if row["standing"] is not None:
                standing[(row["kind"], row["ref"])] = row["judged"]
    return standing


def _judged_kinds(store: OpenPhysicsStore) -> dict[str, tuple[str, str]]:
    with store.read_transaction() as conn:
        rows = conn.execute(
            "SELECT product_kind, product_ref, judged_hash FROM product_judgments "
            "WHERE product_kind != 'prenode'"
        ).fetchall()
    return {row["product_kind"]: (row["product_ref"], row["judged_hash"]) for row in rows}


def _pull_everything(share: Share, receiver: OpenPhysicsStore, checkpoint: str) -> None:
    bookkeeping.select_scope(receiver, share.origin_id, PERSONAL)
    preview = share.preview_pull(receiver, checkpoint)
    assert operations.apply_preview(
        receiver, receiver.paths, preview, _incoming_answers(preview),
        set_roster=_roster(receiver), validate_roster=_accept,
    ) is None


def test_a_pull_carries_each_product_kinds_verdict_and_it_stands_on_arrival(
    tmp_path: Path,
) -> None:
    """A verdict on a write-up file, a code directory and the Goal's whole work
    arrives with its product, its reference and its hash, and the receiving side's
    own derivation reads each as counting: the product arrived unchanged, and a
    hash taken over uids is the same in both workspaces (sharing.md §"Product
    hashes")."""
    share, source, checkpoint = _full_share(tmp_path)
    receiver = share.workspace("receiver")
    _pull_everything(share, receiver, checkpoint)

    carried = _judged_kinds(receiver)
    assert carried == _judged_kinds(source)
    assert set(carried) == {"file", "directory", "target_completion"}
    goal = carried["target_completion"][0]
    standing = _standing(receiver, goal)
    assert standing == _standing(source, goal)
    assert standing[("file", carried["file"][0])] is True
    assert standing[("directory", carried["directory"][0])] is True
    assert standing[("target_completion", "target-completion")] is True


def test_a_verdict_whose_product_arrived_changed_lapses_on_the_receiving_side(
    tmp_path: Path,
) -> None:
    """Capture copies the stored hash and never recomputes it, so a file edited
    after its verdict travels with the verdict's hash beside the new bytes, and
    the receiving side reads the verdict as lapsed, as the sender does."""
    share, source, _ = _full_share(tmp_path)
    ref, judged = _judged_kinds(source)["file"]
    write(source, ref, "\\section{The bound, revised}")
    checkpoint = share.push(source, PERSONAL)
    receiver = share.workspace("receiver")
    _pull_everything(share, receiver, checkpoint)

    assert _judged_kinds(receiver)["file"] == (ref, judged)
    goal = _judged_kinds(receiver)["target_completion"][0]
    assert _standing(receiver, goal)[("file", ref)] is False
    assert _standing(source, goal)[("file", ref)] is False
    assert _standing(receiver, goal)[("directory", _judged_kinds(receiver)["directory"][0])] is True


def test_a_pulled_write_up_verdict_is_decided_under_the_files_own_unit(
    tmp_path: Path,
) -> None:
    """A verdict on a write-up file follows the file into the contribution, not
    the Goal of the round it was cast in, and a verdict on a literature note the
    literature entry whose folder holds it (sharing.md § Complete-Goal closure):
    the pending source records those units."""
    from openphysics.sharing.canonical import file_unit_id
    from openphysics.sharing.types import FileAnchor, UnitRef
    from openphysics.store.product_judgments import Product

    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    write(theirs, "write-up/intro.tex", "\\section{Intro}")
    read = paper(theirs, {"arxiv_id": "2501.00002"}, note="a close read")
    note = f"literature/{read['folder']}/read.md"
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)

    for ref in ("write-up/intro.tex", note):
        theirs.judge_product(
            product_kind="file",
            product_ref=ref,
            hash=theirs.live_product_hash(Product(kind="file", ref=ref)),
            critic_role_set="writer-critic",
            verdict="NOISSUE",
            feedback="it stands",
            round=0,
            target_id=g,
            revision=0,
        )
    second = share.push(theirs)
    share.pull(ours, second)

    (pending,) = [
        row for row in share.draft(ours).pending_sources if row.source_checkpoint == second
    ]
    units = {decided.unit for decided in pending.units}
    assert units == {
        UnitRef("research_file", file_unit_id(FileAnchor(kind="project"), "write-up/intro.tex")),
        UnitRef("literature_entry", "arxiv:2501.00002"),
    }


# --- the derived-state pass ------------------------------------------------


def test_a_pulled_concern_flags_the_local_dependents_below_it(tmp_path: Path) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "A", "a", g)
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    node(ours, "C", "c", g, dependencies=["A"])
    node(ours, "D", "d", g, dependencies=["C"])

    theirs.flag_node(label="A", reason="a sign error", actor="human")
    share.pull(ours, share.push(theirs))

    rows = node_rows(ours)
    assert rows["A"]["flagged"] == 1
    for label in ("C", "D"):
        assert rows[label]["flagged"] == 0
        assert ours.get_node(label).node.flag_inherited_from == "A"


def test_a_review_pass_over_a_changed_dependency_is_cleared(tmp_path: Path) -> None:
    """The pass on B was taken over the old A; the Pull changes A, so B's pass no
    longer applies and goes with a `clear_review_pass` row (design section 7)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "A", "a", g)
    node(theirs, "B", "b", g, dependencies=["A"])
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    verify(ours, "A")
    verify(ours, "B")
    assert node_rows(ours)["B"]["status"] == "verified"

    node(theirs, "A", "a, corrected", g, update=True)
    share.pull(ours, share.push(theirs))

    rows = node_rows(ours)
    assert rows["A"]["content"] == "a, corrected"
    assert rows["B"]["review_state"] == "unreviewed"
    assert rows["B"]["status"] == "provisional"
    cleared = [
        row for row in ours.get_change_log(limit=50, operations=["clear_review_pass"])
        if row.reason == install_module._STALE_REVIEW_REASON
    ]
    assert len(cleared) == 1


def test_the_promotion_closure_verifies_what_the_pulled_reviews_earn(tmp_path: Path) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "A", "a", g)
    node(theirs, "B", "b", g, dependencies=["A"])
    node(theirs, "C", "c", g, dependencies=["B"])
    verify(theirs, "A")
    verify(theirs, "B")
    ours = share.workspace("ours")

    share.pull(ours, share.push(theirs))

    rows = node_rows(ours)
    assert (rows["A"]["status"], rows["B"]["status"], rows["C"]["status"]) == (
        "verified", "verified", "provisional",
    )


def test_a_deleted_node_repairs_the_dependents_the_result_keeps(tmp_path: Path) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "A", "a", g)
    node(theirs, "B", "b", g, dependencies=["A"])
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    node(ours, "C", "c", g, dependencies=["A"])
    a_uid, b_uid = uid(ours, "A"), uid(ours, "B")

    theirs.delete_node(label="B", actor="human")
    theirs.delete_node(label="A", actor="human")
    preview = share.preview_pull(ours, share.push(theirs))
    answers = {f"removal:node:{a_uid}": "deleted", f"removal:node:{b_uid}": "deleted"}
    assert set(preview.plan.unresolved) == set(answers)
    assert operations.apply_preview(ours, ours.paths, preview, answers) is None

    rows = node_rows(ours)
    assert set(rows) == {"C"}
    assert edges(ours) == set()
    assert rows["C"]["flagged"] == 1
    assert rows["C"]["flag_reason"] == "upstream deleted: A"


# --- recovery --------------------------------------------------------------


def _pull_plan(tmp_path: Path) -> tuple[Share, OpenPhysicsStore, Any]:
    """A receiver and the install plan of a Pull bringing nodes and three files."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "A", "a", g)
    for name in ("one", "two", "three"):
        write(theirs, f"write-up/{name}.tex", name)
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, share.push(theirs))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        preview.plan, scope=preview.scope,
    )
    return share, ours, plan


def _untouched(share: Share, store: OpenPhysicsStore) -> None:
    assert node_rows(store) == {}
    assert not (store.paths.root / "write-up").exists()
    assert share.draft(store).pending_sources == ()
    assert store.get_sharing_install_state() is None
    assert not any(staging_root(store.paths).iterdir())


def test_upgrade_preserves_a_v5_pull_between_stage_and_commit(tmp_path: Path) -> None:
    share, ours, plan = _pull_plan(tmp_path)
    with sqlite3.connect(ours.paths.db_path) as conn:
        conn.executescript("""
            ALTER TABLE nodes ADD COLUMN flag_source_node_id INTEGER
                REFERENCES nodes(node_id) ON DELETE SET NULL;
            CREATE INDEX idx_nodes_flag_source ON nodes(flag_source_node_id);
            PRAGMA user_version = 5;
        """)

    # A v5 installer stages, commits and finishes without the new lock.
    with ours._schema_bootstrap():
        install_id = stage_install(ours, ours.paths, share.origin, plan)
    marker = ours.get_sharing_install_state()
    upgrade = OpenPhysicsStore(ours.paths.root)
    with pytest.raises(InstallInProgressError):
        upgrade.ensure_project()
    assert ours.get_sharing_install_state() == marker
    assert staging_directory(ours.paths, install_id).is_dir()
    with ours._schema_bootstrap():
        commit_install(ours, ours.paths, install_id)
        finish_install(ours, ours.paths, install_id)

    upgrade.ensure_project()
    assert upgrade.get_node("A").node.label == "A"
    assert (ours.paths.root / "write-up" / "one.tex").read_text() == "one"
    assert ours.get_sharing_install_state() is None


def test_early_v6_local_reviews_are_recovered_using_the_pull_evidence(tmp_path, monkeypatch):
    from openphysics.store import node_review_judgments

    share = Share(tmp_path)
    source, receiver = share.workspace("source"), share.workspace("receiver")
    uid = node(source, "N", "result", goal(source, "G"))
    source.flag_node(label="N", actor="human", reason="imported concern")
    checkpoint = share.push(source)
    share.pull(receiver, checkpoint)
    install = share.draft(receiver).pending_sources[0]
    monkeypatch.setattr(node_review_judgments, "utc_now", lambda: install.considered_at)
    judgments = [
        receiver.judge_node(label="N", actor="human", verdict="WARNING", feedback="local defect"),
        receiver.judge_node(label="N", actor="agent", verdict="NOISSUE", feedback="local pass"),
    ]
    # Persist the first-switch shapes over a real Pull and its local reviews.
    # A fixture without the receipt and checkpoint cannot prove the binding.
    with receiver._write_transaction() as conn:
        conn.execute(
            "UPDATE project_state_values SET value_json = ?, updated_at = ? WHERE key = ?",
            (json.dumps("flagrev-installed"), install.considered_at, f"flag_generation:{uid}"),
        )
        conn.executemany(
            "UPDATE change_log SET old_value = ?, reason = NULL "
            "WHERE operation = 'judge_node' AND new_value = ?",
            [(j["judgment_id"], j["verdict"]) for j in judgments],
        )
    detail = receiver.get_node_full("N")
    assert detail.active_flag_judgment.feedback == "local defect"
    assert detail.clear_suggestion_judgment.feedback == "local pass"

    ambiguous = share.workspace("ambiguous")
    source.judge_node(label="N", actor="human", verdict="WARNING", feedback="remote defect")
    source.judge_node(label="N", actor="agent", verdict="NOISSUE", feedback="remote pass")
    new_checkpoint = share.push(source)
    share.pull(ambiguous, new_checkpoint)
    with ambiguous._write_transaction() as conn:
        conn.execute(
            "UPDATE project_state_values SET value_json = ? WHERE key = ?",
            (json.dumps("flagrev-imported"), f"flag_generation:{uid}"),
        )
    detail = ambiguous.get_node_full("N")
    assert detail.active_flag_judgment is None
    assert detail.clear_suggestion_judgment is None
    assert ambiguous.sweep_agent_clearable_flags() == {"cleared": []}
    assert receiver.sweep_agent_clearable_flags() == {"cleared": ["N"]}


def test_anchorless_migration_history_travels_with_the_affected_nodes(tmp_path):
    share = Share(tmp_path)
    source, receiver = share.workspace("source"), share.workspace("receiver")
    target = goal(source, "G")
    tip = node(source, "T", "tip", target)
    member = node(source, "B", "dependent", target)
    # The v5 hand-clear left B unflagged despite its edge to T.
    with sqlite3.connect(source.paths.db_path) as conn:
        conn.executescript("""
            ALTER TABLE nodes ADD COLUMN flag_source_node_id INTEGER
                REFERENCES nodes(node_id) ON DELETE SET NULL;
            CREATE INDEX idx_nodes_flag_source ON nodes(flag_source_node_id);
            PRAGMA user_version = 5;
        """)
        conn.execute("UPDATE nodes SET flagged = 1, flag_reason = 'concern' WHERE uid = ?", (tip,))
        conn.execute(
            "INSERT INTO dependencies (node_id, depends_on_node_id) "
            "SELECT child.node_id, parent.node_id FROM nodes child, nodes parent "
            "WHERE child.uid = ? AND parent.uid = ?", (member, tip),
        )
    source.ensure_project()
    share.pull(receiver, share.push(source))
    for store in (source, receiver):
        detail = store.get_node_full("B")
        assert detail.node.flag_inherited_from == "T"
        (migration,) = [row for row in detail.change_history if row.operation == "flag_cascade"]
        record = json.loads(migration.new_value)
        assert record["cause"] == "migration"
        assert record["stamped"][0]["uid"] == member
        assert record["stamped"][0]["source_uid"] == tip


def test_a_crash_while_staging_is_discarded_at_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share, ours, plan = _pull_plan(tmp_path)
    monkeypatch.setattr(install_module, "_discard", lambda *args: None)
    monkeypatch.setattr(install_module, "_write_journal", _raise)

    with pytest.raises(RuntimeError):
        stage_install(ours, ours.paths, share.origin, plan)
    assert ours.get_sharing_install_state()["phase"] == "staging"
    monkeypatch.undo()

    recover_install(ours, ours.paths)
    _untouched(share, ours)


def test_a_crash_while_committing_rolls_back_and_is_discarded_at_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share, ours, plan = _pull_plan(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    monkeypatch.setattr(install_module, "_discard", lambda *args: None)
    monkeypatch.setattr(OpenPhysicsStore, "upsert_sharing_pending_source", _raise)

    with pytest.raises(RuntimeError):
        commit_install(ours, ours.paths, install_id)
    assert ours.get_sharing_install_state()["phase"] == "committing"
    monkeypatch.undo()

    recover_install(ours, ours.paths)
    _untouched(share, ours)


def test_a_crash_while_finishing_is_replayed_at_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commit is the durable decision: a crash after it finishes, never rolls back."""
    share, ours, plan = _pull_plan(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    moves = {"count": 0}
    real_replace = install_module.os.replace

    def crashing_replace(source: Any, destination: Any) -> None:
        moves["count"] += 1
        if moves["count"] == 2:
            raise RuntimeError("the process stopped")
        real_replace(source, destination)

    monkeypatch.setattr(install_module.os, "replace", crashing_replace)
    with pytest.raises(RuntimeError):
        finish_install(ours, ours.paths, install_id)
    monkeypatch.undo()
    with ours._schema_bootstrap():
        assert ours.get_sharing_install_state()["phase"] == "finishing"
        assert set(node_rows(ours)) == {"A"}

    recover_install(ours, ours.paths)

    for name in ("one", "two", "three"):
        assert (ours.paths.root / f"write-up/{name}.tex").read_text() == name
    assert ours.get_sharing_install_state() is None
    assert not staging_directory(ours.paths, install_id).exists()
    assert [row.source_checkpoint for row in share.draft(ours).pending_sources] == [plan.checkpoint_id]


def test_the_finishing_replay_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash between applying a step and marking it done replays the step.

    File moves are marked in batches, once the directories they changed are
    durable, so a crash inside a batch leaves every step of it unmarked, and
    recovery replays them all; a move whose staged file is gone is a no-op."""
    share, ours, plan = _pull_plan(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    real_replay = install_module._replay
    replayed: list[int] = []

    def crash_after_applying(store: Any, paths: Any, staging: Any, step: Any, *rest: Any) -> Any:
        outcome = real_replay(store, paths, staging, step, *rest)
        replayed.append(int(step["step"]))
        if len(replayed) == 2:
            raise RuntimeError("the process stopped before marking the step done")
        return outcome

    monkeypatch.setattr(install_module, "_replay", crash_after_applying)
    with pytest.raises(RuntimeError):
        finish_install(ours, ours.paths, install_id)
    monkeypatch.undo()

    journal = staging_directory(ours.paths, install_id) / install_module.JOURNAL_NAME
    steps, done = install_module._read_journal(journal)
    assert done == set()
    recover_install(ours, ours.paths)
    for name in ("one", "two", "three"):
        assert (ours.paths.root / f"write-up/{name}.tex").read_text() == name
    assert ours.get_sharing_install_state() is None


def _root_rewrite(tmp_path: Path) -> tuple[Share, OpenPhysicsStore, Any]:
    """A receiver holding an import root, and the plan of a Pull that revises
    one of its members: the install deletes the root and moves its members back."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    node(theirs, "A", "a", goal(theirs, "G"))
    imported(theirs, "imp-1111111111111111", "openphysics-imports/notes", {"a.md": "one", "sub/b.md": "two"})
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    write(theirs, "openphysics-imports/notes/a.md", "one, revised")
    preview = share.preview_pull(ours, share.push(theirs))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        preview.plan, scope=preview.scope,
    )
    return share, ours, plan


def _directory_fsyncs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    """How many directory fsyncs the root rewrite's finishing makes."""
    share, ours, plan = _root_rewrite(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    calls: list[Path] = []
    real = origin_module._fsync_directory
    monkeypatch.setattr(origin_module, "_fsync_directory", lambda path: (calls.append(path), real(path)))
    finish_install(ours, ours.paths, install_id)
    monkeypatch.undo()
    return len(calls)


def test_a_crash_at_any_mark_of_a_root_rewrite_recovers_the_roots_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deletion is marked on its own, once its parent directory is durable,
    and before any move into the deleted root starts: a crash before any mark,
    the batch's after its moves included, leaves recovery a replay that puts the
    root's members back as the commit decided."""
    fsyncs = _directory_fsyncs(tmp_path / "count", monkeypatch)
    assert fsyncs >= 2
    for crash_at in range(1, fsyncs + 1):
        share, ours, plan = _root_rewrite(tmp_path / f"crash-{crash_at}")
        install_id = stage_install(ours, ours.paths, share.origin, plan)
        journal = staging_directory(ours.paths, install_id) / install_module.JOURNAL_NAME
        steps, _ = install_module._read_journal(journal)
        assert [step["path"] for step in steps if step["op"] == "delete"] == ["openphysics-imports/notes"]
        commit_install(ours, ours.paths, install_id)
        calls = {"count": 0}
        real = origin_module._fsync_directory

        def crash(directory: Path) -> None:
            calls["count"] += 1
            if calls["count"] == crash_at:
                raise RuntimeError("the process stopped before the step's mark")
            real(directory)

        monkeypatch.setattr(origin_module, "_fsync_directory", crash)
        with pytest.raises(RuntimeError):
            finish_install(ours, ours.paths, install_id)
        monkeypatch.undo()

        recover_install(ours, ours.paths)

        root = ours.paths.root / "openphysics-imports/notes"
        assert (root / "a.md").read_text() == "one, revised", crash_at
        assert (root / "sub/b.md").read_text() == "two", crash_at
        assert ours.get_sharing_install_state() is None


def test_recovery_removes_install_staging_no_marker_names(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ours = share.workspace("ours")
    root = staging_root(ours.paths)
    (root / "install-0123456789abcdef").mkdir(parents=True)
    (root / "push-0123456789abcdef").mkdir(parents=True)

    recover_install(ours, ours.paths)

    assert sorted(entry.name for entry in root.iterdir()) == ["push-0123456789abcdef"]


def _raise(*args: Any, **kwargs: Any) -> Any:
    raise RuntimeError("the process stopped")


# --- running agents, settings, projection moves --------------------------------


def _horizon(share: Share) -> tuple[OpenPhysicsStore, str, Path]:
    """Their Goal Horizon with a working directory holding `run.py`."""
    theirs = share.workspace("theirs")
    g = theirs.target_create(label="Horizon", deliverables=["x"], state="ready", actor="human")["id"]
    workdir = theirs.paths.root / "calculations" / "horizon.0"
    workdir.mkdir(parents=True)
    (workdir / ".openphysics-target").write_text(json.dumps({"target_id": g, "revision": 0}))
    (workdir / "run.py").write_text("print(1)")
    return theirs, g, workdir


def test_an_install_replaces_the_working_directory_of_a_goal_in_flight(tmp_path: Path) -> None:
    """Running agents are the user's to stop (ruling R51): a Goal `inflight` here
    neither holds nor refuses the install of its working directory."""
    share = Share(tmp_path)
    theirs, g, workdir = _horizon(share)
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    ready_to_queued.apply(ours, g, actor="system")
    queued_to_inflight.apply(ours, g, actor="system")
    (workdir / "run.py").write_text("print(2)")
    preview = share.preview_pull(ours, share.push(theirs))

    started = time.monotonic()
    assert operations.apply_preview(ours, ours.paths, preview) is None

    assert time.monotonic() - started < store_internal._INSTALL_WAIT_SECONDS
    installed = next((ours.paths.root / "calculations").iterdir())
    assert (installed / "run.py").read_text() == "print(2)"
    assert ours.target_get(g)["state"] == "inflight"
    assert ours.get_sharing_install_state() is None


@pytest.mark.parametrize("leaves_inflight", [False, True])
def test_a_collaborators_goal_in_flight_never_holds_a_later_pull(
    tmp_path: Path, leaves_inflight: bool
) -> None:
    """A Goal that arrives `inflight` lands with no local worker; the collaborator's
    later changes to its working directory install, whether or not their Goal has
    since left `inflight` (fleet review library-022, ruling R51)."""
    share = Share(tmp_path)
    theirs, g, workdir = _horizon(share)
    ready_to_queued.apply(theirs, g, actor="system")
    queued_to_inflight.apply(theirs, g, actor="system")
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    assert ours.target_get(g)["state"] == "inflight"
    if leaves_inflight:
        inflight_to_ready.apply(theirs, g, actor="human")
    (workdir / "run.py").write_text("print(2)")
    preview = share.preview_pull(ours, share.push(theirs))

    assert operations.apply_preview(ours, ours.paths, preview) is None

    installed = next((ours.paths.root / "calculations").iterdir())
    assert (installed / "run.py").read_text() == "print(2)"


def test_an_install_never_waits_for_a_main_session_in_its_turn(tmp_path: Path) -> None:
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs")
    write(theirs, ".openphysics/main_agent/roadmap.md", "# Roadmap")
    checkpoint = share.push(theirs, ("main_agent",))
    ours = share.workspace("ours")
    bookkeeping.select_scope(ours, share.origin_id, ("main_agent",))
    ours.mark_turn_running(session_id="main-1")
    preview = share.preview_pull(ours, checkpoint)

    started = time.monotonic()
    assert operations.apply_preview(ours, ours.paths, preview) is None

    assert time.monotonic() - started < store_internal._INSTALL_WAIT_SECONDS
    assert (ours.paths.root / ".openphysics/main_agent/roadmap.md").read_text() == "# Roadmap"
    assert ours.main_sessions_in_turn() == ["main-1"]


def test_settings_leaves_apply_in_finishing_from_the_staged_file(tmp_path: Path) -> None:
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs")
    theirs.patch_config("workflow.auto_guidance", True)
    theirs.patch_config("research_question", "Does the horizon obey an area law?")
    checkpoint = share.push(theirs, ("preferences",))
    ours = share.workspace("ours")
    bookkeeping.select_scope(ours, share.origin_id, ("preferences",))
    preview = share.preview_pull(ours, checkpoint)
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[checkpoint],
        apply_choices(preview.plan, _incoming_answers(preview)), scope=preview.scope,
    )
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    staging = staging_directory(ours.paths, install_id)
    staged = json.loads((staging / install_module.SETTINGS_NAME).read_text())
    assert staged["research_context"]["research_question"] == "Does the horizon obey an area law?"
    assert staged["operational_preferences"]["workflow"]["auto_guidance"] is True

    commit_install(ours, ours.paths, install_id)
    assert ours.load_config().get("research_question") != "Does the horizon obey an area law?"
    finish_install(ours, ours.paths, install_id, set_roster=_roster(ours))

    config = ours.load_config()
    assert config["research_question"] == "Does the horizon obey an area law?"
    assert config["workflow"]["auto_guidance"] is True


def test_the_projection_move_precedes_the_paper_folder_files(tmp_path: Path) -> None:
    """A higher-priority identifier renames the paper's folder; the move is the
    first step, so the note file finds the folder already renamed."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    paper(theirs, {"arxiv_id": "2501.00001", "inspire_texkey": "Doe:2025abc"}, note="a read")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    local = paper(ours, {"arxiv_id": "2501.00001"})
    (ours.paths.literature_dir / local["folder"]).mkdir(parents=True, exist_ok=True)
    (ours.paths.literature_dir / local["folder"] / "cite.bib").write_text("@article{x,}")
    preview = share.preview_pull(ours, checkpoint)
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[checkpoint],
        apply_choices(preview.plan, _incoming_answers(preview)), scope=preview.scope,
    )
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    steps, _ = install_module._read_journal(
        staging_directory(ours.paths, install_id) / install_module.JOURNAL_NAME
    )
    assert steps[0]["op"] == "move" and steps[0].get("projection") is True
    paper_moves = [
        step for step in steps
        if step["op"] == "move" and (step.get("anchor") or {}).get("kind") == "paper_dir"
    ]
    assert paper_moves and all(steps.index(step) > 0 for step in paper_moves)

    finish_install(ours, ours.paths, install_id)

    folder = ours.find_paper({"arxiv_id": "2501.00001"})["folder"]
    assert folder != local["folder"]
    assert (ours.paths.literature_dir / folder / "read.md").read_text() == "a read"
    assert (ours.paths.literature_dir / folder / "cite.bib").exists()
    assert not (ours.paths.literature_dir / local["folder"]).exists()


# --- a paper's tier is the workspace's own -------------------------------------

_PAPER = {"arxiv_id": "2501.00003"}
_PAPER_UNIT = "arxiv:2501.00003"


def _tier(store: OpenPhysicsStore) -> int:
    return int(store.find_paper(_PAPER)["tier"])


def _paper_entries(store: OpenPhysicsStore, share: Share, checkpoint: str) -> list[Any]:
    """What a Diff of the workspace against ``checkpoint`` says of the paper."""
    result = diff_states(
        comparable_workspace(store, store.paths, ()),
        comparable_checkpoint(materialize(share.origin, checkpoint, store.paths), ()),
    )
    return [
        entry
        for name in ("literature_entry", "restricted_literature_entry")
        if name in result.families
        for entry in (
            *result.families[name].added,
            *result.families[name].removed,
            *result.families[name].changed,
        )
        if getattr(entry, "unit", entry).unit_id == _PAPER_UNIT
    ]


def _paper_choices(preview: Any) -> list[Any]:
    if preview.plan is None:
        return []
    return [
        choice for choice in preview.plan.choices.values() if choice.unit.unit_id == _PAPER_UNIT
    ]


@pytest.mark.parametrize("operation", ["pull", "move_base"])
def test_a_paper_an_install_registers_lands_at_tier_1(tmp_path: Path, operation: str) -> None:
    """Theirs holds the paper at tier 2; ours, which holds no such paper, takes
    it by a Pull or a Move Base at tier 1, and the checkpoint's database holds
    the column's default."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    paper(theirs, _PAPER, note="a read")
    assert _tier(theirs) == 2
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")

    getattr(share, operation)(ours, checkpoint)

    assert _tier(ours) == 1
    assert checkpoint_lab.rows(share.origin, checkpoint, "SELECT tier FROM papers") == [(1,)]


_SOURCE = "\\begin{document}\\end{document}"


def _source(store: OpenPhysicsStore) -> Path:
    """The paper's fetched source file in ``store``'s workspace."""
    folder = store.find_paper(_PAPER)["folder"]
    return store.paths.root / "literature" / folder / "source" / "main.tex"


def _ours_fetched_theirs_annotated(tmp_path: Path) -> tuple[Share, OpenPhysicsStore, str]:
    """Ours holds the paper at tier 2 with its source; theirs holds it at tier 1
    with another relevance, published."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    paper(theirs, _PAPER, tier=1, relevance="theirs says")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    held = paper(ours, _PAPER, relevance="ours says")
    write(ours, f"literature/{held['folder']}/source/main.tex", _SOURCE)
    return share, ours, checkpoint


def test_a_pull_keeps_the_tier_of_a_paper_this_workspace_holds(tmp_path: Path) -> None:
    """The Diff names `relevance` and not `tier`, the paper's choice does not
    name `tier`, and the Pull, answered with the incoming side, writes the
    relevance and keeps tier 2 and the source on disk."""
    share, ours, checkpoint = _ours_fetched_theirs_annotated(tmp_path)

    (changed,) = _paper_entries(ours, share, checkpoint)
    assert "relevance" in changed.fields and "tier" not in changed.fields
    preview = share.preview_pull(ours, checkpoint)
    (choice,) = _paper_choices(preview)
    assert "tier" not in choice.fields
    assert operations.apply_preview(ours, ours.paths, preview, _incoming_answers(preview)) is None

    held = ours.find_paper(_PAPER)
    assert (held["tier"], held["relevance"]) == (2, "theirs says")
    assert _source(ours).read_text(encoding="utf-8") == _SOURCE


def test_a_move_base_keeps_the_tier_of_a_paper_this_workspace_holds(tmp_path: Path) -> None:
    share, ours, checkpoint = _ours_fetched_theirs_annotated(tmp_path)

    preview = share.preview_move_base(ours, checkpoint)
    assert operations.apply_preview(ours, ours.paths, preview, _incoming_answers(preview)) is None

    held = ours.find_paper(_PAPER)
    assert (held["tier"], held["relevance"]) == (2, "theirs says")
    assert _source(ours).read_text(encoding="utf-8") == _SOURCE


def test_two_workspaces_that_differ_in_a_papers_tier_alone_do_not_differ(
    tmp_path: Path,
) -> None:
    """Once a Pull has given both the paper, the sender's tier moves (by SQL: the
    store's own writer moves `updated_at` too) and it pushes again: the Diff
    names nothing of the paper and the Pull offers no choice for it.

    The checkpoint's database holds the column's default whatever the sender's
    tier, so the case fails only where the family and the install's helper
    both carry the tier; the families' tests hold the serializer."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    paper(theirs, _PAPER, tier=1)
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    with theirs._write_transaction() as conn:
        conn.execute("UPDATE papers SET tier = 2")
    assert _tier(theirs) == 2
    second = share.push(theirs)

    assert _paper_entries(ours, share, second) == []
    assert _paper_choices(share.preview_pull(ours, second)) == []
    assert _tier(ours) == 1


def test_a_senders_fetch_reaches_a_workspace_as_an_update_of_updated_at_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once a Pull has given both the paper, the sender fetches it: the store's
    writer sets tier 2 and moves `updated_at`, and the sender pushes again. The
    Diff names `updated_at` and no `tier`, and the Pull offers the paper as one
    `update`."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    paper(theirs, _PAPER, tier=1)
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    before = theirs.find_paper(_PAPER)["updated_at"]
    with monkeypatch.context() as clock:
        # The fetch a minute on, so `updated_at` moves whatever second it is.
        clock.setattr(papers_module, "utc_now", lambda: utc_seconds_ago(-60))
        theirs.update_paper(
            _PAPER, set_tier=2, main_tex="main.tex", eq_index_status="ready", actor="human"
        )
    assert _tier(theirs) == 2 and theirs.find_paper(_PAPER)["updated_at"] != before
    second = share.push(theirs)

    (changed,) = _paper_entries(ours, share, second)
    assert changed.fields == ("updated_at",)
    (choice,) = _paper_choices(share.preview_pull(ours, second))
    assert choice.kind == "update"


# --- serialization with Push -----------------------------------------------


def test_an_install_refuses_while_a_push_is_in_flight(tmp_path: Path) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "A", "a", g)
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, checkpoint)
    attempt = ours.create_sharing_publish_attempt(
        share.origin_id, checkpoint_id="0" * 64, manifest_json="{}"
    )
    ours.set_sharing_publish_attempt_state(attempt["attempt_id"], "prepared")

    with pytest.raises(PublicationInProgressError):
        operations.apply_preview(ours, ours.paths, preview)

    assert ours.get_sharing_install_state() is None
    assert node_rows(ours) == {}


def test_a_push_confirmation_during_an_install_meets_the_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_internal, "_INSTALL_WAIT_SECONDS", 0.5)
    share, ours, plan = _pull_plan(tmp_path)
    node(ours, "MINE", "mine", goal(ours, "Local"))
    attempt = prepare_push(ours, ours.paths, share.origin, collaborator_name="Bo", scope=())
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    outcome: dict[str, BaseException] = {}

    def confirm() -> None:
        try:
            publish_attempt(ours, ours.paths, share.origin, attempt.attempt_id)
        except BaseException as exc:  # noqa: BLE001 - the thread reports what it met
            outcome["error"] = exc

    thread = threading.Thread(target=confirm)
    thread.start()
    thread.join()
    finish_install(ours, ours.paths, install_id)

    assert isinstance(outcome.get("error"), InstallInProgressError)


def test_an_incoming_directory_named_as_a_local_open_round_is_renamed(tmp_path: Path) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    reference = record_directory(theirs, "calc.1_R1", {"run.py": "print('theirs')"})
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    write(ours, f"{reference}/run.py", "print('ours, still running')")

    share.pull(ours, checkpoint)

    assert (ours.paths.root / reference / "run.py").read_text() == "print('ours, still running')"
    renamed = f"{reference}_{checkpoint[:8]}"
    assert (ours.paths.root / renamed / "run.py").read_text() == "print('theirs')"
    events = [
        event
        for row in share.draft(ours).pending_sources
        for unit in row.units
        for event in unit.events
    ]
    assert any(
        event.kind == "substitution" and event.source_ref == reference and event.local_ref == renamed
        for event in events
    )


def test_an_install_that_has_not_committed_can_be_discarded(tmp_path: Path) -> None:
    share, ours, plan = _pull_plan(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)

    install_module.discard_install(ours, ours.paths, install_id)

    _untouched(share, ours)


def test_a_committed_install_is_finished_rather_than_discarded(tmp_path: Path) -> None:
    share, ours, plan = _pull_plan(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)

    with pytest.raises(ConflictError):
        install_module.discard_install(ours, ours.paths, install_id)
    finish_install(ours, ours.paths, install_id)
    assert set(node_rows(ours)) == {"A"}


def test_a_push_confirmed_after_staging_meets_the_fence_at_the_commit(tmp_path: Path) -> None:
    """The draft writers inside the commit refuse as a backstop, and the install is
    discarded as a refusal before the durable decision."""
    share, ours, plan = _pull_plan(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    attempt = ours.create_sharing_publish_attempt(
        share.origin_id, checkpoint_id="0" * 64, manifest_json="{}"
    )
    ours.set_sharing_publish_attempt_state(attempt["attempt_id"], "prepared")

    with pytest.raises(PublicationInProgressError):
        commit_install(ours, ours.paths, install_id)

    ours.set_sharing_publish_attempt_state(attempt["attempt_id"], "abandoned")
    _untouched(share, ours)


def test_an_unrepresentable_path_is_projected_and_recorded(tmp_path: Path) -> None:
    """sharing.md §"Destination filesystem constraints": the Windows rules, and the
    kept-both form for a name that folds onto a present one."""
    assert install_module._projected_path("notes/con.txt", "0123abcd", windows=True) == (
        "notes/con_0123abcd.txt"
    )
    assert install_module._projected_path('a:b"c.md', "0123abcd", windows=True) == "a_b_c.md"
    assert install_module._projected_path("draft.", "0123abcd", windows=True) == "draft_0123abcd"
    assert install_module._projected_path("a:b.md", "0123abcd", windows=False) == "a:b.md"


def test_a_name_folding_onto_a_present_file_takes_the_kept_both_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install_module, "_case_insensitive", lambda staging: True)
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/intro.tex", "theirs")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    write(ours, "write-up/Intro.tex", "ours")

    share.pull(ours, checkpoint)

    assert (ours.paths.root / "write-up/Intro.tex").read_text() == "ours"
    assert (ours.paths.root / f"write-up/intro_{checkpoint[:8]}.tex").read_text() == "theirs"
    events = [
        event for row in share.draft(ours).pending_sources for unit in row.units for event in unit.events
    ]
    assert [(event.kind, event.local_ref.endswith(f'intro_{checkpoint[:8]}.tex"]')) for event in events] == [
        ("substitution", True)
    ]


# --- review round 1 -----------------------------------------------------------


def _node_pull(tmp_path: Path) -> tuple[Share, OpenPhysicsStore, str]:
    """A Pull revising node N, which the receiver already holds."""
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "N", "n", g)
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    node(theirs, "N", "n from theirs", g, update=True)
    return share, ours, share.push(theirs)


def _during_staging(monkeypatch: pytest.MonkeyPatch, edit: Any) -> None:
    """Run ``edit`` once while the install stages, before its journal is written."""
    real = install_module._write_journal
    done: list[bool] = []

    def journal_after_the_edit(path: Path, steps: Any) -> None:
        if not done:
            done.append(True)
            edit()
        real(path, steps)

    monkeypatch.setattr(install_module, "_write_journal", journal_after_the_edit)


def test_an_edit_made_while_the_install_stages_refreshes_instead_of_being_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commit's own reading of the signature finds the edit, and the old
    preview never overwrites it."""
    share, ours, checkpoint = _node_pull(tmp_path)
    g = ours.list_targets()[0]["id"]
    preview = share.preview_pull(ours, checkpoint)
    _during_staging(
        monkeypatch, lambda: node(ours, "N", "n edited here while staging", g, update=True)
    )

    refreshed = operations.apply_preview(ours, ours.paths, preview)

    assert refreshed is not None and refreshed.notice
    assert node_rows(ours)["N"]["content"] == "n edited here while staging"
    assert ours.get_sharing_install_state() is None
    assert len(share.draft(ours).pending_sources) == 1


def test_a_draft_change_made_while_the_install_stages_refreshes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scope selection on the same origin while the install stages moves the
    draft the commit reads again, whatever the signature says."""
    share, ours, checkpoint = _node_pull(tmp_path)
    preview = share.preview_pull(ours, checkpoint)
    _during_staging(
        monkeypatch,
        lambda: bookkeeping.select_scope(ours, share.origin_id, ("presentation",)),
    )

    refreshed = operations.apply_preview(ours, ours.paths, preview)

    assert refreshed is not None and "draft" in refreshed.notice
    assert node_rows(ours)["N"]["content"] == "n"
    assert ours.get_sharing_install_state() is None


def test_a_local_path_blocking_a_placement_refuses_before_the_commit(tmp_path: Path) -> None:
    """A local file where an incoming file needs a directory, and a local directory
    where an incoming file lands: the paths differ, so Diff calls neither a
    conflict, and staging refuses before the durable decision."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/figures/plot.tex", "a plot")
    write(theirs, "write-up/data", "a data file")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    write(ours, "write-up/figures", "a local file named like the folder")
    write(ours, "write-up/data/local.csv", "1,2")
    preview = share.preview_pull(ours, checkpoint)

    refreshed = operations.apply_preview(ours, ours.paths, preview)

    assert refreshed is not None
    assert "write-up/figures/plot.tex" in refreshed.notice
    assert "write-up/data" in refreshed.notice
    assert (ours.paths.root / "write-up/figures").read_text() == "a local file named like the folder"
    assert (ours.paths.root / "write-up/data/local.csv").read_text() == "1,2"
    assert ours.get_sharing_install_state() is None
    assert share.draft(ours).pending_sources == ()


def test_a_placement_blocked_after_the_commit_is_a_named_refusal_that_clears(
    tmp_path: Path,
) -> None:
    """Recovery never retries a structural placement failure for good: the step is
    marked refused, the marker clears, and the refusal names the path once."""
    share, ours, plan = _pull_plan(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    (ours.paths.root / "write-up").mkdir()
    (ours.paths.root / "write-up" / "two.tex").mkdir()

    with pytest.raises(InstallIncompleteError, match="write-up/two.tex"):
        recover_install(ours, ours.paths)

    assert ours.get_sharing_install_state() is None
    assert not staging_directory(ours.paths, install_id).exists()
    assert (ours.paths.root / "write-up/one.tex").read_text() == "one"
    assert (ours.paths.root / "write-up/three.tex").read_text() == "three"
    recover_install(ours, ours.paths)
    ours.target_create(label="H", deliverables=["x"], actor="human")


def test_a_roster_the_workspace_refuses_refuses_the_install_with_a_refresh(
    tmp_path: Path,
) -> None:
    """The roster's validation runs before the commit; a refused roster installs
    nothing — no preference leaf is dropped in silence — and the refreshed
    preview says why."""
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs")
    theirs.patch_config("workflow.auto_guidance", True)
    theirs.update_staff_setting([{"role_set": "calculator", "slot": "main"}])
    checkpoint = share.push(theirs, ("preferences",))
    ours = share.workspace("ours")
    bookkeeping.select_scope(ours, share.origin_id, ("preferences",))
    before = ours.load_config()
    preview = share.preview_pull(ours, checkpoint)

    def refuse(staff: Any) -> None:
        raise ValidationError("no Orchestrator is staffed on a main slot")

    refreshed = operations.apply_preview(
        ours, ours.paths, preview, _incoming_answers(preview),
        set_roster=_roster(ours), validate_roster=refuse,
    )

    assert refreshed is not None and "no Orchestrator" in refreshed.notice
    assert ours.load_config().get("workflow") == before.get("workflow")
    assert ours.get_sharing_install_state() is None
    assert share.draft(ours).pending_sources == ()
    with pytest.raises(ValidationError, match="both are needed"):
        operations.apply_preview(
            ours, ours.paths, refreshed, _incoming_answers(refreshed), set_roster=_roster(ours)
        )


def _locked_removal(tmp_path: Path) -> tuple[Share, OpenPhysicsStore, Any, str]:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "L", "l", g)
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    verify(ours, "L")
    ours.lock_node(label="L", actor="human")
    theirs.delete_node(label="L", actor="human")
    preview = share.preview_pull(ours, share.push(theirs))
    return share, ours, preview, f"removal:node:{uid(ours, 'L')}"


def test_a_removal_of_a_locked_node_defaults_to_kept_flagged_and_names_the_lock(
    tmp_path: Path,
) -> None:
    """Ruling R29."""
    share, ours, preview, choice_id = _locked_removal(tmp_path)
    choice = preview.plan.choices[choice_id]
    assert choice.selected == "kept_flagged" and "locked" in choice.fields
    assert preview.plan.unresolved == ()

    assert operations.apply_preview(ours, ours.paths, preview) is None

    row = node_rows(ours)["L"]
    assert row["status"] == "locked" and row["flagged"] == 1


def test_an_explicit_deletion_of_a_locked_node_is_honoured(tmp_path: Path) -> None:
    """Ruling R29: the preview is the human's confirmation."""
    share, ours, preview, choice_id = _locked_removal(tmp_path)

    assert operations.apply_preview(ours, ours.paths, preview, {choice_id: "deleted"}) is None

    assert "L" not in node_rows(ours)


def test_a_goal_deleted_with_its_node_goes_after_the_node(tmp_path: Path) -> None:
    """The deletions run in the reverse of `APPLY_ORDER`: a node before its Goal."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    keep, gone = goal(theirs, "Kept"), goal(theirs, "Gone")
    node(theirs, "A", "a", keep)
    node(theirs, "B", "b", gone)
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    theirs.delete_node(label="B", actor="human")
    theirs.target_delete(gone, actor="human")
    preview = share.preview_pull(ours, share.push(theirs))

    assert operations.apply_preview(
        ours, ours.paths, preview, {choice: "deleted" for choice in preview.plan.unresolved}
    ) is None

    assert set(node_rows(ours)) == {"A"}
    assert [target["id"] for target in ours.list_targets()] == [keep]


# --- review round 2 -----------------------------------------------------------


def _projection_pull(tmp_path: Path) -> tuple[Share, OpenPhysicsStore, Any, str, str]:
    """A Pull whose paper gains a higher-priority identifier, so its folder is renamed.

    Returns the share, the receiver, the preview, the local folder, and the folder
    the new identifier names.
    """
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    paper(theirs, {"arxiv_id": "2501.00001", "inspire_texkey": "Doe:2025abc"}, note="a read")
    checkpoint = share.push(theirs)
    probe = share.workspace("probe")
    share.pull(probe, checkpoint)
    renamed = probe.find_paper({"arxiv_id": "2501.00001"})["folder"]
    ours = share.workspace("ours")
    local = paper(ours, {"arxiv_id": "2501.00001"})
    (ours.paths.literature_dir / local["folder"]).mkdir(parents=True, exist_ok=True)
    return share, ours, share.preview_pull(ours, checkpoint), local["folder"], renamed


def test_a_projection_rename_onto_an_occupied_folder_refuses_before_the_commit(
    tmp_path: Path,
) -> None:
    share, ours, preview, local, renamed = _projection_pull(tmp_path)
    (ours.paths.literature_dir / renamed).mkdir()
    (ours.paths.literature_dir / renamed / "stray.txt").write_text("left here")

    refreshed = operations.apply_preview(ours, ours.paths, preview, _incoming_answers(preview))

    assert refreshed is not None and f"literature/{renamed}" in refreshed.notice
    assert ours.find_paper({"arxiv_id": "2501.00001"})["folder"] == local
    assert (ours.paths.literature_dir / renamed / "stray.txt").read_text() == "left here"
    assert ours.get_sharing_install_state() is None
    assert share.draft(ours).pending_sources == ()


def test_a_projection_collision_after_the_commit_is_a_named_refusal_that_clears(
    tmp_path: Path,
) -> None:
    """A folder planted between the commit and the replay: recovery marks the move
    refused, clears the marker, names the folder once, and still sweeps."""
    share, ours, preview, local, renamed = _projection_pull(tmp_path)
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        apply_choices(preview.plan, _incoming_answers(preview)), scope=preview.scope,
    )
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    (ours.paths.literature_dir / renamed).mkdir()
    orphan = staging_root(ours.paths) / "install-0123456789abcdef"
    orphan.mkdir()

    with pytest.raises(ConflictError, match=f"literature/{renamed}"):
        recover_install(ours, ours.paths)

    assert ours.get_sharing_install_state() is None
    assert not staging_directory(ours.paths, install_id).exists()
    assert not orphan.exists()
    assert ours.find_paper({"arxiv_id": "2501.00001"})["folder"] == renamed
    recover_install(ours, ours.paths)
    ours.target_create(label="H", deliverables=["x"], actor="human")


def test_the_roster_notice_reads_as_two_sentences(tmp_path: Path) -> None:
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs")
    theirs.update_staff_setting([{"role_set": "calculator", "slot": "main"}])
    checkpoint = share.push(theirs, ("preferences",))
    ours = share.workspace("ours")
    bookkeeping.select_scope(ours, share.origin_id, ("preferences",))
    preview = share.preview_pull(ours, checkpoint)

    def refuse(staff: Any) -> None:
        raise ValidationError("no Orchestrator is staffed on a main slot")

    refreshed = operations.apply_preview(
        ours, ours.paths, preview, _incoming_answers(preview),
        set_roster=_roster(ours), validate_roster=refuse,
    )

    assert "on a main slot. Decline" in refreshed.notice


def test_a_dropped_change_event_keeps_its_row(tmp_path: Path) -> None:
    """The change log is append-only: the install runs no deletion for it, so a
    deleted node's history stays and only the delete row is added."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    node(theirs, "B", "b", goal(theirs, "G"))
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    with ours.read_transaction() as conn:
        before = {row[0] for row in conn.execute("SELECT uid FROM change_log")}
    theirs.delete_node(label="B", actor="human")
    preview = share.preview_pull(ours, share.push(theirs))

    assert operations.apply_preview(
        ours, ours.paths, preview, {choice: "deleted" for choice in preview.plan.unresolved}
    ) is None

    assert "B" not in node_rows(ours)
    with ours.read_transaction() as conn:
        after = {row[0] for row in conn.execute("SELECT uid FROM change_log")}
    assert before <= after


# --- an import root that is one file -------------------------------------------

_HANDOUT = "openphysics-imports/handout.pdf"
_HANDOUT_BYTES = b"%PDF-1.4\n\x00\xff\xfe\x80 a binary body\r\n"
_IMPORT = "imp-1111111111111111"


def test_a_single_file_import_root_pulls_into_another_workspace_as_that_one_file(
    tmp_path: Path,
) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    file_import(theirs, _IMPORT, _HANDOUT, _HANDOUT_BYTES)
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")

    preview = share.pull(ours, checkpoint)

    handout = ours.paths.root / _HANDOUT
    assert handout.is_file()
    assert handout.read_bytes() == _HANDOUT_BYTES
    assert import_rows(ours) == {"imp-1111111111111111": _HANDOUT}
    result = diff_states(
        comparable_workspace(ours, ours.paths, ()),
        comparable_checkpoint(preview.materializations[checkpoint], ()),
    )
    imports = result.families["imported_material"]
    assert (imports.added, imports.removed, imports.changed) == ((), (), ())


def test_a_file_root_is_staged_and_journalled_at_its_own_path(tmp_path: Path) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    file_import(theirs, _IMPORT, _HANDOUT, _HANDOUT_BYTES)
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, checkpoint)
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[checkpoint], preview.plan,
        scope=preview.scope,
    )

    install_id = stage_install(ours, ours.paths, share.origin, plan)

    staging = staging_directory(ours.paths, install_id)
    steps, _ = install_module._read_journal(staging / install_module.JOURNAL_NAME)
    moves = [step for step in steps if step["op"] == "move"]
    assert [(step["anchor"], step["path"]) for step in moves] == [({"kind": "project"}, _HANDOUT)]
    assert (staging / moves[0]["from"]).read_bytes() == _HANDOUT_BYTES
    commit_install(ours, ours.paths, install_id)
    finish_install(ours, ours.paths, install_id)
    assert (ours.paths.root / _HANDOUT).read_bytes() == _HANDOUT_BYTES


def test_a_kept_both_file_root_installs_under_the_file_rename(tmp_path: Path) -> None:
    """Ruling R22: `<stem>_<c8><suffix>`, the local file keeping its path."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    file_import(theirs, _IMPORT, _HANDOUT, _HANDOUT_BYTES)
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    file_import(ours, _IMPORT, _HANDOUT, b"our own handout")
    preview = share.preview_pull(ours, checkpoint)
    choice = "unit:imported_material:imp-1111111111111111"
    assert preview.plan.unresolved == (choice,)

    assert operations.apply_preview(ours, ours.paths, preview, {choice: "keep_both"}) is None

    renamed = f"openphysics-imports/handout_{checkpoint[:8]}.pdf"
    assert (ours.paths.root / _HANDOUT).read_bytes() == b"our own handout"
    assert (ours.paths.root / renamed).read_bytes() == _HANDOUT_BYTES
    rows = import_rows(ours)
    assert rows.pop("imp-1111111111111111") == _HANDOUT
    assert list(rows.values()) == [renamed]
    events = [
        event
        for row in share.draft(ours).pending_sources
        for unit in row.units
        for event in unit.events
    ]
    assert ("imported_material", _HANDOUT, renamed) in {
        (event.member_family, event.source_ref, event.local_ref) for event in events
    }


def test_removing_a_file_root_removes_the_file(tmp_path: Path) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    file_import(theirs, _IMPORT, _HANDOUT, _HANDOUT_BYTES)
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    assert (ours.paths.root / _HANDOUT).is_file()
    theirs.set_onboarded_files([])
    (theirs.paths.root / _HANDOUT).unlink()
    preview = share.preview_pull(ours, share.push(theirs))
    choice = "removal:imported_material:imp-1111111111111111"
    assert preview.plan.unresolved == (choice,)

    assert operations.apply_preview(ours, ours.paths, preview, {choice: "deleted"}) is None

    assert not (ours.paths.root / _HANDOUT).exists()
    assert (ours.paths.root / "openphysics-imports").is_dir()
    assert import_rows(ours) == {}


def test_a_file_root_is_no_directory_the_install_clears(tmp_path: Path) -> None:
    """A local directory standing at a file root's path is no unit's, so it is
    never cleared: the file root takes the kept-both rename form beside it, and
    the directory stays as it is (review round 3, R3-S3)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    file_import(theirs, _IMPORT, _HANDOUT, _HANDOUT_BYTES)
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    write(ours, f"{_HANDOUT}/keep.txt", "local work")
    preview = share.preview_pull(ours, checkpoint)
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[checkpoint], preview.plan,
        scope=preview.scope,
    )
    assert plan.directories == ()
    assert [(entry.family, entry.path) for entry in plan.files] == [("imported_material", _HANDOUT)]

    assert operations.apply_preview(ours, ours.paths, preview) is None

    renamed = f"openphysics-imports/handout_{checkpoint[:8]}.pdf"
    assert (ours.paths.root / _HANDOUT / "keep.txt").read_text() == "local work"
    assert (ours.paths.root / renamed).read_bytes() == _HANDOUT_BYTES
    assert import_rows(ours) == {_IMPORT: renamed}
    assert ours.get_sharing_install_state() is None


# --- an import root the destination folds (ruling R31) -------------------------


def _folding_destination(monkeypatch: pytest.MonkeyPatch) -> None:
    destination(monkeypatch, windows=False, folding=True)


def _root_renames(share: Share, store: OpenPhysicsStore) -> list[tuple[str, str, str]]:
    return [
        (event.member_family, event.source_ref, event.local_ref)
        for row in share.draft(store).pending_sources
        for unit in row.units
        for event in unit.events
    ]


def test_a_file_root_folding_onto_another_imports_root_renames_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    file_import(theirs, "imp-bbbbbbbbbbbbbbbb", _HANDOUT, _HANDOUT_BYTES)
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    local = "openphysics-imports/Handout.pdf"
    file_import(ours, "imp-aaaaaaaaaaaaaaaa", local, b"our own handout")
    _folding_destination(monkeypatch)

    share.pull(ours, checkpoint)

    renamed = f"openphysics-imports/handout_{checkpoint[:8]}.pdf"
    assert import_rows(ours) == {"imp-aaaaaaaaaaaaaaaa": local, "imp-bbbbbbbbbbbbbbbb": renamed}
    assert (ours.paths.root / local).read_bytes() == b"our own handout"
    assert (ours.paths.root / renamed).read_bytes() == _HANDOUT_BYTES
    assert _root_renames(share, ours) == [("imported_material", _HANDOUT, renamed)]

    # The recorded root rename aligns their next checkpoint: a revision of the
    # file is an update at the renamed root.
    (theirs.paths.root / _HANDOUT).write_bytes(_HANDOUT_BYTES + b" revised")
    later = share.preview_pull(ours, share.push(theirs))
    choice = later.plan.choices["unit:imported_material:imp-bbbbbbbbbbbbbbbb"]
    assert (choice.kind, later.plan.unresolved) == ("update", ())
    assert operations.apply_preview(ours, ours.paths, later) is None
    assert (ours.paths.root / renamed).read_bytes() == _HANDOUT_BYTES + b" revised"
    assert import_rows(ours)["imp-bbbbbbbbbbbbbbbb"] == renamed


def test_a_directory_root_folding_onto_another_imports_root_renames_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folded root is neither cleared nor written into: the other import's
    directory is untouched, and the incoming members land under the rename."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    imported(theirs, "imp-bbbbbbbbbbbbbbbb", "openphysics-imports/bundle", {"a.md": "theirs", "sub/b.md": "b"})
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    imported(ours, "imp-aaaaaaaaaaaaaaaa", "openphysics-imports/Bundle", {"a.md": "ours"})
    _folding_destination(monkeypatch)
    preview = share.preview_pull(ours, checkpoint)
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[checkpoint], preview.plan,
        scope=preview.scope,
    )
    renamed = f"openphysics-imports/bundle_{checkpoint[:8]}"
    # The root staging clears before members land is the renamed one: on a
    # folding disk the incoming spelling is the other import's directory.
    constrained = install_module._destination_constraints(ours, ours.paths, plan, insensitive=True)
    assert plan.directories == ("openphysics-imports/bundle",)
    assert constrained.directories == (renamed,)

    install_id = stage_install(ours, ours.paths, share.origin, plan)

    steps, _ = install_module._read_journal(
        staging_directory(ours.paths, install_id) / install_module.JOURNAL_NAME
    )
    assert [step for step in steps if step["op"] == "delete"] == []
    assert sorted(step["path"] for step in steps if step["op"] == "move") == [
        f"{renamed}/a.md", f"{renamed}/sub/b.md"
    ]
    commit_install(ours, ours.paths, install_id)
    finish_install(ours, ours.paths, install_id)
    assert sorted(
        path.relative_to(ours.paths.root / "openphysics-imports/Bundle").as_posix()
        for path in (ours.paths.root / "openphysics-imports/Bundle").rglob("*")
    ) == ["a.md"]
    assert (ours.paths.root / "openphysics-imports/Bundle/a.md").read_text() == "ours"
    assert (ours.paths.root / renamed / "a.md").read_text() == "theirs"
    assert import_rows(ours) == {
        "imp-aaaaaaaaaaaaaaaa": "openphysics-imports/Bundle",
        "imp-bbbbbbbbbbbbbbbb": renamed,
    }
    assert _root_renames(share, ours) == [
        ("imported_material", "openphysics-imports/bundle", renamed)
    ]


def test_a_root_rewritten_in_place_keeps_its_name_beside_a_new_root_that_folds_onto_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of two incoming roots that are the same name, the one present there as it
    is spelled keeps it, though the other comes first in path order: the root the
    install clears and writes again stays where it is, and the new root is
    renamed."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    imported(theirs, "imp-1111111111111111", "openphysics-imports/r", {"m.md": "one"})
    ours = share.workspace("ours")
    _folding_destination(monkeypatch)
    share.pull(ours, share.push(theirs))
    write(theirs, "openphysics-imports/r/m.md", "two")
    imported(theirs, "imp-2222222222222222", "openphysics-imports/R", {"n.md": "new"})
    checkpoint = share.push(theirs)

    share.pull(ours, checkpoint)

    renamed = f"openphysics-imports/R_{checkpoint[:8]}"
    assert import_rows(ours) == {
        "imp-1111111111111111": "openphysics-imports/r",
        "imp-2222222222222222": renamed,
    }
    root = ours.paths.root
    assert sorted(
        path.relative_to(root).as_posix()
        for path in (root / "openphysics-imports").rglob("*")
        if path.is_file()
    ) == [f"{renamed}/n.md", "openphysics-imports/r/m.md"]
    assert (root / "openphysics-imports/r/m.md").read_text() == "two"
    assert ("imported_material", "openphysics-imports/R", renamed) in _root_renames(share, ours)
    assert not [
        event for event in _root_renames(share, ours) if event[1] == "openphysics-imports/r"
    ]


def test_a_kept_both_copys_root_folding_at_the_install_records_one_root_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy's rename and the destination's projection of it are one root
    substitution, from the root the source named to the root installed, so their
    next checkpoint aligns to an update."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    file_import(theirs, _IMPORT, _HANDOUT, _HANDOUT_BYTES)
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    file_import(ours, _IMPORT, _HANDOUT, b"our own handout")
    write(ours, f"openphysics-imports/Handout_{checkpoint[:8]}.pdf", "a local file")
    _folding_destination(monkeypatch)
    preview = share.preview_pull(ours, checkpoint)

    assert operations.apply_preview(
        ours, ours.paths, preview, {f"unit:imported_material:{_IMPORT}": "keep_both"}
    ) is None

    installed = f"openphysics-imports/handout_{checkpoint[:8]}_{checkpoint[:8]}.pdf"
    (copy,) = set(import_rows(ours)) - {_IMPORT}
    assert import_rows(ours)[copy] == installed
    assert (ours.paths.root / installed).read_bytes() == _HANDOUT_BYTES
    assert [
        (source, local) for _, source, local in _root_renames(share, ours)
        if source.startswith("openphysics-imports/")
    ] == [(_HANDOUT, installed)]

    (theirs.paths.root / _HANDOUT).write_bytes(_HANDOUT_BYTES + b" revised")
    later = share.preview_pull(ours, share.push(theirs)).plan
    assert later.unresolved == ()
    assert later.choices[f"unit:imported_material:{copy}"].kind == "update"
    assert later.writes[f"imported_material:{copy}"]["root"] == installed


# --- an import is one row and one root (ruling R32) ----------------------------


def test_a_kept_both_import_whose_derived_root_is_an_imports_comes_back_as_an_update(
    tmp_path: Path,
) -> None:
    """The copy's root is decided once, past the root a third import holds with the
    same bytes, so the recorded rename aligns their next checkpoint."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    file_import(theirs, _IMPORT, _HANDOUT, _HANDOUT_BYTES)
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    file_import(ours, _IMPORT, _HANDOUT, b"our own handout")
    derived = f"openphysics-imports/handout_{checkpoint[:8]}.pdf"
    file_import(ours, "imp-3333333333333333", derived, _HANDOUT_BYTES)
    preview = share.preview_pull(ours, checkpoint)
    choice = f"unit:imported_material:{_IMPORT}"

    assert operations.apply_preview(ours, ours.paths, preview, {choice: "keep_both"}) is None

    rows = import_rows(ours)
    (copy,) = set(rows) - {_IMPORT, "imp-3333333333333333"}
    counted = f"openphysics-imports/handout_{checkpoint[:8]}_2.pdf"
    assert rows[copy] == counted and rows["imp-3333333333333333"] == derived
    assert (ours.paths.root / counted).read_bytes() == _HANDOUT_BYTES
    assert [
        (source, local) for _, source, local in _root_renames(share, ours)
        if source.startswith("openphysics-imports/")
    ] == [(_HANDOUT, counted)]

    (theirs.paths.root / _HANDOUT).write_bytes(_HANDOUT_BYTES + b" revised")
    later = share.preview_pull(ours, share.push(theirs)).plan
    assert later.unresolved == ()
    assert later.choices[f"unit:imported_material:{copy}"].kind == "update"
    assert later.writes[f"imported_material:{copy}"]["root"] == counted


# --- a report's record-directory citation is live (ruling R26) -----------------


def test_an_incoming_report_never_closes_a_local_open_round_of_its_directorys_name(
    tmp_path: Path,
) -> None:
    """The U9 reviewer's open-round scenario: the incoming directory is renamed and
    its report cites the rename, so the local round stays open and stays itself,
    and a later Push captures the renamed directory under the name cited."""
    from openphysics.sharing.families import record_directory as record_directories
    from openphysics.sharing.types import CaptureContext

    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    reference = record_directory(theirs, "abcdef0123456789.0_R1", {"result.md": "# theirs\n"})
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    write(ours, f"{reference}/work-in-progress.py", "x = 1\n")
    context = CaptureContext(store=ours, paths=ours.paths, scope=())

    def planned() -> list[str]:
        return [plan.unit_id for plan in record_directories.FAMILY.plans(context)]

    assert planned() == []

    share.pull(ours, checkpoint)

    renamed = f"{reference}_{checkpoint[:8]}"
    assert planned() == [renamed]
    assert sorted(path.name for path in (ours.paths.root / reference).iterdir()) == [
        "work-in-progress.py"
    ]
    (report,) = ours.list_communications(kind="report")
    assert [artifact["ref"] for artifact in report["payload"]["artifacts"]] == [renamed]

    # Their next checkpoint still cites the original name; the recorded rename
    # aligns it, so a Move Base onto it offers nothing about the round.
    node(theirs, "N", "n", goal(theirs, "Later"))
    moved = share.preview_move_base(ours, share.push(theirs)).plan
    about_the_round = ("communication", "record_directory")
    assert [key for key in moved.choices if key.split(":")[1] in about_the_round] == []
    assert [key for key in moved.writes if key.split(":")[0] in about_the_round] == []

    pushed = state_payloads(
        comparable_checkpoint(materialize(share.origin, share.push(ours), ours.paths), ())
    )
    assert list(pushed["record_directory"]) == [renamed]
    (published,) = pushed["communication"].values()
    assert [artifact["ref"] for artifact in published["payload"]["artifacts"]] == [renamed]

    ours.upsert_communication(
        kind="report", role_set="calculator",
        payload={"summary": "ours", "artifacts": [{"kind": "record_dir", "ref": reference}]},
    )
    assert planned() == [reference, renamed]


# --- durability, made in batches (§ Installing Pull and Move Base) ------------


def _files_plan(tmp_path: Path, count: int, directories: int) -> tuple[Share, OpenPhysicsStore, Any]:
    """A receiver and the install plan of a Pull bringing ``count`` files."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "A", "a", g)
    for index in range(count):
        write(theirs, f"write-up/part{index % directories}/f{index}.tex", f"file {index}")
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, share.push(theirs))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        preview.plan, scope=preview.scope,
    )
    return share, ours, plan


def test_staging_makes_the_staged_files_durable_together_and_files_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each file is staged under its number among the plan's files, so `files/`
    holds the numbered files and no directory, and is fsynced once."""
    share, ours, plan = _files_plan(tmp_path, 90, 3)
    synced: list[int] = []
    directories: list[Path] = []
    real_directory = origin_module._fsync_directory
    monkeypatch.setattr(origin_module, "_syncfs", lambda: lambda fd: synced.append(fd) or 0)
    monkeypatch.setattr(origin_module, "_file_system_type", lambda directory: 0x58465342)
    monkeypatch.setattr(
        origin_module, "_fsync_file", lambda path: pytest.fail(f"fsynced {path} alone")
    )

    def fsync_directory(directory):
        directories.append(Path(directory))
        return real_directory(directory)

    monkeypatch.setattr(origin_module, "_fsync_directory", fsync_directory)

    install_id = stage_install(ours, ours.paths, share.origin, plan)

    staged = staging_directory(ours.paths, install_id) / install_module.FILES_DIRNAME
    entries = sorted(staged.iterdir(), key=lambda path: int(path.name))
    assert [path.name for path in entries] == [str(index) for index in range(len(plan.files))]
    assert len(entries) == 90 and all(path.is_file() for path in entries)
    assert len(synced) == 1
    assert directories.count(staged) == 1


def test_finishing_marks_file_moves_in_one_batch_after_their_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each destination directory is fsynced once after its moves, and the
    batch's marks are fsynced once, after those directories."""
    share, ours, plan = _files_plan(tmp_path, 12, 3)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    journal = staging_directory(ours.paths, install_id) / install_module.JOURNAL_NAME
    order: list[str] = []
    real_directory = origin_module._fsync_directory
    real_fsync = install_module.os.fsync

    def fsync_directory(directory):
        order.append(f"directory {Path(directory).relative_to(ours.paths.root).as_posix()}")
        return real_directory(directory)

    journal_inode = journal.stat().st_ino

    def fsync(descriptor):
        if install_module.os.fstat(descriptor).st_ino == journal_inode:
            order.append("journal")
        return real_fsync(descriptor)

    monkeypatch.setattr(origin_module, "_fsync_directory", fsync_directory)
    monkeypatch.setattr(install_module.os, "fsync", fsync)

    finish_install(ours, ours.paths, install_id)

    destinations = [entry for entry in order if entry.startswith("directory write-up/")]
    assert sorted(destinations) == [f"directory write-up/part{index}" for index in range(3)]
    assert order.count("journal") == 1
    assert order.index("journal") > max(order.index(entry) for entry in destinations)
    for index in range(12):
        assert (ours.paths.root / f"write-up/part{index % 3}/f{index}.tex").read_text() == f"file {index}"


# --- a replay step the destination refuses (ruling R44) -----------------------


_AS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


@pytest.mark.skipif(_AS_ROOT, reason="permission bits do not bind root")
def test_a_placement_the_destination_refuses_is_a_named_refusal_that_clears(
    tmp_path: Path,
) -> None:
    """A destination that refuses permission is a lasting reason: each step it
    refuses is marked done with the path and the destination's reason, the
    marker clears, and the install raises `InstallIncompleteError` (fleet review
    library-001)."""
    share, ours, plan = _pull_plan(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    write_up = ours.paths.root / "write-up"
    write_up.mkdir()
    write_up.chmod(0o555)
    try:
        with pytest.raises(InstallIncompleteError) as refused:
            finish_install(ours, ours.paths, install_id)
    finally:
        write_up.chmod(0o755)

    for name in ("one", "two", "three"):
        assert f"write-up/{name}.tex: Permission denied" in str(refused.value)
    assert ours.get_sharing_install_state() is None
    assert not staging_directory(ours.paths, install_id).exists()
    assert set(node_rows(ours)) == {"A"}
    ours.target_create(label="H", deliverables=["x"], actor="human")


def _raising_once(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    """The replay's first file move fails with ``code``."""
    real_replace = install_module.os.replace
    calls = {"count": 0}

    def replace_once(source: Any, destination: Any) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            raise OSError(code, os.strerror(code), str(destination))
        real_replace(source, destination)

    monkeypatch.setattr(install_module.os, "replace", replace_once)


def test_a_transient_failure_in_finishing_is_left_to_recovery_and_releases_the_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full disk is no lasting reason: the step stays unmarked, the marker
    stays `finishing`, and the thread that ran the finish no longer passes it —
    its own next store read waits like any other (ruling R44). Recovery then
    completes the install."""
    share, ours, plan = _pull_plan(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    monkeypatch.setattr(store_internal, "_INSTALL_WAIT_SECONDS", 0.3)
    _raising_once(monkeypatch, errno.ENOSPC)

    with pytest.raises(OSError) as failed:
        finish_install(ours, ours.paths, install_id)
    assert failed.value.errno == errno.ENOSPC

    with pytest.raises(InstallInProgressError):
        ours.list_sharing_origins()
    with ours._schema_bootstrap():
        assert ours.get_sharing_install_state()["phase"] == "finishing"
    journal = staging_directory(ours.paths, install_id) / install_module.JOURNAL_NAME
    assert "refused" not in journal.read_text(encoding="utf-8")
    monkeypatch.undo()

    recover_install(ours, ours.paths)
    for name in ("one", "two", "three"):
        assert (ours.paths.root / f"write-up/{name}.tex").read_text() == name
    assert ours.get_sharing_install_state() is None


def test_a_torn_journal_tail_keeps_the_refusal_marked_after_it(tmp_path: Path) -> None:
    """A crash that tore the journal's last mark leaves recovery a line of its own
    for the next mark, so a refusal the replay marks is read back and raised
    (fleet review library-023)."""
    share, ours, plan = _pull_plan(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    journal = staging_directory(ours.paths, install_id) / install_module.JOURNAL_NAME
    steps, _ = install_module._read_journal(journal)
    blocked = next(step for step in steps if step.get("path") == "write-up/one.tex")
    (ours.paths.root / "write-up" / "one.tex").mkdir(parents=True)
    torn = json.dumps(
        {"done": True, "refused": "write-up/one.tex: Is a directory", "step": blocked["step"]},
        sort_keys=True,
    )
    with journal.open("a", encoding="utf-8") as handle:
        handle.write(torn[: len(torn) // 2])

    with pytest.raises(InstallIncompleteError, match="write-up/one.tex"):
        recover_install(ours, ours.paths)
    assert ours.get_sharing_install_state() is None
    assert (ours.paths.root / "write-up/two.tex").read_text() == "two"


def _root_member_removed(tmp_path: Path) -> tuple[Share, OpenPhysicsStore, Any]:
    """The root rewrite's Pull, where theirs also drops `sub/b.md`."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    node(theirs, "A", "a", goal(theirs, "G"))
    imported(theirs, "imp-1111111111111111", "openphysics-imports/notes", {"a.md": "one", "sub/b.md": "two"})
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    write(theirs, "openphysics-imports/notes/a.md", "one, revised")
    (theirs.paths.root / "openphysics-imports/notes/sub/b.md").unlink()
    (theirs.paths.root / "openphysics-imports/notes/sub").rmdir()
    preview = share.preview_pull(ours, share.push(theirs))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        preview.plan, scope=preview.scope,
    )
    return share, ours, plan


@pytest.mark.skipif(_AS_ROOT, reason="permission bits do not bind root")
def test_a_deletion_the_destination_refuses_is_named_rather_than_passed(tmp_path: Path) -> None:
    """A root cleared only in part is no completed deletion: the step is refused
    with the path the destination refused and its reason, never marked done as
    if the tree were gone (fleet review library-024)."""
    share, ours, plan = _root_member_removed(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    sub = ours.paths.root / "openphysics-imports/notes/sub"
    sub.chmod(0o500)
    try:
        with pytest.raises(
            InstallIncompleteError, match="openphysics-imports/notes/sub: Permission denied"
        ):
            finish_install(ours, ours.paths, install_id)
    finally:
        sub.chmod(0o755)

    root = ours.paths.root / "openphysics-imports/notes"
    assert (root / "a.md").read_text() == "one, revised"
    assert ours.get_sharing_install_state() is None


def _failing_directory_fsync(monkeypatch: pytest.MonkeyPatch, fails: Any) -> None:
    """`os.fsync` of a directory ``fails`` answers true for raises EIO."""
    real_fsync = install_module.os.fsync

    def fsync(descriptor: int) -> None:
        if stat.S_ISDIR(os.fstat(descriptor).st_mode) and fails(descriptor):
            raise OSError(errno.EIO, os.strerror(errno.EIO))
        real_fsync(descriptor)

    monkeypatch.setattr(install_module.os, "fsync", fsync)


def test_a_directory_fsync_that_fails_in_finishing_leaves_the_step_to_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No mark follows a directory that was not made durable (fleet review
    library-024)."""
    share, ours, plan = _pull_plan(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    journal = staging_directory(ours.paths, install_id) / install_module.JOURNAL_NAME
    before = journal.read_text(encoding="utf-8")
    _failing_directory_fsync(monkeypatch, lambda descriptor: True)

    with pytest.raises(OSError):
        finish_install(ours, ours.paths, install_id)
    monkeypatch.undo()

    assert journal.read_text(encoding="utf-8") == before
    retried: list[Path] = []
    real_sync = install_module.fsync_directories

    def record_sync(directories):
        directories = tuple(directories)
        retried.extend(directories)
        real_sync(directories)

    monkeypatch.setattr(install_module, "fsync_directories", record_sync)
    successor = OpenPhysicsStore(ours.paths.root)
    recover_install(successor, successor.paths)
    assert ours.paths.root / "write-up" in retried
    assert ours.paths.root in retried
    assert (ours.paths.root / "write-up/one.tex").read_text() == "one"
    assert ours.get_sharing_install_state() is None


def _context_install(tmp_path: Path) -> tuple[OpenPhysicsStore, str]:
    share = Share(tmp_path)
    source = share.workspace("source")
    source.patch_config("research_question", "accepted context")
    checkpoint = share.push(source)
    receiver = share.workspace("receiver")
    preview = share.preview_pull(receiver, checkpoint)
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[checkpoint],
        apply_choices(preview.plan, _incoming_answers(preview)), scope=preview.scope,
    )
    install_id = stage_install(receiver, receiver.paths, share.origin, plan)
    commit_install(receiver, receiver.paths, install_id)
    return receiver, install_id


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="reads descriptors from /proc")
def test_config_is_durable_before_its_install_step_is_retired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    receiver, install_id = _context_install(tmp_path)
    events: list[tuple[str, Path]] = []
    real_fsync, real_replace = os.fsync, os.replace

    def sync(descriptor):
        events.append(("sync", Path(os.readlink(f"/proc/self/fd/{descriptor}"))))
        real_fsync(descriptor)

    def replace(source, destination):
        events.append(("replace", Path(destination)))
        real_replace(source, destination)

    monkeypatch.setattr(os, "fsync", sync)
    monkeypatch.setattr(os, "replace", replace)
    finish_install(receiver, receiver.paths, install_id)
    config = receiver.paths.config_path
    replacement = events.index(("replace", config))
    assert any(op == "sync" and path.name.startswith("config.json.")
               for op, path in events[:replacement])
    parent_sync = events.index(("sync", config.parent), replacement)
    journal = staging_directory(receiver.paths, install_id) / install_module.JOURNAL_NAME
    assert replacement < parent_sync < events.index(("sync", journal), replacement)
    assert receiver.load_config()["research_question"] == "accepted context"
    assert receiver.get_sharing_install_state() is None


def test_recovery_retries_config_parent_sync_when_accepted_bytes_already_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openphysics.project import ProjectPaths
    from openphysics import project as project_module

    receiver, install_id = _context_install(tmp_path)
    # Cache stamps can be unchanged across a replacement. Recovery must
    # invalidate the prior layer even when it finds identical accepted bytes.
    project_module.invalidate_config_layer_cache()
    monkeypatch.setattr(project_module, "_file_stamp", lambda path: ("frozen", 7))
    assert receiver.load_config()["research_question"] == ""
    real = ProjectPaths._fsync_config_parent
    attempts: list[Path] = []

    def sync(paths):
        if paths.root == receiver.paths.root:
            attempts.append(paths.config_path.parent)
            if len(attempts) == 1:
                raise OSError(errno.EIO, "transient config directory sync")
        real(paths)

    monkeypatch.setattr(ProjectPaths, "_fsync_config_parent", sync)
    with pytest.raises(OSError, match="transient config"):
        finish_install(receiver, receiver.paths, install_id)
    assert receiver.get_sharing_install_state()["phase"] == "finishing"
    assert json.loads(receiver.paths.config_path.read_text())["research_question"] == "accepted context"
    successor = OpenPhysicsStore(receiver.paths.root)
    recover_install(successor, successor.paths)
    assert len(attempts) == 2
    assert successor.load_config()["research_question"] == "accepted context"
    assert successor.get_sharing_install_state() is None
    assert not staging_directory(successor.paths, install_id).exists()


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="reads descriptors from /proc")
def test_config_file_sync_failure_leaves_old_settings_and_a_recoverable_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    receiver, install_id = _context_install(tmp_path)
    before = receiver.paths.config_path.read_bytes()
    real = os.fsync

    def sync(descriptor):
        path = Path(os.readlink(f"/proc/self/fd/{descriptor}"))
        if path.parent == receiver.paths.config_path.parent and path.name.startswith("config.json."):
            raise OSError(errno.EIO, "transient config file sync")
        real(descriptor)

    with monkeypatch.context() as fault:
        fault.setattr(os, "fsync", sync)
        with pytest.raises(OSError, match="transient config file"):
            finish_install(receiver, receiver.paths, install_id)
    assert receiver.paths.config_path.read_bytes() == before
    assert receiver.get_sharing_install_state()["phase"] == "finishing"
    assert not list(receiver.paths.config_path.parent.glob("config.json.*.tmp"))
    successor = OpenPhysicsStore(receiver.paths.root)
    recover_install(successor, successor.paths)
    assert successor.load_config()["research_question"] == "accepted context"
    assert successor.get_sharing_install_state() is None


@pytest.mark.parametrize("file_only", (False, True))
@pytest.mark.parametrize("supplied_snapshot", (False, True))
def test_capture_refuses_an_install_crossing_its_rows_and_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, file_only: bool,
    supplied_snapshot: bool,
) -> None:
    from contextlib import ExitStack

    from openphysics.sharing import capture as capture_module
    from openphysics.sharing.canonical import object_hash
    from openphysics.sharing.types import CaptureContext

    share = Share(tmp_path)
    source = share.workspace("source")
    if not file_only:
        target = goal(source, "G")
        node(source, "A", "old node", target)
    write(source, "write-up/one.tex", "old file")
    receiver = share.workspace("receiver")
    share.pull(receiver, share.push(source))
    if not file_only:
        node(source, "A", "accepted node", target, update=True)
    write(source, "write-up/one.tex", "accepted file")
    preview = share.preview_pull(receiver, share.push(source))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        apply_choices(preview.plan, _incoming_answers(preview)), scope=preview.scope,
    )
    install_id = stage_install(receiver, receiver.paths, share.origin, plan)
    outside = OpenPhysicsStore(receiver.paths.root)
    before_boundary = outside.get_sharing_read_boundary()
    started, finished = threading.Event(), threading.Event()
    failures: list[BaseException] = []
    original = capture_module._copy_planned

    def install() -> None:
        try:
            started.set()
            commit_install(receiver, receiver.paths, install_id)
            finish_install(receiver, receiver.paths, install_id)
            finished.set()
        except BaseException as exc:
            failures.append(exc)

    thread = threading.Thread(target=install)

    def copy(context, *args):
        if context.store is outside and thread.ident is None:
            thread.start()
            assert started.wait(_INSTALL_THREAD_WAIT_SECONDS)
            thread.join(_INSTALL_THREAD_WAIT_SECONDS)
            assert finished.is_set() and not failures
            assert receiver.get_sharing_install_state() is None
        return original(context, *args)

    monkeypatch.setattr(capture_module, "_copy_planned", copy)
    try:
        # A Push may already hold the rows' snapshot when capture begins.
        outside.ensure_import_ids()
        with ExitStack() as reading:
            connection = (
                reading.enter_context(outside.read_transaction())
                if supplied_snapshot else None
            )
            with pytest.raises(CaptureUnstableError):
                capture_module.capture(
                    CaptureContext(store=outside, paths=outside.paths, scope=(), connection=connection),
                    tmp_path / "old-capture",
                )
    finally:
        if thread.ident is not None:
            thread.join(_INSTALL_THREAD_WAIT_SECONDS)
    assert not thread.is_alive() and finished.is_set() and not failures
    after_boundary = outside.get_sharing_read_boundary()
    assert after_boundary[0] > before_boundary[0]
    assert before_boundary[1] is after_boundary[1] is False
    snapshot = capture_module.capture(
        CaptureContext(store=outside, paths=outside.paths, scope=()),
        tmp_path / "new-capture",
    )
    assert object_hash(b"accepted file") in snapshot.objects
    assert object_hash(b"old file") not in snapshot.objects
    if file_only:
        assert outside.list_nodes() == []
    else:
        assert outside.get_node("A").node.content == "accepted node"
    assert (receiver.paths.root / "write-up/one.tex").read_text() == "accepted file"


@pytest.mark.parametrize("boundary", [
    "payloads", "diff_files", "diff_directories", "diff_placements", "interrupt",
    "preview_files", "preview_placements", "preview_interrupt",
])
def test_diff_refuses_an_install_crossing_its_rows_files_and_placements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boundary: str,
) -> None:
    from openphysics.sharing import diff as diff_module
    from openphysics.sharing.canonical import object_hash

    share = Share(tmp_path)
    source = share.workspace("source")
    target = goal(source, "G")
    node(source, "A", "old node", target)
    write(source, "write-up/one.tex", "old file")
    record = record_directory(source, "77ab.2_R1", {"solver.py": "old record"})
    before = share.push(source)
    receiver = share.workspace("receiver")
    share.pull(receiver, before)
    old = comparable_checkpoint(materialize(share.origin, before, receiver.paths), ())
    node(source, "A", "accepted node", target, update=True)
    write(source, "write-up/one.tex", "accepted file")
    write(source, f"{record}/solver.py", "accepted record")
    preview = share.preview_pull(receiver, share.push(source))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        apply_choices(preview.plan, _incoming_answers(preview)), scope=preview.scope,
    )
    install_id = stage_install(receiver, receiver.paths, share.origin, plan)
    outside = OpenPhysicsStore(receiver.paths.root)
    side = comparable_workspace(outside, outside.paths, ())
    started, finished = threading.Event(), threading.Event()
    failures: list[BaseException] = []
    snapshots = 0
    original_read = outside.read_transaction

    from contextlib import contextmanager

    @contextmanager
    def read():
        nonlocal snapshots
        with original_read() as connection:
            snapshots += 1
            try:
                yield connection
            finally:
                snapshots -= 1

    monkeypatch.setattr(outside, "read_transaction", read)

    def install():
        try:
            started.set()
            commit_install(receiver, receiver.paths, install_id)
            finish_install(receiver, receiver.paths, install_id)
            finished.set()
        except BaseException as exc:
            failures.append(exc)

    thread = threading.Thread(target=install)

    def barrier():
        assert snapshots == 0, "filesystem/placement boundary retains no SQL snapshot"
        if thread.ident is not None:
            return
        thread.start()
        assert started.wait(_INSTALL_THREAD_WAIT_SECONDS)
        thread.join(_INSTALL_THREAD_WAIT_SECONDS)
        assert finished.is_set() and not failures
        assert receiver.get_sharing_install_state() is None
        if boundary in ("interrupt", "preview_interrupt"):
            raise RuntimeError("interrupted diff read")

    original_hash = diff_module._file_hash

    def hashed(path):
        if path == receiver.paths.root / "write-up/one.tex" and boundary not in (
            "diff_placements", "diff_directories", "preview_placements", "preview_interrupt"
        ):
            barrier()
        return original_hash(path)

    monkeypatch.setattr(diff_module, "_file_hash", hashed)
    original_listing = diff_module._listing

    def listing(root, file_root):
        if root == receiver.paths.root / record and boundary == "diff_directories":
            barrier()
        return original_listing(root, file_root)

    monkeypatch.setattr(diff_module, "_listing", listing)
    original_placements = diff_module.paper_placements

    def placements(state):
        result = original_placements(state)
        if state is side and boundary in ("diff_placements", "preview_placements", "preview_interrupt"):
            barrier()
        return result

    monkeypatch.setattr(diff_module, "paper_placements", placements)
    try:
        if boundary == "preview_interrupt":
            with pytest.raises(RuntimeError, match="interrupted diff read"):
                diff_module.StateReads().payloads(side)
        elif boundary == "interrupt":
            with pytest.raises(RuntimeError, match="interrupted diff read"):
                state_payloads(side)
        elif boundary in ("payloads", "preview_files", "preview_placements"):
            with pytest.raises(CaptureUnstableError):
                if boundary == "payloads":
                    state_payloads(side)
                else:
                    diff_module.StateReads().payloads(side)
        else:
            with pytest.raises(CaptureUnstableError):
                diff_states(side, old)
    finally:
        if thread.ident is not None:
            thread.join(_INSTALL_THREAD_WAIT_SECONDS)
    assert not thread.is_alive() and finished.is_set() and not failures
    payloads = state_payloads(side)
    assert next(row for row in payloads["node"].values() if row["label"] == "A")["content"] == "accepted node"
    file_id = file_unit_id(FileAnchor(kind="project"), "write-up/one.tex")
    assert payloads["research_file"][file_id]["object"] == object_hash(b"accepted file")
    assert outside.get_node("A").node.content == "accepted node"
    assert (receiver.paths.root / "write-up/one.tex").read_text() == "accepted file"
    assert (receiver.paths.root / record / "solver.py").read_text() == "accepted record"


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="reads a descriptor's path from /proc")
def test_a_staging_directory_that_cannot_be_made_durable_is_discarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Staging fails, and is discarded rather than committed, when its own
    directory cannot be made durable (fleet review library-024)."""
    share, ours, plan = _pull_plan(tmp_path)
    staging = staging_root(ours.paths)
    _failing_directory_fsync(
        monkeypatch,
        lambda descriptor: Path(os.readlink(f"/proc/self/fd/{descriptor}")).parent == staging,
    )

    with pytest.raises(OSError):
        stage_install(ours, ours.paths, share.origin, plan)
    monkeypatch.undo()

    _untouched(share, ours)


# --- durability of what an install creates (fleet review library-026) ----------


def _recorded_fsyncs(monkeypatch: pytest.MonkeyPatch, root: Path) -> list[str]:
    """Every fsync from here on, in order: the project-relative path of the
    directory or file it flushed, then that file's `inode:<n>`."""
    order: list[str] = []
    real_fsync = install_module.os.fsync

    def fsync(descriptor: int) -> None:
        target = Path(os.readlink(f"/proc/self/fd/{descriptor}"))
        order.append(target.relative_to(root).as_posix() if target.is_relative_to(root) else str(target))
        order.append(f"inode:{os.fstat(descriptor).st_ino}")
        real_fsync(descriptor)

    monkeypatch.setattr(install_module.os, "fsync", fsync)
    return order


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="reads a descriptor's path from /proc")
def test_every_directory_an_install_creates_is_durable_in_the_directory_holding_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Staging makes each directory it created durable in its parent before the
    commit; finishing does so before the marks that depend on it, and a new
    working directory's stamp is fsynced before any move into it is marked."""
    share = Share(tmp_path)
    theirs, _, workdir = _horizon(share)
    (workdir / "deep" / "er").mkdir(parents=True)
    (workdir / "deep" / "er" / "run.py").write_text("print(1)")
    write(theirs, "write-up/a/b/f.tex", "f")
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, share.push(theirs))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        preview.plan, scope=preview.scope,
    )
    root = ours.paths.root.resolve()
    staged_before = {path for path in root.rglob("*") if path.is_dir()}
    order = _recorded_fsyncs(monkeypatch, root)

    install_id = stage_install(ours, ours.paths, share.origin, plan)

    created = sorted(path for path in root.rglob("*") if path.is_dir() and path not in staged_before)
    assert created
    for directory in created:
        holder = directory.parent.relative_to(root).as_posix()
        assert holder in order, f"{directory.relative_to(root)} is not durable in {holder}"

    commit_install(ours, ours.paths, install_id)
    before = {path for path in root.rglob("*") if path.is_dir()}
    order.clear()
    finish_install(ours, ours.paths, install_id)

    journal = staging_directory(ours.paths, install_id).relative_to(root).as_posix() + "/"
    last_mark = max(index for index, name in enumerate(order) if name.startswith(journal))
    made = sorted(
        path for path in root.rglob("*")
        if path.is_dir() and path not in before and ".openphysics" not in path.parts
    )
    assert {path.relative_to(root).as_posix() for path in made} >= {"write-up", "write-up/a", "write-up/a/b"}
    for directory in made:
        holder = directory.parent.relative_to(root).as_posix()
        assert holder in order[:last_mark], f"{directory.relative_to(root)} is not durable in {holder}"
    stamp = next((root / "calculations").iterdir()) / ".openphysics-target"
    assert f"inode:{stamp.stat().st_ino}" in order[:last_mark]


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="reads a descriptor's path from /proc")
def test_a_projection_move_is_durable_in_literature_before_its_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share, ours, preview, _, new_folder = _projection_pull(tmp_path)
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        apply_choices(preview.plan, _incoming_answers(preview)), scope=preview.scope,
    )
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    root = ours.paths.root.resolve()
    order = _recorded_fsyncs(monkeypatch, root)

    finish_install(ours, ours.paths, install_id)

    journal = staging_directory(ours.paths, install_id).relative_to(root).as_posix() + "/journal.jsonl"
    assert (ours.paths.literature_dir / new_folder).is_dir()
    assert "literature" in order[: order.index(journal)]


# --- a fold on any component (fleet review library-012) --------------------------


def _pending_events(share: Share, store: OpenPhysicsStore) -> list[tuple[str, str, str | None]]:
    return [
        (event.kind, event.source_ref, event.local_ref)
        for row in share.draft(store).pending_sources
        for unit in row.units
        for event in unit.events
    ]


def _project_file(path: str) -> str:
    return file_unit_id(FileAnchor(kind="project"), path)


def test_a_directory_folding_onto_a_present_one_takes_the_kept_both_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fold rule holds for every component: an incoming `Chapters/` that folds
    onto the local `chapters/` renames whole, so the local file keeps its bytes,
    and the recorded projection aligns their next checkpoint to it."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/Chapters/a.tex", "theirs")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    write(ours, "write-up/chapters/a.tex", "ours")
    _folding_destination(monkeypatch)

    share.pull(ours, checkpoint)

    renamed = f"write-up/Chapters_{checkpoint[:8]}/a.tex"
    assert (ours.paths.root / "write-up/chapters/a.tex").read_text() == "ours"
    assert (ours.paths.root / renamed).read_text() == "theirs"
    assert _pending_events(share, ours) == [
        ("substitution", _project_file("write-up/Chapters/a.tex"), _project_file(renamed))
    ]

    write(theirs, "write-up/Chapters/a.tex", "theirs, revised")
    later = share.preview_pull(ours, share.push(theirs))
    assert later.plan.unresolved == ()
    assert operations.apply_preview(ours, ours.paths, later) is None
    assert (ours.paths.root / renamed).read_text() == "theirs, revised"
    assert (ours.paths.root / "write-up/chapters/a.tex").read_text() == "ours"


def test_two_planned_directories_that_fold_keep_their_files_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of two incoming directories that fold onto each other, the first in path
    order keeps its spelling and the other renames whole, recorded, so neither
    file changes identity on a folding disk."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/Docs/b.tex", "b")
    write(theirs, "write-up/docs/c.tex", "c")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    _folding_destination(monkeypatch)

    share.pull(ours, checkpoint)

    renamed = f"write-up/docs_{checkpoint[:8]}/c.tex"
    assert (ours.paths.root / "write-up/Docs/b.tex").read_text() == "b"
    assert (ours.paths.root / renamed).read_text() == "c"
    assert not (ours.paths.root / "write-up/docs").exists()
    assert _pending_events(share, ours) == [
        ("substitution", _project_file("write-up/docs/c.tex"), _project_file(renamed))
    ]


def test_a_local_file_the_install_deletes_is_no_fold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Their rename of `Intro.tex` to `intro.tex`, taken with its deletion, lands
    under the new spelling: the install's own deletions are aside."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/Intro.tex", "intro")
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    (theirs.paths.root / "write-up/Intro.tex").rename(theirs.paths.root / "write-up/intro.tex")
    preview = share.preview_pull(ours, share.push(theirs))
    removal = next(choice for choice in preview.plan.unresolved if choice.startswith("removal:"))
    _folding_destination(monkeypatch)

    assert operations.apply_preview(ours, ours.paths, preview, {removal: "deleted"}) is None

    assert sorted(path.name for path in (ours.paths.root / "write-up").iterdir()) == ["intro.tex"]
    assert all(kind != "substitution" for kind, _, _ in _pending_events(share, ours))


def test_a_directory_a_family_reads_under_its_fixed_spelling_is_not_renamed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`write-up/` is read under its fixed spelling, so a local `Write-Up/` is the
    same directory on a folding disk: the comparison starts below it."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/x.tex", "x")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    (ours.paths.root / "Write-Up").mkdir()
    _folding_destination(monkeypatch)
    preview = share.preview_pull(ours, checkpoint)
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[checkpoint], preview.plan,
        scope=preview.scope,
    )

    constrained = install_module._destination_constraints(ours, ours.paths, plan, insensitive=True)

    assert [entry.path for entry in constrained.files] == ["write-up/x.tex"]
    assert constrained.bookkeeping == plan.bookkeeping


# --- the revisions an install moves (fleet review library-013) --------------------


def test_the_commit_moves_every_key_capture_signs_a_family_under() -> None:
    """For each family whose rows the commit writes, the keys it bumps include
    every key a preview signs that family under (sharing.md §"Preview
    validity")."""
    from openphysics.sharing import capture as capture_module

    for key, families in capture_module.OBSERVED_REVISIONS.items():
        for name in families:
            if family_for(name).APPLY is None or name in SETTINGS_FAMILIES:
                continue
            assert key in install_module._REVISIONS_BY_FAMILY.get(name, ()), (name, key)


def test_a_pull_writing_only_change_attribution_refreshes_another_origins_preview(
    tmp_path: Path,
) -> None:
    """An install whose only change is to change records' attribution moves
    `sessions`, which another origin's held preview signs, so that preview is
    prepared again rather than applied over the attribution the install wrote."""
    from openphysics.sharing.origin import OriginStore

    one = OriginStore.create(tmp_path / "one", label="one", audience="collaborators")
    two = OriginStore.create(tmp_path / "two", label="two", audience="collaborators")
    theirs = ensure_project(tmp_path / "theirs")
    ours = ensure_project(tmp_path / "ours")
    for store in (theirs, ours):
        for origin in (one, two):
            bookkeeping.attach_origin(store, origin.identity(), origin.root)

    def push(origin: OriginStore) -> str:
        bookkeeping.select_scope(theirs, origin.identity().origin_id, ())
        attempt = prepare_push(theirs, theirs.paths, origin, collaborator_name="Ada", scope=())
        return publish_attempt(theirs, theirs.paths, origin, attempt.attempt_id).checkpoint_id

    def pull(origin: OriginStore, checkpoint: str) -> Any:
        return operations.preview_pull(ours, ours.paths, origin.identity().origin_id, checkpoint)

    def attributions() -> list[tuple[Any, Any]]:
        with ours.read_transaction() as conn:
            rows = conn.execute("SELECT session_id, attribution_status FROM change_log").fetchall()
        return sorted((row[0], row[1]) for row in rows)

    for session in ("sess-1", "sess-2"):
        theirs.upsert_session_record({
            "session_id": session, "display_name": session, "session_kind": "subagent",
            "provider": "claude_code", "model": "m", "started_at": "2026-09-27T10:00:00Z",
        })
    node(theirs, "A", "a", goal(theirs, "G"))
    for origin in (one, two):
        assert operations.apply_preview(ours, ours.paths, pull(origin, push(origin))) is None
    with theirs.read_transaction() as conn:
        changes = [row["id"] for row in conn.execute("SELECT id FROM change_log").fetchall()]
    theirs.apply_change_attributions(
        [{"change_id": change, "status": "certain", "session_id": "sess-1"} for change in changes]
    )
    held = pull(two, push(two))
    theirs.apply_change_attributions(
        [{"change_id": change, "status": "probable", "session_id": "sess-2"} for change in changes]
    )
    only_attribution = pull(one, push(one))
    assert {key.partition(":")[0] for key in only_attribution.plan.writes} == {"change_event"}

    assert operations.apply_preview(ours, ours.paths, only_attribution) is None
    written = attributions()
    assert set(written) == {("sess-2", "probable")}

    refreshed = operations.apply_preview(ours, ours.paths, held)
    assert refreshed is not None
    assert attributions() == written
    assert refreshed.plan.unresolved and all(
        choice.startswith("unit:change_event:") for choice in refreshed.plan.unresolved
    )


# --- names that fit the destination (ruling R47) ---------------------------------


_LONG = "write-up/" + "n" * 247 + ".tex"


def test_a_kept_both_long_name_installs_under_a_name_that_fits(tmp_path: Path) -> None:
    """Reconciliation's keep-both rename of a 251-byte name keeps as much of its
    stem as fits 255 bytes, `_<c8>` and the suffix whole (fleet review
    library-028)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, _LONG, "v0")
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    write(theirs, _LONG, "theirs v1")
    second = share.push(theirs)
    write(ours, _LONG, "ours v1")
    preview = share.preview_pull(ours, second)
    choice = next(
        choice_id for choice_id, choice in preview.plan.choices.items()
        if "keep_both" in choice.options and choice_id.startswith("unit:research_file")
    )

    assert operations.apply_preview(ours, ours.paths, preview, {choice: "keep_both"}) is None

    kept = "write-up/" + "n" * 242 + f"_{second[:8]}.tex"
    assert len(PurePosixPath(kept).name.encode("utf-8")) == 255
    assert (ours.paths.root / _LONG).read_text() == "ours v1"
    assert (ours.paths.root / kept).read_text() == "theirs v1"
    assert ("substitution", _project_file(_LONG), _project_file(kept)) in _pending_events(share, ours)


def test_a_long_name_folding_at_the_install_takes_a_fitted_kept_both_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The install's own kept-both form for a fold fits 255 bytes too."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, _LONG, "theirs")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    local = "write-up/" + "N" * 247 + ".tex"
    write(ours, local, "ours")
    _folding_destination(monkeypatch)

    share.pull(ours, checkpoint)

    kept = "write-up/" + "n" * 242 + f"_{checkpoint[:8]}.tex"
    assert (ours.paths.root / local).read_text() == "ours"
    assert (ours.paths.root / kept).read_text() == "theirs"


def test_a_name_over_a_smaller_destination_limit_is_projected_to_fit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A destination whose limit is below a published name's length takes the
    name shortened with `_<c8>`, recorded, and their next checkpoint aligns to
    it (fleet review library-016's component length)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    published = "write-up/" + "m" * 76 + ".tex"
    write(theirs, published, "theirs")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    monkeypatch.setattr(install_module, "name_limit", lambda directory: 64, raising=False)

    share.pull(ours, checkpoint)

    projected = "write-up/" + "m" * 51 + f"_{checkpoint[:8]}.tex"
    assert len(PurePosixPath(projected).name) == 64
    assert (ours.paths.root / projected).read_text() == "theirs"
    assert not (ours.paths.root / published).exists()
    assert _pending_events(share, ours) == [
        ("substitution", _project_file(published), _project_file(projected))
    ]

    write(theirs, published, "theirs, revised")
    later = share.preview_pull(ours, share.push(theirs))
    assert later.plan.unresolved == ()
    assert operations.apply_preview(ours, ours.paths, later) is None
    assert (ours.paths.root / projected).read_text() == "theirs, revised"


def test_a_name_no_projection_fits_refuses_the_install_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A suffix longer than the destination's limit leaves no stem to shorten:
    staging refuses before the commit, naming the path."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    published = "write-up/a." + "x" * 40
    write(theirs, published, "theirs")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    monkeypatch.setattr(install_module, "name_limit", lambda directory: 32, raising=False)
    preview = share.preview_pull(ours, checkpoint)

    refreshed = operations.apply_preview(ours, ours.paths, preview)

    assert refreshed is not None and published in refreshed.notice
    assert not (ours.paths.root / "write-up").exists()
    assert ours.get_sharing_install_state() is None
    assert share.draft(ours).pending_sources == ()


def test_a_reserved_name_is_projected_after_its_first_segment() -> None:
    """A reserved device name takes `_<c8>` after its first segment, however many
    extensions follow, so the projection is no device name (fleet review
    library-070)."""
    project = install_module._projected_path
    assert project("CON.tar.gz", "0123abcd", windows=True) == "CON_0123abcd.tar.gz"
    assert project("docs/NUL.a.b/x.md", "0123abcd", windows=True) == "docs/NUL_0123abcd.a.b/x.md"


def test_a_windows_projection_fits_the_limit() -> None:
    """The reserved-name and trailing-character forms keep their names within
    the limit (ruling R47)."""
    project = install_module._projected_component
    assert project("CON.tar.gz", "0123abcd", windows=True, whole=False) == "CON_0123abcd.tar.gz"
    assert project("nul.a.b", "0123abcd", windows=True, whole=False) == "nul_0123abcd.a.b"
    assert project("aux", "0123abcd", windows=True, whole=True) == "aux_0123abcd"
    long_dotted = "d" * 254 + "."
    fitted = project(long_dotted, "0123abcd", windows=True, whole=False, limit=255)
    assert fitted == "d" * 246 + "_0123abcd"
    assert install_module._projected_path("CON.tar.gz/x.md", "0123abcd", windows=True) == (
        "CON_0123abcd.tar.gz/x.md"
    )


# --- review round 1 (F1) --------------------------------------------------------


def _figures_renamed_by_case(tmp_path: Path) -> tuple[Share, OpenPhysicsStore, Any, dict[str, str]]:
    """Their `write-up/Figures/` pulled here, then renamed `figures/` by them: the
    preview of their next checkpoint, with its removal answered `deleted`."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/Figures/a.tex", "a")
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    (theirs.paths.root / "write-up/Figures").rename(theirs.paths.root / "write-up/figures")
    preview = share.preview_pull(ours, share.push(theirs))
    answers = {choice: "deleted" for choice in preview.plan.unresolved if choice.startswith("removal:")}
    return share, ours, preview, answers


def _tree(store: OpenPhysicsStore, top: str = "write-up") -> list[str]:
    root = store.paths.root
    return sorted(path.relative_to(root).as_posix() for path in (root / top).rglob("*"))


def test_a_directory_renamed_by_case_lands_under_the_new_spelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory whose every file the install deletes is no fold: the replay
    removes it once empty, before any file lands, so their rename of `Figures/`
    to `figures/` lands as `figures/`, as a file's rename by case does (review
    round 1, S2)."""
    share, ours, preview, answers = _figures_renamed_by_case(tmp_path)
    _folding_destination(monkeypatch)

    assert operations.apply_preview(ours, ours.paths, preview, answers) is None

    assert _tree(ours) == ["write-up/figures", "write-up/figures/a.tex"]
    assert all(kind != "substitution" for kind, _, _ in _pending_events(share, ours))


def test_a_directory_holding_a_file_the_install_keeps_is_still_a_fold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory the install does not empty stays, so the incoming spelling
    folding onto it takes the kept-both form."""
    share, ours, preview, answers = _figures_renamed_by_case(tmp_path)
    write(ours, "write-up/Figures/mine.tex", "mine")
    preview = share.preview_pull(ours, preview.checkpoint_id)
    answers = {choice: "deleted" for choice in preview.plan.unresolved if choice.startswith("removal:")}
    _folding_destination(monkeypatch)

    assert operations.apply_preview(ours, ours.paths, preview, answers) is None

    renamed = f"write-up/figures_{preview.checkpoint_id[:8]}/a.tex"
    assert (ours.paths.root / renamed).read_text() == "a"
    assert (ours.paths.root / "write-up/Figures/mine.tex").read_text() == "mine"


def test_an_emptied_directory_a_file_came_to_occupy_is_a_named_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The emptied directory goes only once nothing is left in it: a file written
    there after the commit is a lasting refusal, named."""
    share, ours, preview, answers = _figures_renamed_by_case(tmp_path)
    _folding_destination(monkeypatch)
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        apply_choices(preview.plan, answers), scope=preview.scope,
    )
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    write(ours, "write-up/Figures/late.tex", "late")

    with pytest.raises(InstallIncompleteError, match="write-up/Figures: Directory not empty"):
        finish_install(ours, ours.paths, install_id)

    assert (ours.paths.root / "write-up/Figures/late.tex").read_text() == "late"
    assert ours.get_sharing_install_state() is None


@pytest.mark.parametrize("insensitive", [True, False])
def test_a_projected_name_never_lands_on_a_present_entry_of_that_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, insensitive: bool
) -> None:
    """`a:b.tex` projects to `a_b.tex`, another unit's name: it takes the
    kept-both form rather than overwrite the local `a_b.tex` (review round 1,
    S3)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/a:b.tex", "theirs")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    write(ours, "write-up/a_b.tex", "mine")
    monkeypatch.setattr(install_module, "os", WindowsOs(install_module.os))
    monkeypatch.setattr(install_module, "_case_insensitive", lambda staging: insensitive)

    share.pull(ours, checkpoint)
    monkeypatch.undo()

    kept = f"write-up/a_b_{checkpoint[:8]}.tex"
    assert (ours.paths.root / "write-up/a_b.tex").read_text() == "mine"
    assert (ours.paths.root / kept).read_text() == "theirs"
    assert _pending_events(share, ours) == [
        ("substitution", _project_file("write-up/a:b.tex"), _project_file(kept))
    ]


def test_a_projected_name_never_takes_another_planned_paths_own_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Their `a:b.tex` and `a_b.tex` both arrive: `a_b.tex` keeps its own name
    and the projection takes the kept-both form."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/a:b.tex", "colon")
    write(theirs, "write-up/a_b.tex", "underscore")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    monkeypatch.setattr(install_module, "os", WindowsOs(install_module.os))
    monkeypatch.setattr(install_module, "_case_insensitive", lambda staging: True)

    share.pull(ours, checkpoint)
    monkeypatch.undo()

    assert (ours.paths.root / "write-up/a_b.tex").read_text() == "underscore"
    assert (ours.paths.root / f"write-up/a_b_{checkpoint[:8]}.tex").read_text() == "colon"


def test_a_destination_on_another_file_system_refuses_at_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file moves into place by a rename, so a destination on another file
    system than the staging is not placeable: staging refuses it, naming it
    (review round 1, S4)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/x.tex", "x")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    (ours.paths.root / "write-up").mkdir(exist_ok=True)
    real_device = install_module._device
    monkeypatch.setattr(
        install_module, "_device",
        lambda path: -1 if Path(path).name == "write-up" else real_device(path),
    )
    preview = share.preview_pull(ours, checkpoint)

    refreshed = operations.apply_preview(ours, ours.paths, preview)

    assert refreshed is not None and "write-up/x.tex" in refreshed.notice
    assert "another file system" in refreshed.notice
    assert not (ours.paths.root / "write-up/x.tex").exists()
    assert ours.get_sharing_install_state() is None


def test_a_cross_device_move_in_finishing_is_a_lasting_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mount that appears after the commit fails the move with `EXDEV` on every
    retry, so the step is refused and named rather than held (review round 1,
    S4)."""
    share, ours, plan = _pull_plan(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    _raising_once(monkeypatch, errno.EXDEV)

    with pytest.raises(InstallIncompleteError, match=os.strerror(errno.EXDEV)):
        finish_install(ours, ours.paths, install_id)

    assert ours.get_sharing_install_state() is None


def _sharing_violation(winerror: int) -> OSError:
    """What Python raises on Windows for a file another program holds open."""
    exc = PermissionError(errno.EACCES, "The process cannot access the file")
    exc.winerror = winerror  # type: ignore[attr-defined]
    return exc


def test_a_windows_sharing_violation_is_left_to_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sharing or lock violation clears once the other program lets go, so the
    step stays unmarked and recovery places it (review round 1, S5)."""
    assert install_module._lasting(PermissionError(errno.EACCES, "denied"))
    for winerror in (32, 33):
        assert not install_module._lasting(_sharing_violation(winerror))

    share, ours, plan = _pull_plan(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    real_replace = install_module.os.replace
    calls = {"count": 0}

    def held_open_once(source: Any, destination: Any) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            raise _sharing_violation(32)
        real_replace(source, destination)

    monkeypatch.setattr(install_module.os, "replace", held_open_once)
    with pytest.raises(PermissionError):
        finish_install(ours, ours.paths, install_id)
    monkeypatch.undo()

    with ours._schema_bootstrap():
        assert ours.get_sharing_install_state()["phase"] == "finishing"
    recover_install(ours, ours.paths)
    for name in ("one", "two", "three"):
        assert (ours.paths.root / f"write-up/{name}.tex").read_text() == name


@pytest.mark.skipif(_AS_ROOT, reason="permission bits do not bind root")
def test_a_directory_the_fold_cannot_list_refuses_the_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a folding destination, a directory that cannot be read cannot be
    compared: the install refuses, naming it (review round 1, N2)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/sub/a.tex", "a")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    sub = ours.paths.root / "write-up/sub"
    sub.mkdir(parents=True)
    _folding_destination(monkeypatch)
    preview = share.preview_pull(ours, checkpoint)
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[checkpoint], preview.plan,
        scope=preview.scope,
    )
    sub.chmod(0o300)
    try:
        with pytest.raises(PreviewStaleError, match="write-up/sub"):
            install_module._destination_constraints(ours, ours.paths, plan, insensitive=True)
    finally:
        sub.chmod(0o755)


def test_a_stamped_link_is_no_working_directory(tmp_path: Path) -> None:
    """A link in `calculations/` that carries the Goal's stamp and sorts first is
    passed over, as capture's walk passes it over: the Pull lands in the real
    working directory (F6's review, S4)."""
    share = Share(tmp_path)
    theirs, g, workdir = _horizon(share)
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    installed = next((ours.paths.root / "calculations").iterdir())
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / ".openphysics-target").write_text(json.dumps({"target_id": g, "revision": 0}))
    (ours.paths.root / "calculations" / "AAA-link").symlink_to(elsewhere, target_is_directory=True)
    (workdir / "run.py").write_text("print(2)")
    preview = share.preview_pull(ours, share.push(theirs))

    assert operations.apply_preview(ours, ours.paths, preview) is None

    assert (installed / "run.py").read_text() == "print(2)"
    assert sorted(path.name for path in elsewhere.iterdir()) == [".openphysics-target"]


# --- review round 2 (F1) ----------------------------------------------------------


def test_placement_is_linear_in_a_directorys_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Planning 10,000 files into a directory holding 10,000 on a case-insensitive
    destination looks each name up rather than scanning its siblings (review
    round 2, R2-S4). The order of growth is held by the directory listings the
    call makes, which are no more than it makes for 300 files into a directory
    of 300; and by this thread's CPU time, under 8 s (round 1 took 0.81 s of
    wall clock on this machine)."""
    listed = install_module._present_names
    listings = {"count": 0, "bound": None}

    def counted(directory: Path) -> frozenset[str]:
        listings["count"] += 1
        bound = listings["bound"]
        if bound is not None and listings["count"] > bound:
            pytest.fail(
                f"listing {listings['count']} ({directory}) is past the {bound} "
                "listings the placement makes for 300 files"
            )
        return listed(directory)

    monkeypatch.setattr(install_module, "_present_names", counted)

    def placement(size: int) -> tuple[OpenPhysicsStore, InstallPlan]:
        store = ensure_project(tmp_path / f"project-{size}")
        data = store.paths.root / "write-up" / "data"
        data.mkdir(parents=True)
        for index in range(size):
            (data / f"f{index:05d}.dat").write_bytes(b"")
        files = tuple(
            FileEntry(
                family="research_file", anchor=FileAnchor(kind="project"),
                path=f"write-up/data/F{index:05d}.dat", object_hash="0" * 64,
            )
            for index in range(size)
        )
        return store, InstallPlan(
            operation="pull", origin_id="o", checkpoint_id="c" * 64,
            plan=ReconciliationPlan(), files=files,
        )

    small_store, small_plan = placement(300)
    install_module._destination_constraints(
        small_store, small_store.paths, small_plan, insensitive=True
    )
    assert listings["count"] > 0, "the placement over 300 files listed no directory"
    listings["count"], listings["bound"] = 0, listings["count"]
    store, plan = placement(10_000)

    started = time.thread_time()
    placed = install_module._destination_constraints(store, store.paths, plan, insensitive=True)
    elapsed = time.thread_time() - started

    assert elapsed < 8.0, elapsed
    assert {PurePosixPath(entry.path).name for entry in placed.files} == {
        f"F{index:05d}_cccccccc.dat" for index in range(10_000)
    }


def test_a_directory_renamed_by_case_inside_a_root_written_whole_applies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Their import renames its `Figs/` to `figs/`: the root's clear removes the
    old spelling with the rest of the root, so no emptied directory is removed
    inside it and the install applies (review round 2, R2-B1)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    imported(theirs, "imp-1111111111111111", "openphysics-imports/notes", {"Figs/a.md": "a", "b.md": "b"})
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    root = theirs.paths.root / "openphysics-imports/notes"
    (root / "Figs").rename(root / "figs")
    checkpoint = share.push(theirs)
    _folding_destination(monkeypatch)
    preview = share.preview_pull(ours, checkpoint)
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[checkpoint], preview.plan,
        scope=preview.scope,
    )

    install_id = stage_install(ours, ours.paths, share.origin, plan)
    steps, _ = install_module._read_journal(
        staging_directory(ours.paths, install_id) / install_module.JOURNAL_NAME
    )
    commit_install(ours, ours.paths, install_id)
    finish_install(ours, ours.paths, install_id)

    assert [step["path"] for step in steps if step["op"] == "delete"] == ["openphysics-imports/notes"]
    assert _tree(ours, "openphysics-imports") == [
        "openphysics-imports/notes",
        "openphysics-imports/notes/b.md",
        "openphysics-imports/notes/figs",
        "openphysics-imports/notes/figs/a.md",
    ]
    assert ours.get_sharing_install_state() is None


@pytest.mark.parametrize("folding", [False, True])
def test_projected_names_below_a_projected_directory_stay_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folding: bool
) -> None:
    """Their `a:b/c:d.tex` and `a:b/c_d.tex`: the directory projects to `a_b`,
    and below it `c_d.tex` keeps its own name while `c:d.tex` takes the
    kept-both form, each move recorded once against its own unit (review round
    2, R2-S1)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/a:b/c:d.tex", "colon")
    write(theirs, "write-up/a:b/c_d.tex", "underscore")
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    destination(monkeypatch, windows=True, folding=folding)

    share.pull(ours, checkpoint)
    monkeypatch.undo()

    kept = f"write-up/a_b/c_d_{checkpoint[:8]}.tex"
    assert _tree(ours) == ["write-up/a_b", "write-up/a_b/c_d.tex", kept]
    assert (ours.paths.root / "write-up/a_b/c_d.tex").read_text() == "underscore"
    assert (ours.paths.root / kept).read_text() == "colon"
    assert sorted(_pending_events(share, ours)) == [
        ("substitution", _project_file("write-up/a:b/c:d.tex"), _project_file(kept)),
        ("substitution", _project_file("write-up/a:b/c_d.tex"), _project_file("write-up/a_b/c_d.tex")),
    ]


@pytest.mark.parametrize("folding", [False, True])
def test_a_projected_import_root_never_takes_another_roots_own_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folding: bool
) -> None:
    """Their imports at `a:b` and `a_b`: `a_b` keeps its root and `a:b` takes the
    kept-both form of its projection, one root rename recorded against its own
    import, and an edit to each comes back as an update (review round 2,
    R2-S2)."""
    colon, underscore = "imp-aaaaaaaaaaaaaaaa", "imp-bbbbbbbbbbbbbbbb"
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    imported(theirs, colon, "openphysics-imports/a:b", {"x.md": "colon"})
    imported(theirs, underscore, "openphysics-imports/a_b", {"x.md": "underscore"})
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    destination(monkeypatch, windows=True, folding=folding)

    share.pull(ours, checkpoint)

    renamed = f"openphysics-imports/a_b_{checkpoint[:8]}"
    assert import_rows(ours) == {colon: renamed, underscore: "openphysics-imports/a_b"}
    assert (ours.paths.root / renamed / "x.md").read_text() == "colon"
    assert (ours.paths.root / "openphysics-imports/a_b/x.md").read_text() == "underscore"
    assert [
        (unit.unit, event.source_ref, event.local_ref)
        for row in share.draft(ours).pending_sources
        for unit in row.units
        for event in unit.events
        if event.kind == "substitution"
    ] == [(UnitRef("imported_material", colon), "openphysics-imports/a:b", renamed)]

    write(theirs, "openphysics-imports/a:b/x.md", "colon, revised")
    write(theirs, "openphysics-imports/a_b/x.md", "underscore, revised")
    later = share.preview_pull(ours, share.push(theirs))
    assert later.plan.unresolved == ()
    assert {
        later.plan.choices[f"unit:imported_material:{import_id}"].kind
        for import_id in (colon, underscore)
    } == {"update"}
    assert operations.apply_preview(ours, ours.paths, later) is None
    assert (ours.paths.root / renamed / "x.md").read_text() == "colon, revised"
    assert (ours.paths.root / "openphysics-imports/a_b/x.md").read_text() == "underscore, revised"


def _renamed_by_them(
    tmp_path: Path, files: dict[str, str], change: Any
) -> tuple[Share, OpenPhysicsStore, Any, dict[str, str]]:
    """Their ``files`` pulled here, then ``change`` made to their workspace root:
    the preview of their next checkpoint, its removals answered `deleted`."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    for path, body in files.items():
        write(theirs, path, body)
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    change(theirs.paths.root / "write-up")
    preview = share.preview_pull(ours, share.push(theirs))
    answers = {choice: "deleted" for choice in preview.plan.unresolved if choice.startswith("removal:")}
    return share, ours, preview, answers


def _nested_rename(root: Path) -> None:
    (root / "Chapters/Figures").rename(root / "Chapters/figures")
    (root / "Chapters").rename(root / "chapters")


def _directory_and_file_rename(root: Path) -> None:
    (root / "Figures/A.tex").rename(root / "Figures/a.tex")
    (root / "Figures").rename(root / "figures")


def _directory_to_file(root: Path) -> None:
    (root / "Notes/a.tex").unlink()
    (root / "Notes").rmdir()
    (root / "notes").write_text("file")


@pytest.mark.parametrize(
    ("files", "change", "landed"),
    [
        (
            {"write-up/Chapters/Figures/a.tex": "a"},
            _nested_rename,
            ["write-up/chapters", "write-up/chapters/figures", "write-up/chapters/figures/a.tex"],
        ),
        (
            {"write-up/Figures/A.tex": "a"},
            _directory_and_file_rename,
            ["write-up/figures", "write-up/figures/a.tex"],
        ),
        ({"write-up/Notes/a.tex": "a"}, _directory_to_file, ["write-up/notes"]),
    ],
    ids=["nested", "directory-and-file", "directory-to-file"],
)
def test_the_installs_own_removals_are_compared_as_the_destination_compares_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str], change: Any, landed: list[str]
) -> None:
    """On a folding destination a directory whose files the install deletes is
    no fold at any depth, whatever its spelling: their renames by case land
    under the new spelling, and a directory they replace by a file of its
    folded name is replaced, with no move recorded (review round 2, R2-S3)."""
    share, ours, preview, answers = _renamed_by_them(tmp_path, files, change)
    _folding_destination(monkeypatch)

    assert operations.apply_preview(ours, ours.paths, preview, answers) is None

    assert _tree(ours) == landed
    assert all(kind != "substitution" for kind, _, _ in _pending_events(share, ours))


@pytest.mark.skipif(_AS_ROOT, reason="permission bits do not bind root")
def test_the_directory_of_import_roots_the_placement_cannot_list_refuses_the_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An import root is placed as a child of its directory, which a folding
    destination compares through its listing: one that cannot be read refuses
    the install, naming it (review round 2, R2-N1)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    imported(theirs, "imp-bbbbbbbbbbbbbbbb", "openphysics-imports/bundle", {"a.md": "theirs"})
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    imported(ours, "imp-aaaaaaaaaaaaaaaa", "openphysics-imports/other", {"a.md": "ours"})
    _folding_destination(monkeypatch)
    preview = share.preview_pull(ours, checkpoint)
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[checkpoint], preview.plan,
        scope=preview.scope,
    )
    parent = ours.paths.root / "openphysics-imports"
    parent.chmod(0o300)
    try:
        with pytest.raises(PreviewStaleError, match="openphysics-imports"):
            install_module._destination_constraints(ours, ours.paths, plan, insensitive=True)
    finally:
        parent.chmod(0o755)


def test_a_path_the_installs_own_removals_clear_is_placeable_whatever_their_spelling(
    tmp_path: Path,
) -> None:
    """Their `Notes/` deleted and a file `notes` added: on a folding disk the
    file's path answers as the directory, which the removals clear, spelled
    otherwise; it is placeable there, and still a local directory where names
    are compared as spelled (review round 2, R2-S3)."""
    store = ensure_project(tmp_path / "project")
    # The directory as a folding disk answers for `write-up/notes`.
    (store.paths.root / "write-up/notes").mkdir(parents=True)
    staging = store.paths.root / "staging"
    staging.mkdir()
    plan = InstallPlan(
        operation="pull", origin_id="o", checkpoint_id="c" * 64, plan=ReconciliationPlan(),
        files=(
            FileEntry(
                family="research_file", anchor=FileAnchor(kind="project"),
                path="write-up/notes", object_hash="0" * 64,
            ),
        ),
    )
    removals = [
        {"op": "delete", "anchor": {"kind": "project"}, "path": "write-up/Notes/a.tex"},
        {"op": "delete", "anchor": {"kind": "project"}, "path": "write-up/Notes", "empty": True},
    ]

    install_module._refuse_unplaceable(store, store.paths, plan, removals, staging, insensitive=True)

    with pytest.raises(PreviewStaleError, match="write-up/notes: a local directory stands there"):
        install_module._refuse_unplaceable(store, store.paths, plan, removals, staging, insensitive=False)


# --- review round 3 (F1) ----------------------------------------------------------

_NFC_NAME, _NFD_NAME = "café.md", "café.md"


@pytest.mark.parametrize(
    ("ours_name", "their_name"),
    [(_NFC_NAME, _NFD_NAME), (_NFD_NAME, _NFC_NAME)],
    ids=["ours-nfc", "ours-nfd"],
)
def test_a_name_in_another_normalization_form_is_the_same_name_where_names_fold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ours_name: str, their_name: str
) -> None:
    """A case-folding file system folds a name's Unicode normalization form with
    its case: their `café.md`, spelled in the other form, is our local file's
    name, so it takes the kept-both form and ours keeps its bytes (review round
    3, R3-S1)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    ours = share.workspace("ours")
    write(ours, f"write-up/{ours_name}", "ours")
    write(theirs, f"write-up/{their_name}", "theirs")
    checkpoint = share.push(theirs)
    _folding_destination(monkeypatch)

    share.pull(ours, checkpoint)

    renamed = f"write-up/{their_name[:-3]}_{checkpoint[:8]}.md"
    assert (ours.paths.root / "write-up" / ours_name).read_text() == "ours"
    assert (ours.paths.root / renamed).read_text() == "theirs"
    assert _pending_events(share, ours) == [
        ("substitution", _project_file(f"write-up/{their_name}"), _project_file(renamed))
    ]


_CONVERSATION = "openphysics-imports/transcripts/a-conversation"


@pytest.mark.parametrize("kind", ["directory-root", "file-root", "conversation"])
def test_an_incoming_import_root_keeps_clear_of_a_local_entry_no_import_holds(
    tmp_path: Path, kind: str
) -> None:
    """Our entry at an import root's path is no import's: their new import there,
    copied or a conversation, takes the kept-both rename form beside it, and ours
    stays as it is (review round 3, R3-S3)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    ours = share.workspace("ours")
    import_id = "imp-aaaaaaaaaaaaaaaa"
    if kind == "file-root":
        root = local = "openphysics-imports/h.md"
        write(ours, local, "ours")
        file_import(theirs, import_id, root, b"theirs")
    elif kind == "directory-root":
        root, local = "openphysics-imports/r", "openphysics-imports/r/mine.md"
        write(ours, local, "ours")
        imported(theirs, import_id, root, {"x.md": "theirs"})
    else:
        root, local = _CONVERSATION, f"{_CONVERSATION}/mine.md"
        write(ours, local, "ours")
        conversation(theirs, import_id, root, {"x.md": "theirs"})
    checkpoint = share.push(theirs)

    share.pull(ours, checkpoint)

    c8 = checkpoint[:8]
    renamed = f"openphysics-imports/h_{c8}.md" if kind == "file-root" else f"{root}_{c8}"
    landed = renamed if kind == "file-root" else f"{renamed}/x.md"
    rows = conversation_rows(ours) if kind == "conversation" else import_rows(ours)
    assert (ours.paths.root / local).read_text() == "ours"
    assert (ours.paths.root / landed).read_text() == "theirs"
    assert rows == {import_id: renamed}
    assert _root_renames(share, ours) == [("imported_material", root, renamed)]


@pytest.mark.parametrize("kind", ["directory-root", "file-root", "conversation"])
def test_an_import_its_collaborator_edits_is_updated_where_it_is(tmp_path: Path, kind: str) -> None:
    """Their import pulled, then edited by them: the workspace holds that import
    at its root, whichever manifest names it, so the next Pull rewrites it there
    and places nothing beside it (review round 3, R3-S3's hold)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    import_id = "imp-1111111111111111"
    if kind == "file-root":
        root = member = "openphysics-imports/handout.md"
        file_import(theirs, import_id, root, b"one")
    elif kind == "directory-root":
        root, member = "openphysics-imports/notes", "openphysics-imports/notes/a.md"
        imported(theirs, import_id, root, {"a.md": "one", "sub/b.md": "b"})
    else:
        root, member = _CONVERSATION, f"{_CONVERSATION}/transcript.md"
        conversation(theirs, import_id, root, {"transcript.md": "one", "raw.json": "{}"})
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    (theirs.paths.root / member).write_text("two")

    later = share.preview_pull(ours, share.push(theirs))
    choice = later.plan.choices[f"unit:imported_material:{import_id}"]
    assert (choice.kind, later.plan.unresolved) == ("update", ())
    assert operations.apply_preview(ours, ours.paths, later) is None

    rows = conversation_rows(ours) if kind == "conversation" else import_rows(ours)
    assert (ours.paths.root / member).read_text() == "two"
    assert rows == {import_id: root}
    parent = (ours.paths.root / root).parent
    assert sorted(entry.name for entry in parent.iterdir()) == [PurePosixPath(root).name]
    assert _root_renames(share, ours) == []


def _three_pulls_adding_to(
    share: Share, theirs: OpenPhysicsStore, ours: OpenPhysicsStore, directory: str
) -> list[str]:
    """Three Pulls, each adding one file to their ``directory``; the checkpoints."""
    checkpoints = []
    for name in ("f.tex", "g.tex", "h.tex"):
        write(theirs, f"write-up/{directory}/{name}", name)
        checkpoints.append(share.push(theirs))
        share.pull(ours, checkpoints[-1])
    return checkpoints


def _edited_all_arrive_as_updates(
    share: Share, theirs: OpenPhysicsStore, ours: OpenPhysicsStore, directory: str, placed: str
) -> None:
    for name in ("f.tex", "g.tex", "h.tex"):
        write(theirs, f"write-up/{directory}/{name}", f"{name}, revised")
    later = share.preview_pull(ours, share.push(theirs))
    assert later.plan.unresolved == ()
    assert {
        choice.kind for choice in later.plan.choices.values() if choice.unit.family == "research_file"
    } == {"update"}
    assert operations.apply_preview(ours, ours.paths, later) is None
    for name in ("f.tex", "g.tex", "h.tex"):
        assert (ours.paths.root / placed / name).read_text() == f"{name}, revised"


@pytest.mark.parametrize("folding", [False, True])
def test_a_projected_directory_gathers_the_files_later_pulls_add_to_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folding: bool
) -> None:
    """Their `a:b/` is placed at `a_b/` on Windows; the files later Pulls add to
    it land there beside the members the workspace holds, each move recorded
    against its own unit (review round 3, R3-S2)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    ours = share.workspace("ours")
    destination(monkeypatch, windows=True, folding=folding)

    _three_pulls_adding_to(share, theirs, ours, "a:b")

    assert _tree(ours) == [
        "write-up/a_b", "write-up/a_b/f.tex", "write-up/a_b/g.tex", "write-up/a_b/h.tex"
    ]
    assert {
        (source, local)
        for kind, source, local in _pending_events(share, ours)
        if kind == "substitution"
    } == {
        (_project_file(f"write-up/a:b/{name}"), _project_file(f"write-up/a_b/{name}"))
        for name in ("f.tex", "g.tex", "h.tex")
    }
    _edited_all_arrive_as_updates(share, theirs, ours, "a:b", "write-up/a_b")


def test_a_directory_renamed_beside_a_local_one_gathers_the_files_later_pulls_add(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Their `Figs/` beside our local `figs/` on a folding destination is placed
    at `Figs_<c8>/`; the files later Pulls add to it land there too, and ours
    stays apart (review round 3, R3-S2)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    ours = share.workspace("ours")
    write(ours, "write-up/figs/mine.tex", "mine")
    _folding_destination(monkeypatch)

    checkpoints = _three_pulls_adding_to(share, theirs, ours, "Figs")

    placed = f"write-up/Figs_{checkpoints[0][:8]}"
    assert _tree(ours) == [
        placed, f"{placed}/f.tex", f"{placed}/g.tex", f"{placed}/h.tex",
        "write-up/figs", "write-up/figs/mine.tex",
    ]
    _edited_all_arrive_as_updates(share, theirs, ours, "Figs", placed)
    assert (ours.paths.root / "write-up/figs/mine.tex").read_text() == "mine"


def test_a_directory_replaced_by_a_file_of_its_own_spelling_is_refused_at_staging(
    tmp_path: Path,
) -> None:
    """Their `notes/` emptied and a file `notes` added: the file keeps its name,
    the emptied directory a child spelled alike takes stays, and the file finds
    a local directory at its path, which staging refuses, naming it (review
    round 3, R3-N3)."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/notes/a.tex", "a")
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    (theirs.paths.root / "write-up/notes/a.tex").unlink()
    (theirs.paths.root / "write-up/notes").rmdir()
    write(theirs, "write-up/notes", "file")
    preview = share.preview_pull(ours, share.push(theirs))
    answers = {choice: "deleted" for choice in preview.plan.unresolved if choice.startswith("removal:")}

    refreshed = operations.apply_preview(ours, ours.paths, preview, answers)

    assert refreshed is not None
    assert "write-up/notes: a local directory stands there" in refreshed.notice
    assert (ours.paths.root / "write-up/notes/a.tex").read_text() == "a"
    assert ours.get_sharing_install_state() is None


# --- a staged file's name says nothing of its destination ------------------------


def _path_limit(directory: Path) -> int | None:
    """`os.pathconf`'s `PC_PATH_MAX` for ``directory``, where the system reports one."""
    try:
        limit = os.pathconf(directory, "PC_PATH_MAX")
    except (AttributeError, OSError, ValueError):
        return None
    return limit if isinstance(limit, int) and limit > 0 else None


def _long_relative(root: Path, length: int, tail: str = "f", top: str = "write-up") -> str:
    """A path below ``top`` whose whole path below ``root`` is ``length`` bytes:
    components of 200 bytes, and a last one of ``tail`` that takes the rest."""
    room = length - len(os.fsencode(root)) - 1
    parts = [top]
    used = len(os.fsencode(top))
    while room - used - 1 > 255:
        parts.append("d" * 200)
        used += 201
    parts.append(tail * (room - used - 1))
    relative = "/".join(parts)
    assert len(os.fsencode(root / relative)) == length
    return relative


def _multibyte_relative(root: Path, length: int, tail: str = "f") -> str:
    """A `write-up/` path whose whole path below ``root`` is ``length`` bytes,
    its names of characters of three bytes and of two, and ``tail`` once
    where an odd byte is left."""
    room = length - len(os.fsencode(root)) - 1
    parts = ["write-up"]
    used = len(parts[0])
    while room - used - 1 > 255:
        parts.append("中" * 66)
        used += 199
    last = room - used - 1
    parts.append("é" * (last // 2) + tail * (last % 2))
    relative = "/".join(parts)
    assert len(os.fsencode(root / relative)) == length
    assert len(str(root / relative)) < length
    return relative


def _long_pull(
    tmp_path: Path,
    lengths: Any,
    relative_of: Any = _long_relative,
    prepare: Any = None,
) -> tuple[Share, OpenPhysicsStore, Any, list[str], int]:
    """A Pull of files whose whole paths at the receiver are the ``lengths`` the
    receiver's path limit gives, each made by ``relative_of``: the receiver's
    root is longer than the sender's, so the sender holds each of them, and its
    materialization's database path stays under SQLite's 512 bytes.
    ``prepare`` is handed the receiver before its preview."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    ours = share.workspace("ours-" + "r" * 120)
    limit = _path_limit(ours.paths.root)
    if limit is None:
        pytest.skip("the system reports no path limit")
    relatives = [
        relative_of(ours.paths.root, length, tail)
        for length, tail in zip(lengths(limit), "fgh")
    ]
    for relative in relatives:
        write(theirs, relative, "a long one")
    if prepare is not None:
        prepare(ours)
    preview = share.preview_pull(ours, share.push(theirs))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        preview.plan, scope=preview.scope,
    )
    return share, ours, plan, relatives, limit


def test_a_destination_one_byte_under_the_path_limit_stages_and_installs(
    tmp_path: Path,
) -> None:
    """The staged file's name is its number, so a destination the file system
    takes is staged and installed whatever its length, and `files/` holds the
    numbered files and no directory."""
    share, ours, plan, (relative,), limit = _long_pull(tmp_path, lambda limit: [limit - 1])

    install_id = stage_install(ours, ours.paths, share.origin, plan)

    staged = staging_directory(ours.paths, install_id) / install_module.FILES_DIRNAME
    assert [(path.name, path.is_file()) for path in staged.iterdir()] == [("0", True)]
    steps, _ = install_module._read_journal(
        staging_directory(ours.paths, install_id) / install_module.JOURNAL_NAME
    )
    assert [step["from"] for step in steps if step["op"] == "move"] == ["files/0"]
    commit_install(ours, ours.paths, install_id)
    finish_install(ours, ours.paths, install_id)

    assert len(os.fsencode(ours.paths.root / relative)) == limit - 1
    assert (ours.paths.root / relative).read_text(encoding="utf-8") == "a long one"
    assert ours.get_sharing_install_state() is None


def test_an_install_an_earlier_build_staged_at_mirrored_paths_replays(tmp_path: Path) -> None:
    """A journal whose `from` names each file where an earlier build staged it
    replays: a file at `files/` and its project-relative path as staging
    resolved it, a Goal's file under the working directory staging planned for
    it among them, and a paper's file whose paper the commit registers at
    `files/_unresolved/<n>/<name>`, `n` its number among the plan's files. The
    replay reads `from` and nothing else of the staging's layout."""
    share = Share(tmp_path)
    theirs, _, _ = _horizon(share)
    write(theirs, "write-up/a/one.tex", "one")
    write(theirs, "write-up/two.tex", "two")
    paper(theirs, {"arxiv_id": "2502.00002"}, note="a read")
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, share.push(theirs))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        preview.plan, scope=preview.scope,
    )
    planned = _planned_name(ours, plan)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    staging = staging_directory(ours.paths, install_id)
    journal = staging / install_module.JOURNAL_NAME
    steps, _ = install_module._read_journal(journal)
    layouts: dict[str, str] = {}
    for step in steps:
        if step["op"] != "move":
            continue
        kind = step["anchor"]["kind"]
        if kind == "project":
            mirrored = f"files/{step['path']}"
        elif kind == "working_dir":
            mirrored = f"files/calculations/{planned}/{step['path']}"
        else:
            number = PurePosixPath(step["from"]).name
            mirrored = f"files/_unresolved/{number}/{PurePosixPath(step['path']).name}"
        layouts[kind] = mirrored
        (staging / mirrored).parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging / step["from"], staging / mirrored)
        step["from"] = mirrored
    assert sorted(layouts) == ["paper_dir", "project", "working_dir"]
    install_module._write_journal(journal, steps)

    commit_install(ours, ours.paths, install_id)
    finish_install(ours, ours.paths, install_id)

    assert (ours.paths.root / "write-up/a/one.tex").read_text() == "one"
    assert (ours.paths.root / "write-up/two.tex").read_text() == "two"
    (installed,) = (ours.paths.root / "calculations").iterdir()
    assert installed.name == planned
    assert (installed / "run.py").read_text() == "print(1)"
    folder = ours.find_paper({"arxiv_id": "2502.00002"})["folder"]
    assert (ours.paths.literature_dir / folder / "read.md").read_text() == "a read"
    assert ours.get_sharing_install_state() is None
    assert not staging.exists()


# --- a replay resumes in the working directory it made ---------------------------


_STOP_THE_REPLAY = textwrap.dedent(
    """
    import os, sys
    from pathlib import Path
    from openphysics.store import OpenPhysicsStore
    from openphysics.sharing import install

    root, stop = sys.argv[1:3]
    if stop == "stamp":
        real = install.write_durably

        def write(path, payload, **options):
            if Path(path).name == install.TARGET_STAMP_NAME:
                os._exit(86)
            return real(path, payload, **options)

        install.write_durably = write
    else:
        real_replace = os.replace

        def replace(source, destination, *args, **options):
            if Path(destination).name == install.TARGET_STAMP_NAME:
                os._exit(86)
            return real_replace(source, destination, *args, **options)

        os.replace = replace
    store = OpenPhysicsStore(Path(root))
    install.recover_install(store, store.paths)
    """
)


def _horizon_plan(tmp_path: Path) -> tuple[Share, OpenPhysicsStore, Any, str]:
    """A receiver, the install plan of a Pull bringing the Goal Horizon's
    working directory, and the directory's name as staging plans it."""
    share = Share(tmp_path)
    theirs, _, _ = _horizon(share)
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, share.push(theirs))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        preview.plan, scope=preview.scope,
    )
    return share, ours, plan, _planned_name(ours, plan)


def _planned_name(store: OpenPhysicsStore, plan: Any) -> str:
    (name,) = install_module._planned_working_directories(
        store, store.paths, plan, insensitive=False
    ).values()
    return name


def _calculations(store: OpenPhysicsStore) -> dict[str, list[str]]:
    """Each entry under `calculations/` and the names it holds."""
    root = store.paths.root / "calculations"
    return {
        entry.name: sorted(path.name for path in entry.iterdir()) if entry.is_dir() else []
        for entry in sorted(root.iterdir())
    }


@pytest.mark.parametrize("stop", ["stamp", "replace"])
def test_a_replay_stopped_before_its_working_directory_is_stamped_resumes_in_it(
    tmp_path: Path, stop: str
) -> None:
    """A replay stopped between the `mkdir` of a Goal's working directory and its
    stamp, or at the replace of the stamp's temporary copy, each in a process
    that exits there: recovery installs into that directory, stamped, with no
    `-2` beside it and no temporary in it."""
    share, ours, plan, planned = _horizon_plan(tmp_path)
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)

    stopped = subprocess.run(
        [sys.executable, "-c", _STOP_THE_REPLAY, str(ours.paths.root), stop],
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert stopped.returncode == 86, stopped.stderr
    assert ours.get_sharing_install_state()["phase"] == "finishing"
    held = _calculations(ours)
    assert list(held) == [planned]
    if stop == "replace":
        # The writer's own temporary copy, as `write_durably` names it.
        (left,) = held[planned]
        assert re.fullmatch(r"\.\.openphysics-target\.[0-9a-f]{8}\.tmp", left), left
    else:
        assert held[planned] == []

    recover_install(ours, ours.paths)

    assert _calculations(ours) == {planned: [".openphysics-target", "run.py"]}
    assert (ours.paths.root / "calculations" / planned / "run.py").read_text() == "print(1)"
    assert ours.get_sharing_install_state() is None


def _empty(directory: Path, tmp_path: Path) -> None:
    directory.mkdir(parents=True)


def _a_file(directory: Path, tmp_path: Path) -> None:
    directory.mkdir(parents=True)
    (directory / "notes.txt").write_text("mine")


def _an_empty_subdirectory(directory: Path, tmp_path: Path) -> None:
    (directory / "sub").mkdir(parents=True)


def _a_link(directory: Path, tmp_path: Path) -> None:
    directory.mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    (directory / "link").symlink_to(tmp_path / "elsewhere", target_is_directory=True)


def _a_lookalike(directory: Path, tmp_path: Path) -> None:
    directory.mkdir(parents=True)
    (directory / "..openphysics-target.mine.tmp").write_text("mine")


def _a_directory_named_as_a_temporary(directory: Path, tmp_path: Path) -> None:
    (directory / "..openphysics-target.abcdef01.tmp").mkdir(parents=True)


def _itself_a_link(directory: Path, tmp_path: Path) -> None:
    (tmp_path / "elsewhere").mkdir()
    directory.parent.mkdir(parents=True)
    directory.symlink_to(tmp_path / "elsewhere", target_is_directory=True)


def _itself_a_dangling_link(directory: Path, tmp_path: Path) -> None:
    directory.parent.mkdir(parents=True)
    directory.symlink_to(tmp_path / "nowhere", target_is_directory=True)


def _a_file_named(name: str) -> Any:
    def make(directory: Path, tmp_path: Path) -> None:
        directory.mkdir(parents=True)
        (directory / name).write_text("mine")

    return make


def _a_link_to_a_file_named_as_a_temporary(directory: Path, tmp_path: Path) -> None:
    directory.mkdir(parents=True)
    (tmp_path / "elsewhere.txt").write_text("mine")
    (directory / "..openphysics-target.abcdef01.tmp").symlink_to(tmp_path / "elsewhere.txt")


@pytest.mark.parametrize(
    ("make", "taken"),
    [
        (_empty, True),
        (_a_file, False),
        (_an_empty_subdirectory, False),
        (_a_link, False),
        (_a_lookalike, False),
        (_a_file_named("..openphysics-target.abcdef0.tmp"), False),
        (_a_file_named("..openphysics-target.abcdef012.tmp"), False),
        (_a_file_named("..openphysics-target.ABCDEF01.tmp"), False),
        (_a_file_named(".openphysics-target.abcdef01.tmp"), False),
        (_a_file_named("..openphysics-target.abcdef01.tmpx"), False),
        (_a_link_to_a_file_named_as_a_temporary, False),
        (_a_directory_named_as_a_temporary, False),
        (_itself_a_link, False),
        (_itself_a_dangling_link, False),
    ],
)
def test_a_persons_directory_at_the_working_directorys_name_is_taken_only_empty(
    tmp_path: Path, make: Any, taken: bool
) -> None:
    """A person's own empty directory at the name is taken. One that holds a
    file, an empty subdirectory, a link, a file whose name only resembles a
    stamp's temporary copy (another word, seven or nine hex digits, upper-case
    hex, one leading dot, a longer suffix), or a link or a directory named as
    one, and a link at the name itself, to a directory or to nothing, is left
    with what it holds, and the Goal's directory is `<name>-2`. Staging plans
    the directory the replay takes, in each."""
    share = Share(tmp_path)
    theirs, g, _ = _horizon(share)
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, share.push(theirs))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        preview.plan, scope=preview.scope,
    )
    name = _planned_name(ours, plan)
    person = ours.paths.root / "calculations" / name
    make(person, tmp_path)
    before = _calculations(ours)[name]
    planned = _planned_name(ours, plan)

    install_module.install(ours, ours.paths, share.origin, plan)

    expected = name if taken else f"{name}-2"
    assert planned == expected
    landed = ours.paths.root / "calculations" / expected
    assert sorted(path.name for path in landed.iterdir()) == [".openphysics-target", "run.py"]
    assert json.loads((landed / ".openphysics-target").read_text())["target_id"] == g
    if not taken:
        assert _calculations(ours)[name] == before
        assert sorted(_calculations(ours)) == [name, expected]


@pytest.mark.skipif(_AS_ROOT, reason="permission bits do not bind root")
def test_a_directory_at_the_working_directorys_name_that_cannot_be_listed_is_left(
    tmp_path: Path,
) -> None:
    """A directory that cannot be listed (mode 0o300) is not free: it is left,
    and the Goal's directory, as staging plans it, is `<name>-2`."""
    share, ours, plan, name = _horizon_plan(tmp_path)
    person = ours.paths.root / "calculations" / name
    person.mkdir(parents=True)
    person.chmod(0o300)
    try:
        planned = _planned_name(ours, plan)
        install_module.install(ours, ours.paths, share.origin, plan)
    finally:
        person.chmod(0o755)

    assert planned == f"{name}-2"
    assert _calculations(ours) == {name: [], planned: [".openphysics-target", "run.py"]}


def _read_only(directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory.mkdir(parents=True)
    directory.chmod(0o555)


def _read_only_holding_a_temporary(directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory.mkdir(parents=True)
    (directory / "..openphysics-target.abcdef01.tmp").write_text("")
    directory.chmod(0o555)


def _on_another_file_system(directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory.mkdir(parents=True)
    real = install_module._device
    monkeypatch.setattr(
        install_module, "_device", lambda path: -1 if Path(path) == directory else real(path)
    )


@pytest.mark.parametrize(
    "make",
    [
        pytest.param(
            _read_only, marks=pytest.mark.skipif(_AS_ROOT, reason="permission bits do not bind root")
        ),
        pytest.param(
            _read_only_holding_a_temporary,
            marks=pytest.mark.skipif(_AS_ROOT, reason="permission bits do not bind root"),
        ),
        _on_another_file_system,
    ],
)
def test_a_directory_at_the_working_directorys_name_the_install_cannot_take_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make: Any
) -> None:
    """An empty directory that cannot be written to (mode 0o555), one of that
    mode holding a stamp's temporary copy, and an empty directory on another
    file system than the directory holding it, a mount point's: none can take
    the stamp and the Goal's files, so each is left with what it holds, and the
    Goal's directory, as staging plans it and the replay makes it, is
    `<name>-2`."""
    share, ours, plan, name = _horizon_plan(tmp_path)
    person = ours.paths.root / "calculations" / name
    try:
        make(person, monkeypatch)
        before = sorted(path.name for path in person.iterdir())
        planned = _planned_name(ours, plan)
        install_module.install(ours, ours.paths, share.origin, plan)
    finally:
        if person.is_dir():
            person.chmod(0o755)

    assert planned == f"{name}-2"
    assert _calculations(ours) == {name: before, planned: [".openphysics-target", "run.py"]}
    landed = ours.paths.root / "calculations" / planned
    assert (landed / "run.py").read_text() == "print(1)"


# --- what the staged name refused, staging refuses by name ---------------------------


_TOO_LONG_END = (
    "Move the project to a folder with a shorter path, or decline the unit that brings it, "
    "and apply again."
)
_UNDER_A_FILE_END = "Decline the unit that brings one of the two, and apply again."


def _too_long(relative: str, length: int, limit: int) -> str:
    return (
        f"{relative}: its whole path is {length} bytes, and this file system takes "
        f"at most {limit - 1}"
    )


def _predicates(monkeypatch: pytest.MonkeyPatch, predicates: str) -> None:
    """`pathlib`'s predicates as the interpreter has them, or, ``lenient``, as
    Python 3.14 has them: `is_symlink`, `is_dir`, `is_file` and `exists` answer
    false on an `OSError`, so the measure is the one refusal."""
    if predicates != "lenient":
        return
    for name in ("is_symlink", "is_dir", "is_file", "exists"):
        real = getattr(Path, name)

        def lenient(self: Path, *args: Any, _real: Any = real, **kwargs: Any) -> bool:
            try:
                return _real(self, *args, **kwargs)
            except OSError:
                return False

        monkeypatch.setattr(Path, name, lenient)


def _hand_plan(share: Share, **parts: Any) -> InstallPlan:
    return InstallPlan(
        operation="pull", origin_id=share.origin_id, checkpoint_id="c" * 64,
        plan=ReconciliationPlan(), **parts,
    )


def _refused_untouched(store: OpenPhysicsStore) -> None:
    assert store.get_sharing_install_state() is None
    assert not (store.paths.root / "write-up").exists()
    assert not any(staging_root(store.paths).iterdir())


@pytest.mark.parametrize("predicates", ["interpreter", "lenient"])
def test_a_file_whose_whole_path_reaches_the_limit_is_refused_before_the_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, predicates: str
) -> None:
    """A destination of exactly the limit, and one over it, is refused before the
    commit, in words that give both byte counts: the limit counts the byte that
    ends the path, so the system takes one byte less."""
    share, ours, plan, relatives, limit = _long_pull(
        tmp_path, lambda limit: [limit, limit + 1]
    )
    _predicates(monkeypatch, predicates)

    with pytest.raises(PreviewStaleError) as refused:
        stage_install(ours, ours.paths, share.origin, plan)

    message = str(refused.value)
    assert message.startswith("This install cannot place ")
    for relative, length in zip(relatives, (limit, limit + 1)):
        assert _too_long(relative, length, limit) in message
    assert message.endswith(_TOO_LONG_END)
    _refused_untouched(ours)


@pytest.mark.parametrize("predicates", ["interpreter", "lenient"])
def test_a_directory_root_whose_whole_path_reaches_the_limit_is_refused_before_the_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, predicates: str
) -> None:
    """A directory root written whole is measured as a file is, before anything
    stats it. A real root reaches the limit only under a project root of some
    3,800 bytes, so the plan is made by hand."""
    share = Share(tmp_path)
    ours = share.workspace("ours")
    limit = _path_limit(ours.paths.root)
    if limit is None:
        pytest.skip("the system reports no path limit")
    lengths = (limit, limit + 1)
    roots = [_long_relative(ours.paths.root, length, tail) for length, tail in zip(lengths, "rs")]
    plan = _hand_plan(share, directories=tuple(sorted(roots)))
    _predicates(monkeypatch, predicates)

    with pytest.raises(PreviewStaleError) as refused:
        stage_install(ours, ours.paths, share.origin, plan)

    message = str(refused.value)
    for root, length in zip(roots, lengths):
        assert _too_long(root, length, limit) in message
    assert message.endswith(_TOO_LONG_END)
    _refused_untouched(ours)


@pytest.mark.parametrize("predicates", ["interpreter", "lenient"])
def test_a_directory_root_one_byte_under_the_limit_is_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, predicates: str
) -> None:
    share = Share(tmp_path)
    ours = share.workspace("ours")
    limit = _path_limit(ours.paths.root)
    if limit is None:
        pytest.skip("the system reports no path limit")
    root = _long_relative(ours.paths.root, limit - 1, "r")
    _predicates(monkeypatch, predicates)

    install_module.install(ours, ours.paths, share.origin, _hand_plan(share, directories=(root,)))

    assert os.path.isdir(ours.paths.root / root)
    assert ours.get_sharing_install_state() is None


@pytest.mark.parametrize("predicates", ["interpreter", "lenient"])
@pytest.mark.parametrize("kind", ["a-file-where-names-fold", "a-directory-root"])
def test_a_path_whose_directory_is_past_the_limit_is_refused_before_the_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, predicates: str, kind: str
) -> None:
    """A path 300 bytes over the limit, so that the directory holding it is past
    the limit too, is refused before the commit as a path at the limit is: a
    file on a destination that folds case, whose placement lists each directory
    on its way, and a directory root, whose placement lists the directory
    holding it. The destination folds by `_case_insensitive`'s answer alone, so
    each listing is the system's own."""
    share = Share(tmp_path)
    ours = share.workspace("ours")
    limit = _path_limit(ours.paths.root)
    if limit is None:
        pytest.skip("the system reports no path limit")
    length = limit + 300
    relative = _long_relative(ours.paths.root, length)
    assert len(os.fsencode(ours.paths.root / PurePosixPath(relative).parent)) >= limit
    if kind == "a-file-where-names-fold":
        monkeypatch.setattr(install_module, "_case_insensitive", lambda staging: True)
        entry = FileEntry(
            family="research_file", anchor=FileAnchor(kind="project"), path=relative,
            object_hash=share.origin.write_object(b"far over"),
        )
        plan = _hand_plan(share, files=(entry,))
    else:
        plan = _hand_plan(share, directories=(relative,))
    _predicates(monkeypatch, predicates)

    with pytest.raises(PreviewStaleError) as refused:
        stage_install(ours, ours.paths, share.origin, plan)

    assert str(refused.value) == (
        f"This install cannot place {_too_long(relative, length, limit)}. {_TOO_LONG_END}"
    )
    _refused_untouched(ours)


def _linked_write_up(tmp_path: Path) -> Any:
    """Make the receiver's `write-up/` a link to a directory whose own path is
    longer than the link's."""

    def prepare(ours: OpenPhysicsStore) -> None:
        target = tmp_path / ("t" * 200) / "write-up"
        target.mkdir(parents=True)
        link = ours.paths.root / "write-up"
        if link.is_dir() and not link.is_symlink():
            link.rmdir()
        link.symlink_to(target, target_is_directory=True)
        assert len(os.fsencode(target)) > len(os.fsencode(link))

    return prepare


@pytest.mark.parametrize("at", [False, True], ids=["one-byte-under", "at-the-limit"])
@pytest.mark.parametrize("way", ["multi-byte-names", "a-linked-base"])
def test_a_destination_is_measured_in_the_bytes_of_the_path_handed_to_the_system(
    tmp_path: Path, way: str, at: bool
) -> None:
    """The measure is the bytes of the path the replay hands the system: a path
    of names of two- and three-byte characters, and a path through a base that
    is a link to a directory whose own path is longer. One byte under the limit
    installs; at the limit it is refused before the commit with its byte
    count."""
    lengths = (lambda limit: [limit]) if at else (lambda limit: [limit - 1])
    if way == "multi-byte-names":
        share, ours, plan, (relative,), limit = _long_pull(tmp_path, lengths, _multibyte_relative)
    else:
        share, ours, plan, (relative,), limit = _long_pull(
            tmp_path, lengths, prepare=_linked_write_up(tmp_path)
        )

    if at:
        with pytest.raises(PreviewStaleError) as refused:
            stage_install(ours, ours.paths, share.origin, plan)
        assert str(refused.value) == (
            f"This install cannot place {_too_long(relative, limit, limit)}. {_TOO_LONG_END}"
        )
        assert not any(staging_root(ours.paths).iterdir())
    else:
        install_module.install(ours, ours.paths, share.origin, plan)
        assert (ours.paths.root / relative).read_text(encoding="utf-8") == "a long one"
    assert ours.get_sharing_install_state() is None


@pytest.mark.parametrize("at", [False, True], ids=["one-byte-under", "at-the-limit"])
def test_a_working_directorys_file_is_measured_in_the_directory_staging_plans(
    tmp_path: Path, at: bool
) -> None:
    """A Goal's file is measured where the replay places it: in the directory
    staging plans for the Goal, `Horizon.0-2` beside a person's `Horizon.0`. One
    byte under the limit there installs; at the limit, which in `Horizon.0`
    would be two bytes under, it is refused before the commit."""
    share = Share(tmp_path)
    theirs, _, workdir = _horizon(share)
    ours = share.workspace("ours-" + "r" * 120)
    limit = _path_limit(ours.paths.root)
    if limit is None:
        pytest.skip("the system reports no path limit")
    length = limit if at else limit - 1
    top = "calculations/Horizon.0-2"
    relative = _long_relative(ours.paths.root, length, top=top)
    inner = relative[len(top) + 1:]
    (workdir / inner).parent.mkdir(parents=True)
    (workdir / inner).write_text("a long one")
    person = ours.paths.root / "calculations" / "Horizon.0"
    person.mkdir(parents=True)
    (person / "notes.txt").write_text("mine")
    preview = share.preview_pull(ours, share.push(theirs))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        preview.plan, scope=preview.scope,
    )
    assert _planned_name(ours, plan) == "Horizon.0-2"

    if at:
        with pytest.raises(PreviewStaleError) as refused:
            stage_install(ours, ours.paths, share.origin, plan)
        assert str(refused.value) == (
            f"This install cannot place {_too_long(relative, limit, limit)}. {_TOO_LONG_END}"
        )
        assert _calculations(ours) == {"Horizon.0": ["notes.txt"]}
    else:
        install_module.install(ours, ours.paths, share.origin, plan)
        assert (ours.paths.root / relative).read_text() == "a long one"
    assert ours.get_sharing_install_state() is None


def test_a_record_directory_renamed_past_the_limit_beside_an_open_round_is_refused(
    tmp_path: Path,
) -> None:
    """An incoming record directory meets a local open round of its path, five
    bytes under the limit, so the rename that keeps it apart is over the limit:
    it is refused before the commit by its renamed path, as a path at the limit
    is."""
    share = Share(tmp_path)
    ours = share.workspace("ours")
    limit = _path_limit(ours.paths.root)
    if limit is None:
        pytest.skip("the system reports no path limit")
    root = _long_relative(ours.paths.root, limit - 5, "r", top=".openphysics/record/code")
    assert len(PurePosixPath(root).name) <= 246
    (ours.paths.root / root).mkdir(parents=True)
    (ours.paths.root / root / "x").write_text("ours, still running")
    renamed = f"{root}_{'c' * 8}"

    with pytest.raises(PreviewStaleError) as refused:
        stage_install(ours, ours.paths, share.origin, _hand_plan(share, directories=(root,)))

    assert str(refused.value) == (
        f"This install cannot place {_too_long(renamed, limit + 4, limit)}. {_TOO_LONG_END}"
    )
    assert ours.get_sharing_install_state() is None
    assert (ours.paths.root / root / "x").read_text() == "ours, still running"


def test_a_file_where_another_paths_directory_folds_onto_it_is_refused_before_the_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a destination that folds case, a file `NOTES` and a directory root
    `Notes/e` are one path and one below it: refused before the commit, naming
    both."""
    share = Share(tmp_path)
    ours = share.workspace("ours")
    _folding_destination(monkeypatch)
    entry = FileEntry(
        family="research_file", anchor=FileAnchor(kind="project"), path="write-up/NOTES",
        object_hash=share.origin.write_object(b"notes"),
    )
    plan = _hand_plan(share, files=(entry,), directories=("write-up/Notes/e",))

    with pytest.raises(PreviewStaleError) as refused:
        stage_install(ours, ours.paths, share.origin, plan)

    assert str(refused.value) == (
        "This install cannot place write-up/Notes/e: this install also writes a file at "
        f"write-up/NOTES, where this path needs a directory. {_UNDER_A_FILE_END}"
    )
    _refused_untouched(ours)


@pytest.mark.parametrize(
    ("files", "directories", "below"),
    [
        (("write-up/a", "write-up/a/b"), (), "write-up/a/b"),
        (("write-up/a/b", "write-up/a"), (), "write-up/a/b"),
        (("write-up/a",), ("write-up/a/d",), "write-up/a/d"),
    ],
)
def test_a_path_below_a_file_the_plan_writes_is_refused_before_the_commit(
    tmp_path: Path, files: tuple[str, ...], directories: tuple[str, ...], below: str
) -> None:
    """A plan that writes a file at a path and a file or a directory root below
    it is refused before the commit, naming both."""
    share = Share(tmp_path)
    ours = share.workspace("ours")
    entries = tuple(
        FileEntry(
            family="research_file", anchor=FileAnchor(kind="project"), path=path,
            object_hash=share.origin.write_object(path.encode("utf-8")),
        )
        for path in files
    )
    plan = _hand_plan(share, files=entries, directories=directories)

    with pytest.raises(PreviewStaleError) as refused:
        stage_install(ours, ours.paths, share.origin, plan)

    message = str(refused.value)
    assert message == (
        f"This install cannot place {below}: this install also writes a file at "
        f"write-up/a, where this path needs a directory. {_UNDER_A_FILE_END}"
    )
    _refused_untouched(ours)


def _windows_path_error(winerror: int | None, filename: Path, filename2: Path | None = None) -> OSError:
    """What Python raises on Windows for a path it cannot name: `os.replace`'s
    error names the source and then the destination, `os.mkdir`'s the
    directory."""
    if filename2 is None:
        exc = FileNotFoundError(errno.ENOENT, "The system cannot find the path specified", str(filename))
    else:
        exc = FileNotFoundError(
            errno.ENOENT, "The system cannot find the path specified", str(filename), None,
            str(filename2),
        )
    if winerror is not None:
        exc.winerror = winerror  # type: ignore[attr-defined]
    return exc


_LONG_NAME = "write-up/" + "n" * 200 + ".tex"


def _long_name_install(tmp_path: Path) -> tuple[OpenPhysicsStore, str]:
    """A committed install placing `write-up/short.tex` and a file whose
    destination is 248 characters or more in a directory that is shorter."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    node(theirs, "A", "a", goal(theirs, "G"))
    write(theirs, "write-up/short.tex", "short")
    write(theirs, _LONG_NAME, "long")
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, share.push(theirs))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        preview.plan, scope=preview.scope,
    )
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    destination = ours.paths.root / _LONG_NAME
    assert len(str(destination)) >= 248 > len(str(destination.parent))
    staged = staging_directory(ours.paths, install_id) / install_module.FILES_DIRNAME / "0"
    assert len(str(staged)) < 248
    return ours, install_id


def _windows_replace(monkeypatch: pytest.MonkeyPatch, winerror: int | None, name: str) -> None:
    """The replay's move of the file ``name`` fails as `os.replace` fails on Windows."""
    real = install_module.os.replace

    def replace(source: Any, destination: Any, *args: Any, **kwargs: Any) -> None:
        if Path(destination).name == name:
            raise _windows_path_error(winerror, Path(source), Path(destination))
        real(source, destination, *args, **kwargs)

    monkeypatch.setattr(install_module.os, "replace", replace)


@pytest.mark.parametrize("winerror", [206, 3])
def test_a_placement_windows_cannot_name_is_a_named_refusal_that_clears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, winerror: int
) -> None:
    """A `FileNotFoundError` of `winerror` 206, or of 3 for a destination of 248
    characters or more while the project's root stands, is lasting: the step is
    marked done with its refusal, the marker clears, the rest lands, and the
    install raises `InstallIncompleteError` naming the path with a reason that
    says what is wrong."""
    ours, install_id = _long_name_install(tmp_path)
    _windows_replace(monkeypatch, winerror, PurePosixPath(_LONG_NAME).name)

    with pytest.raises(InstallIncompleteError) as refused:
        finish_install(ours, ours.paths, install_id)

    assert f"{_LONG_NAME}: its path is longer than this machine takes" in str(refused.value)
    assert ours.get_sharing_install_state() is None
    assert (ours.paths.root / "write-up/short.tex").read_text() == "short"
    assert not (ours.paths.root / _LONG_NAME).exists()


@pytest.mark.parametrize("winerror", [3, None])
def test_a_short_path_not_found_in_finishing_is_left_to_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, winerror: int | None
) -> None:
    """A `winerror` 3 for a destination under 248 characters, a drive or a
    parent that went away, and a `FileNotFoundError` with no `winerror`, are no
    lasting reason: the marker stays `finishing`, and recovery places the file."""
    ours, install_id = _long_name_install(tmp_path)
    assert len(str(ours.paths.root / "write-up/short.tex")) < 248
    _windows_replace(monkeypatch, winerror, "short.tex")

    with pytest.raises(FileNotFoundError):
        finish_install(ours, ours.paths, install_id)
    monkeypatch.undo()

    with ours._schema_bootstrap():
        assert ours.get_sharing_install_state()["phase"] == "finishing"
    recover_install(ours, ours.paths)
    assert (ours.paths.root / "write-up/short.tex").read_text() == "short"
    assert (ours.paths.root / _LONG_NAME).read_text() == "long"
    assert ours.get_sharing_install_state() is None


def test_a_windows_path_error_is_lasting_by_the_length_of_the_path_it_names(
    tmp_path: Path,
) -> None:
    """Without the project's root, `winerror` 206 alone is lasting. A `winerror`
    3 is lasting where the root stands and the path the system refused is 248
    characters or more: the error's second name where it carries two, the
    destination of an `os.replace` whose first is the staged source, and its
    one name otherwise. It is left to a retry where the root is gone, and is
    not this rule's where the error names no path."""

    def path_of(length: int) -> Path:
        path = tmp_path / ("n" * (length - len(str(tmp_path)) - 1))
        assert len(str(path)) == length
        return path

    source = tmp_path / "files" / "0"
    long, at, under = path_of(260), path_of(248), path_of(247)
    assert install_module._lasting(_windows_path_error(206, source, long))
    assert not install_module._lasting(_windows_path_error(3, source, long))
    assert install_module._lasting(_windows_path_error(3, source, at), tmp_path)
    assert not install_module._lasting(_windows_path_error(3, source, under), tmp_path)
    assert not install_module._lasting(
        _windows_path_error(3, long, tmp_path / "short.tex"), tmp_path
    )
    assert install_module._lasting(_windows_path_error(3, at), tmp_path)
    assert not install_module._lasting(_windows_path_error(3, tmp_path / "sub"), tmp_path)
    assert not install_module._lasting(_windows_path_error(3, source, long), tmp_path / "gone")
    assert not install_module._lasting(_windows_path_error(None, source, long), tmp_path)
    nameless = FileNotFoundError(errno.ENOENT, "The system cannot find the path specified")
    nameless.winerror = 3  # type: ignore[attr-defined]
    assert not install_module._lasting(nameless, tmp_path)


def _committed_install(share: Share, files: dict[str, str]) -> tuple[OpenPhysicsStore, str]:
    """A committed install of a Pull bringing ``files``."""
    theirs = share.workspace("theirs")
    node(theirs, "A", "a", goal(theirs, "G"))
    for relative, body in files.items():
        write(theirs, relative, body)
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, share.push(theirs))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        preview.plan, scope=preview.scope,
    )
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    return ours, install_id


def _left_to_recovery(
    ours: OpenPhysicsStore, install_id: str, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]
) -> None:
    """The replay raises the failure and leaves the marker in `finishing`; once
    the failure is gone, recovery places every file."""
    with pytest.raises(FileNotFoundError):
        finish_install(ours, ours.paths, install_id)
    monkeypatch.undo()

    with ours._schema_bootstrap():
        assert ours.get_sharing_install_state()["phase"] == "finishing"
    recover_install(ours, ours.paths)
    for relative, body in files.items():
        assert (ours.paths.root / relative).read_text() == body
    assert ours.get_sharing_install_state() is None


def test_a_short_destination_staged_under_a_long_path_not_found_is_left_to_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under a project root long enough that the staged file's path is 248
    characters or more, a `winerror` 3 for a destination under 248 is read from
    the destination, the error's second name: the marker stays `finishing`."""
    room = 200 - len(str(tmp_path)) - len("/ours") - 1
    share = Share(tmp_path / ("w" * max(room, 1)))
    files = {"write-up/short.tex": "short"}
    ours, install_id = _committed_install(share, files)
    staging = staging_directory(ours.paths, install_id)
    steps, _ = install_module._read_journal(staging / install_module.JOURNAL_NAME)
    (staged,) = (
        staging / step["from"] for step in steps
        if step["op"] == "move" and step["path"] == "write-up/short.tex"
    )
    assert len(str(staged)) >= 248 > len(str(ours.paths.root / "write-up/short.tex"))
    _windows_replace(monkeypatch, 3, "short.tex")

    _left_to_recovery(ours, install_id, monkeypatch, files)


def test_the_making_of_a_short_directory_on_the_way_to_a_long_file_is_left_to_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `winerror` 3 from the making of a directory under 248 characters on the
    way to a file of 248 or more names that directory, the path the system
    refused: the marker stays `finishing`."""
    long_file = "write-up/sub/" + "n" * 240 + ".tex"
    files = {long_file: "long"}
    ours, install_id = _committed_install(Share(tmp_path), files)
    directory = ours.paths.root / "write-up/sub"
    assert len(str(ours.paths.root / long_file)) >= 248 > len(str(directory))
    assert not directory.exists()
    real_mkdir = Path.mkdir

    def mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        if self == directory:
            raise _windows_path_error(3, self)
        real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)

    _left_to_recovery(ours, install_id, monkeypatch, files)


def test_the_making_of_a_working_directory_windows_cannot_name_is_a_named_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first move into a Goal's working directory makes it; where its own
    path is 248 characters or more and that `mkdir` fails with `winerror` 3, the
    step is marked done with its refusal, which names that directory, and the
    marker clears."""
    room = 248 + 8 - len(str(tmp_path)) - len("/ours/calculations/Horizon.0") - 1
    share = Share(tmp_path / ("w" * max(room, 1)))
    theirs, _, _ = _horizon(share)
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, share.push(theirs))
    plan = build_install_plan(
        "pull", share.origin_id, preview.materializations[preview.checkpoint_id],
        preview.plan, scope=preview.scope,
    )
    workdir = ours.paths.root / "calculations" / _planned_name(ours, plan)
    assert len(str(workdir)) >= 248
    install_id = stage_install(ours, ours.paths, share.origin, plan)
    commit_install(ours, ours.paths, install_id)
    real_mkdir = Path.mkdir

    def mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        if self == workdir:
            raise _windows_path_error(3, self)
        real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)

    with pytest.raises(InstallIncompleteError) as refused:
        finish_install(ours, ours.paths, install_id)

    relative = workdir.relative_to(ours.paths.root).as_posix()
    assert f"{relative}: its path is longer than this machine takes" in str(refused.value)
    assert ours.get_sharing_install_state() is None
    assert not workdir.exists()


def test_batch_release_records_follow_each_installed_dependency_statement(tmp_path: Path) -> None:
    share = Share(tmp_path)
    sender, receiver = share.workspace("sender"), share.workspace("receiver")
    g = goal(sender, "G")
    for label, dependencies in (
        ("T", []), ("ALT", []), ("LOCAL", ["T"]),
        ("S1", ["T"]), ("D1", ["S1"]), ("S2", ["T"]), ("D2", ["S2"]),
    ):
        node(sender, label, label, g, dependencies=dependencies)
    sender.flag_node(label="T", reason="standing", actor="human")
    share.move_base(receiver, share.push(sender))
    receiver.store_node(label="S2", dependencies=["LOCAL"], actor="human", may_update=True)
    result = sender.store_nodes_batch(
        [{"label": label, "dependencies": ["ALT"], "may_update": True} for label in ("S1", "S2")],
        actor="human",
    )
    assert not result.failed and not result.skipped
    sender_rows = [
        row for row in sender.get_change_log(operations=["unflag_cascade"])
        if json.loads(row.new_value)["cause"] == "dependency"
    ]
    assert {row.node_label_snapshot for row in sender_rows} == {"S1", "S2"}
    share.pull(receiver, share.push(sender))
    assert receiver.get_node("D1").node.flagged is False
    assert receiver.get_node("D2").node.flag_inherited_from == "T"
    received = receiver.get_change_log(operations=["unflag_cascade"])
    assert [row.node_label_snapshot for row in received] == ["S1"]
