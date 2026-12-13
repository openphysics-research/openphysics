"""Pull and Move Base as the routes call them (sharing.md §`operations.py`, §"Preview validity").

Every scenario runs through workspaces sharing one origin folder: a Push
through `publish.py`, and a preview built and applied through `operations.py`.
"""

from __future__ import annotations

import json
import lzma
import shutil
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import (
    CheckpointIncompleteError,
    DatabaseModifiedError,
    ValidationError,
)
from openphysics.project import ProjectPaths
from openphysics.sharing import bookkeeping, discovery, operations
from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.types import FileAnchor
from openphysics.store import OpenPhysicsStore

from install_lab import Share, edges, node_rows, verify
from sharing_lab import goal, node, record_directory, uid, write


def _pair(tmp_path: Path, **share_options):
    """Two collaborators on one Goal: `theirs` published P, `ours` pulled it."""
    share = Share(tmp_path, **share_options)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "X", "x0", g)
    node(theirs, "Y", "y0", g)
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    return share, theirs, ours, g, first


# --- the no-op and Revisit --------------------------------------------------


def test_an_ordinary_repeat_pull_is_a_noop_that_writes_nothing(tmp_path: Path) -> None:
    share, _, ours, _, first = _pair(tmp_path)
    draft = share.draft(ours)
    revisions = ours.get_project_state_revision_snapshot()

    preview = share.preview_pull(ours, first)

    assert preview.noop and preview.plan is None
    assert operations.apply_preview(ours, ours.paths, preview) is None
    assert share.draft(ours) == draft
    assert ours.get_project_state_revision_snapshot() == revisions


def test_a_revisit_reopens_a_covered_checkpoint(tmp_path: Path) -> None:
    share, _, ours, _, first = _pair(tmp_path)

    preview = share.pull(ours, first, revisit=True)

    assert not preview.noop
    (row,) = share.draft(ours).pending_sources
    assert row.source_checkpoint == first and row.revisit


def test_an_unknown_trust_policy_is_refused_before_any_checkpoint_is_read(
    tmp_path: Path,
) -> None:
    """The checkpoint named does not exist: the refusal is the policy's."""
    share, _, ours, _, _ = _pair(tmp_path)
    for preview in (share.preview_pull, share.preview_move_base):
        with pytest.raises(ValidationError, match="unknown trust policy"):
            preview(ours, "f" * 64, policy="highest")
        with pytest.raises(ValidationError, match="prefer_source"):
            preview(ours, "f" * 64, prefer_source="f" * 64)


# --- preview validity -------------------------------------------------------


def test_a_changed_local_input_refreshes_the_proposal_reusing_matching_choices(
    tmp_path: Path,
) -> None:
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    node(theirs, "Y", "y theirs", g, update=True)
    second = share.push(theirs)
    node(ours, "X", "x ours", g, update=True)
    node(ours, "Y", "y ours", g, update=True)
    preview = share.preview_pull(ours, second)
    x_choice, y_choice = f"unit:node:{uid(ours, 'X')}", f"unit:node:{uid(ours, 'Y')}"
    assert set(preview.plan.unresolved) == {x_choice, y_choice}

    node(ours, "Y", "y ours, again", g, update=True)
    refreshed = operations.apply_preview(
        ours, ours.paths, preview, {x_choice: "workspace", y_choice: "workspace"}
    )

    assert refreshed is not None
    assert refreshed.preview_id != preview.preview_id
    assert dict(refreshed.choices) == {x_choice: "workspace"}
    assert refreshed.plan.unresolved == (y_choice,)
    assert node_rows(ours)["X"]["content"] == "x ours"
    assert len(share.draft(ours).pending_sources) == 1

    assert operations.apply_preview(
        ours, ours.paths, refreshed, {y_choice: refreshed.plan.sources[0]}
    ) is None
    rows = node_rows(ours)
    assert (rows["X"]["content"], rows["Y"]["content"]) == ("x ours", "y theirs")


def test_a_kept_label_answer_a_later_write_took_is_dropped_by_the_refresh(
    tmp_path: Path,
) -> None:
    """§ Preview validity: a refresh returns the refreshed preview. A label
    answer whose name a local write has taken since would be refused; the
    refresh drops it and offers its choice again rather than raising, on the
    first apply and on a retry."""
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "ENTROPY", "S = A/4 + c", g)
    pulled = share.push(theirs)
    node(ours, "ENTROPY", "S = A/4", g)
    preview = share.preview_pull(ours, pulled)
    (label,) = [key for key in preview.plan.choices if key.startswith("label:")]
    resolved = operations.resolve_preview(ours, ours.paths, preview, {label: "ENTROPY_CORRECTED"})
    assert resolved.plan.unresolved == ()
    node(ours, "ENTROPY_CORRECTED", "unrelated", g)

    for _ in range(2):
        refreshed = operations.apply_preview(ours, ours.paths, resolved)
        assert refreshed is not None and refreshed.notice == operations.MOVED_NOTICE
        assert refreshed.choices == {}
        assert refreshed.plan.choices[label].selected == "suffix"

    assert operations.apply_preview(ours, ours.paths, refreshed) is None
    assert {"ENTROPY", "ENTROPY_CORRECTED"} < set(node_rows(ours))


def _displaced(tmp_path: Path):
    """Bob kept both of Ada's A beside his own and published S: S's copy of
    Ada's A continues Ada's A, so Bob's own A, standing at A's identity, is
    displaced in Ada's Pull of S and takes a fresh uid (design § 11). Ada's
    preview of S, answered with Bob's A under the label `A_THEIRS`."""
    share = Share(tmp_path)
    ada, bob = share.workspace("ada"), share.workspace("bob")
    g = goal(ada, "G")
    a = node(ada, "A", "A0", g)
    node(ada, "B", "B0", g, dependencies=["A"])
    share.pull(bob, share.push(ada))
    node(ada, "A", "A1", g, update=True)
    yours = share.push(ada)
    node(bob, "A", "A2", g, update=True)
    share.push(bob)
    share.pull(bob, yours, {f"unit:node:{a}": "keep_both"})
    preview = share.preview_pull(ada, share.push(bob))
    side = preview.plan.sources[0]
    (addition,) = [key for key in preview.plan.choices if key.startswith("unit:node:")]
    (label,) = [key for key in preview.plan.choices if key.startswith("label:node:")]
    assert "@" in addition and "@" in label
    answers = {addition: side, label: "A_THEIRS"}
    resolved = operations.resolve_preview(ada, ada.paths, preview, answers)
    assert resolved.plan.unresolved == ()
    return share, ada, g, resolved, answers, addition, label


def test_answers_about_a_displaced_unit_survive_a_refresh(tmp_path: Path) -> None:
    """§ Preview validity: a refresh reuses every answer whose choice's inputs
    still match. The displaced unit's uid is minted anew by every plan, but its
    choices are named, and their inputs read, under the identity it
    displaced, so an unrelated write keeps both answers and the refresh
    installs them."""
    share, ada, g, resolved, answers, _, _ = _displaced(tmp_path)
    node(ada, "U", "unrelated", g)

    refreshed = operations.refresh_preview(ada, ada.paths, resolved)

    assert refreshed.choices == answers
    assert refreshed.plan.unresolved == ()
    assert operations.apply_preview(ada, ada.paths, refreshed) is None
    assert node_rows(ada)["A_THEIRS"]["content"] == "A2"


def test_a_refresh_keeps_one_answer_and_drops_the_one_it_refuses(tmp_path: Path) -> None:
    """Two answers carried into one refresh, the label one refused once a local
    write took its name: the addition is kept, the label answer dropped and its
    choice offered again with the suffix selected."""
    share, ada, g, resolved, answers, addition, label = _displaced(tmp_path)
    node(ada, "A_THEIRS", "taken here", g)

    refreshed = operations.refresh_preview(ada, ada.paths, resolved)

    assert refreshed.choices == {addition: answers[addition]}
    assert refreshed.plan.choices[label].selected == "suffix"
    assert operations.apply_preview(ada, ada.paths, refreshed) is None
    contents = {row["content"]: name for name, row in node_rows(ada).items()}
    assert contents["taken here"] == "A_THEIRS"
    assert contents["A2"].startswith("A_") and contents["A2"] != "A_THEIRS"


@pytest.mark.parametrize("changed_during_resolution", [False, True])
def test_resolve_explains_a_refresh_that_withdraws_changed_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed_during_resolution: bool
) -> None:
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    second = share.push(theirs)
    node(ours, "X", "x ours", g, update=True)
    preview = share.preview_pull(ours, second)
    choice = f"unit:node:{uid(ours, 'X')}"

    def change_input() -> None:
        node(ours, "X", "x changed", g, update=True)

    if changed_during_resolution:
        original = operations._inputs

        def moving_inputs(*args, **kwargs):
            inputs = original(*args, **kwargs)
            change_input()
            return inputs

        monkeypatch.setattr(operations, "_inputs", moving_inputs)
    else:
        change_input()

    refreshed = operations.resolve_preview(
        ours, ours.paths, preview, {choice: "workspace"}
    )

    assert refreshed.notice == operations.MOVED_NOTICE
    assert refreshed.preview_id != preview.preview_id
    assert choice not in refreshed.choices
    assert choice in refreshed.plan.unresolved
    assert node_rows(ours)["X"]["content"] == "x changed"


def test_an_agent_turn_boundary_does_not_refresh_the_proposal(tmp_path: Path) -> None:
    """Liveness, the serve cursor and an inbox dismissal move activity keys only."""
    share, theirs, ours, g, _ = _pair(tmp_path)
    ours.mark_turn_running(session_id="main-1")
    ours.mark_turn_idle(session_id="main-1")
    node(theirs, "X", "x theirs", g, update=True)
    preview = share.preview_pull(ours, share.push(theirs))

    ours.mark_turn_running(session_id="main-1")
    ours.write_serve_cursor("main-1", revisions={"graph": 1}, settings={})
    ours.mark_turn_idle(session_id="main-1")
    ours.ack_attention_item("item-1")

    assert operations.apply_preview(ours, ours.paths, preview) is None
    assert node_rows(ours)["X"]["content"] == "x theirs"


def test_a_new_session_row_moves_the_signature(tmp_path: Path) -> None:
    """A session row is an `attribution_session` unit, so its insert bumps `sessions`."""
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    preview = share.preview_pull(ours, share.push(theirs))

    ours.mark_turn_running(session_id="main-new")

    refreshed = operations.apply_preview(ours, ours.paths, preview)
    assert refreshed is not None
    assert refreshed.signature != preview.signature
    assert node_rows(ours)["X"]["content"] == "x0"


def test_a_changed_draft_refreshes_the_proposal(tmp_path: Path) -> None:
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    second = share.push(theirs)
    stale = share.preview_pull(ours, second)
    share.pull(ours, second)

    refreshed = operations.apply_preview(ours, ours.paths, stale)

    assert refreshed is not None and refreshed.noop


def test_a_plan_with_an_unresolved_choice_answers_the_preview_to_apply_next(
    tmp_path: Path,
) -> None:
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    node(ours, "X", "x ours", g, update=True)
    preview = share.preview_pull(ours, share.push(theirs))
    (open_choice,) = preview.plan.unresolved
    draft = share.draft(ours)

    answered = operations.apply_preview(ours, ours.paths, preview)

    assert answered is not None and answered.preview_id != preview.preview_id
    assert answered.plan.unresolved == (open_choice,) and open_choice in answered.notice
    assert ours.get_sharing_install_state() is None
    assert share.draft(ours) == draft
    assert node_rows(ours)["X"]["content"] == "x ours"


def test_a_choice_an_answer_raises_is_shown_and_answered_on_the_next_apply(
    tmp_path: Path,
) -> None:
    """Keeping both of X brings a copy depending on N, which the first answers
    declined: the copy's support choice, named for the copy's source identity
    and side, has no default, so the answered preview shows it with its options
    and the next apply answers it, with the copy's label. The workspace's X
    takes the incoming dependency by its relationship's default, so it asks for
    N too until the copy's answer brings N in."""
    share, theirs, ours, g, _ = _pair(tmp_path)
    x = uid(ours, "X")
    n = node(theirs, "N", "n0", g)
    node(theirs, "X", "x theirs", g, dependencies=["N"], update=True)
    node(ours, "X", "x ours", g, update=True)
    preview = share.preview_pull(ours, share.push(theirs))
    side = preview.plan.sources[0]

    answered = operations.apply_preview(
        ours, ours.paths, preview, {f"unit:node:{x}": "keep_both", f"unit:node:{n}": "workspace"}
    )

    assert answered is not None
    support = f"support:node:{x}@{side}:node:{n}"
    label = f"label:node:{x}@{side}"
    assert set(answered.plan.unresolved) == {support, f"support:node:{x}:node:{n}"}
    assert answered.plan.choices[support].options == ("include", "exclude")
    assert label in answered.plan.choices
    assert set(node_rows(ours)) == {"X", "Y"}

    assert operations.apply_preview(
        ours, ours.paths, answered, {support: "include", label: "X_theirs"}
    ) is None
    rows = node_rows(ours)
    assert rows["X"]["content"] == "x ours" and rows["X_THEIRS"]["content"] == "x theirs"
    assert {("X_THEIRS", "N"), ("X", "N")} <= edges(ours)


def _deepening(tmp_path: Path):
    """A Pull whose one open choice, once answered `include`, raises another.

    `ours` pulled M0 and M1 (M1 on M0), then deleted both; `theirs` added D on
    M1. Pulling D asks for M1, and bringing M1 asks for M0: the second support
    choice exists only once the first is answered.
    """
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    m0 = node(theirs, "M0", "m0", g)
    m1 = node(theirs, "M1", "m1", g, dependencies=["M0"])
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    ours.delete_node(label="M1", actor="human")
    ours.delete_node(label="M0", actor="human")
    d = node(theirs, "D", "d0", g, dependencies=["M1"])
    preview = share.preview_pull(ours, share.push(theirs))
    return ours, g, preview, f"support:node:{d}:node:{m1}", f"support:node:{m1}:node:{m0}"


def test_a_refresh_keeps_an_answer_to_a_choice_only_a_kept_answer_raises(
    tmp_path: Path,
) -> None:
    """F2's S5: the answer to the deeper support choice is given against the
    preview that the first answer raised it in; a refresh keeps the first answer,
    which raises the deeper choice again with the same inputs, so it keeps the
    deeper answer too and nothing is left open."""
    ours, g, preview, outer, inner = _deepening(tmp_path)
    assert preview.plan.unresolved == (outer,)
    answered = operations.apply_preview(ours, ours.paths, preview, {outer: "include"})
    assert answered is not None and answered.plan.unresolved == (inner,)

    node(ours, "Z", "z0", g)  # an unrelated edit moves the signature
    refreshed = operations.apply_preview(ours, ours.paths, answered, {inner: "include"})

    assert refreshed is not None and refreshed.signature != answered.signature
    assert dict(refreshed.choices) == {outer: "include", inner: "include"}
    assert refreshed.plan.unresolved == ()
    assert {outer, inner} <= set(refreshed.inputs)
    assert operations.apply_preview(ours, ours.paths, refreshed) is None
    assert {"D", "M0", "M1"} <= set(node_rows(ours))


def test_a_refreshed_preview_keeps_a_raised_choices_answer_through_the_next_refresh(
    tmp_path: Path,
) -> None:
    """The refreshed preview records the inputs of every choice its resolved
    plan holds, so a second refresh keeps the deeper answer again."""
    ours, g, preview, outer, inner = _deepening(tmp_path)
    answered = operations.apply_preview(ours, ours.paths, preview, {outer: "include"})
    node(ours, "Z", "z0", g)
    refreshed = operations.apply_preview(ours, ours.paths, answered, {inner: "include"})
    assert refreshed is not None

    node(ours, "Z", "z1", g, update=True)
    again = operations.apply_preview(ours, ours.paths, refreshed)

    assert again is not None and again.preview_id != refreshed.preview_id
    assert dict(again.choices) == {outer: "include", inner: "include"}
    assert again.plan.unresolved == ()


def test_an_answer_that_settles_its_own_choice_leaves_the_answered_preview_applicable(
    tmp_path: Path,
) -> None:
    """Excluding X, which needs the declined N, settles the support choice that
    asked, which stays offered with the answer selected; the preview answered
    so, with Y still open, installs once Y is answered: applying it with the
    remaining answers installs it."""
    share, theirs, ours, g, _ = _pair(tmp_path)
    x, y = uid(ours, "X"), uid(ours, "Y")
    n = node(theirs, "N", "n0", g)
    node(theirs, "X", "x theirs", g, dependencies=["N"], update=True)
    node(theirs, "Y", "y theirs", g, update=True)
    node(ours, "X", "x ours", g, update=True)
    node(ours, "Y", "y ours", g, update=True)
    preview = share.preview_pull(ours, share.push(theirs))
    side = preview.plan.sources[0]
    first = operations.apply_preview(
        ours, ours.paths, preview, {f"unit:node:{x}": side, f"unit:node:{n}": "workspace"}
    )
    support = f"support:node:{x}:node:{n}"
    assert first is not None and set(first.plan.unresolved) == {support, f"unit:node:{y}"}

    second = operations.apply_preview(ours, ours.paths, first, {support: "exclude"})

    assert second is not None and second.plan.unresolved == (f"unit:node:{y}",)
    assert second.plan.choices[support].selected == "exclude"
    assert operations.apply_preview(
        ours, ours.paths, second, {f"unit:node:{y}": "workspace"}
    ) is None
    contents = {label: row["content"] for label, row in node_rows(ours).items()}
    assert contents == {"X": "x ours", "Y": "y ours"}


# --- Move Base ----------------------------------------------------------------


def test_a_clean_move_base_adopts_the_target(tmp_path: Path) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "A", "a", g)
    target = share.push(theirs)
    ours = share.workspace("ours")

    preview = share.move_base(ours, target)

    assert preview.plan.choices == {}
    assert node_rows(ours)["A"]["content"] == "a"
    draft = share.draft(ours)
    assert draft.base_checkpoint == target and draft.pending_sources == ()


def test_a_move_base_rewrites_pending_boundaries_and_merges_identity_events(
    tmp_path: Path,
) -> None:
    """Ruling R11: the carried boundaries are rewritten to their current results,
    the substitution a Pull recorded stays, and the old base's `units` row names
    the carried units its manifest supplied. Ruling R28: the keep-both the Pull
    decided, and the change event installed against the kept copy, are settled
    and not offered again."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g1, g2 = goal(theirs, "G1"), goal(theirs, "G2")
    node(theirs, "A", "a0", g1)
    node(theirs, "Z", "z0", g2)
    old_base = share.push(theirs)
    ours = share.workspace("ours")
    share.move_base(ours, old_base)

    node(theirs, "A", "a1", g1, update=True)
    pulled = share.push(theirs)
    node(ours, "A", "a2", g1, update=True)
    preview = share.preview_pull(ours, pulled)
    assert operations.apply_preview(
        ours, ours.paths, preview, {choice: "keep_both" for choice in preview.plan.unresolved}
    ) is None
    (substitution,) = [
        event for row in share.draft(ours).pending_sources for unit in row.units for event in unit.events
    ]

    node(theirs, "Z", "z1", g2, update=True)
    target = share.push(theirs)
    preview = share.preview_move_base(ours, target)
    assert preview.plan.unresolved == ()
    assert operations.apply_preview(ours, ours.paths, preview) is None

    draft = share.draft(ours)
    assert draft.base_checkpoint == target
    rows = {row.source_checkpoint: row for row in draft.pending_sources}
    assert rows[pulled].kind == "full"
    assert [event for unit in rows[pulled].units for event in unit.events] == [substitution]
    assert rows[old_base].kind == "units"
    assert [unit.unit.unit_id for unit in rows[old_base].units] == [g1]
    contents = {label: row["content"] for label, row in node_rows(ours).items()}
    assert contents["A"] == "a2" and contents["Z"] == "z1"
    assert sorted(contents.values()) == ["a1", "a2", "z1"]


def _pulled_with_decisions(tmp_path: Path):
    """`ours` pulled Q, rejecting its new Goal H and keeping Z, which Q removed.

    Design section 10, item 4: the workspace still equals its base P, Z
    flagged aside, while its draft carries the pending decisions about Q.
    """
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "A", "a0", g)
    z = node(theirs, "Z", "z0", g)
    base = share.push(theirs)
    ours = share.workspace("ours")
    share.move_base(ours, base)
    h = goal(theirs, "H")
    c = node(theirs, "C", "c0", h)
    theirs.delete_node(label="Z", actor="human")
    pulled = share.push(theirs)
    preview = share.preview_pull(ours, pulled)
    answers = {
        f"removal:node:{z}": "kept_flagged",
        f"unit:goal:{h}": "workspace",
        f"unit:node:{c}": "workspace",
    }
    assert set(preview.plan.unresolved) <= set(answers)
    assert operations.apply_preview(ours, ours.paths, preview, answers) is None
    (row,) = share.draft(ours).pending_sources
    assert {(unit.unit.unit_id, unit.disposition) for unit in row.units} == {
        (g, "retained"),
        (h, "rejected"),
    }
    return share, theirs, ours, g, h, c, base, pulled


def test_a_move_base_keeps_the_decisions_a_pending_pull_recorded(tmp_path: Path) -> None:
    """Ruling R28 and design section 10, item 4: moving onto the pulled checkpoint
    writes nothing and offers nothing — the rejected Goal stays out and the node
    kept against Q's removal stays — rather than adopting the target's copy of
    the rejected Goal and offering the removal again."""
    share, _theirs, ours, g, h, _c, base, pulled = _pulled_with_decisions(tmp_path)

    preview = share.preview_move_base(ours, pulled)

    assert preview.plan.unresolved == ()
    assert preview.plan.writes == {}
    assert preview.plan.deletions == ()
    assert operations.apply_preview(ours, ours.paths, preview) is None
    assert set(node_rows(ours)) == {"A", "Z"}
    draft = share.draft(ours)
    assert draft.base_checkpoint == pulled
    rows = {row.source_checkpoint: row for row in draft.pending_sources}
    assert {source: row.kind for source, row in rows.items()} == {pulled: "full", base: "units"}
    assert {(unit.unit.unit_id, unit.disposition) for unit in rows[pulled].units} == {
        (g, "retained"),
        (h, "rejected"),
    }


def test_a_move_base_offers_a_later_change_to_rejected_material(tmp_path: Path) -> None:
    """A change the target made to the rejected Goal since the pulled checkpoint
    is new work: offered, as a Pull of the target offers it, not written."""
    share, theirs, ours, _g, h, c, _base, _pulled = _pulled_with_decisions(tmp_path)
    node(theirs, "C", "c1", h, update=True)
    target = share.push(theirs)

    preview = share.preview_move_base(ours, target)

    assert preview.plan.unresolved == (f"unit:node:{c}",)
    assert f"goal:{h}" not in preview.plan.writes
    assert operations.apply_preview(
        ours, ours.paths, preview, {f"unit:node:{c}": "workspace"}
    ) is None
    assert set(node_rows(ours)) == {"A", "Z"}


def _based(tmp_path: Path):
    """`ours` moved its base onto `theirs`' P: X, Y and D in Goal G."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    for label in ("X", "Y", "D"):
        node(theirs, label, f"{label.lower()}0", g)
    base = share.push(theirs)
    ours = share.workspace("ours")
    share.move_base(ours, base)
    return share, theirs, ours, g, base


def _status_and_state(store, label: str, goal_id: str) -> tuple[str, str]:
    with store.read_transaction() as conn:
        status = conn.execute("SELECT status FROM nodes WHERE label = ?", (label,)).fetchone()[0]
        state = conn.execute("SELECT state FROM targets WHERE id = ?", (goal_id,)).fetchone()[0]
    return str(status), str(state)


def test_a_move_base_keeps_the_lock_and_the_state_a_pending_pull_kept(tmp_path: Path) -> None:
    """Ruling R20 read with R28: a lock and a Goal state the pending Pull of Q
    kept against Q's are compared with Q, the state the Pull decided on, not
    with the base, so moving onto Q keeps both as the Pull left them; the
    target's lock is offered, the workspace's selected."""
    share, theirs, ours, g, _base = _based(tmp_path)
    for store in (theirs, ours):
        verify(store, "Y")
    theirs.lock_node(label="Y")
    # The workflow transition that moves a Goal's state, stood in for directly.
    with theirs._write_transaction() as connection:
        connection.execute("UPDATE targets SET state = 'blocked' WHERE id = ?", (g,))
    pulled = share.push(theirs)
    y = uid(ours, "Y")
    before = _status_and_state(ours, "Y", g)
    preview = share.preview_pull(ours, pulled)
    assert preview.plan.choices[f"lock:{y}"].selected == "workspace"
    assert preview.plan.choices[f"non_ordered:goal:{g}"].selected == "workspace"
    assert operations.apply_preview(ours, ours.paths, preview) is None
    assert _status_and_state(ours, "Y", g) == before and before[0] != "locked"

    moved = share.preview_move_base(ours, pulled)

    assert moved.plan.unresolved == ()
    assert moved.plan.choices[f"lock:{y}"].selected == "workspace"
    assert f"non_ordered:goal:{g}" not in moved.plan.choices
    assert operations.apply_preview(ours, ours.paths, moved) is None
    assert _status_and_state(ours, "Y", g) == before


def test_a_pending_change_deleted_here_is_decided_against_the_pending_source(
    tmp_path: Path,
) -> None:
    """D, taken from Q's change and then deleted here, is a removal the Move Base
    decides against Q, which the target holds D as: deleted by default (R10)."""
    share, theirs, ours, g, _base = _based(tmp_path)
    node(theirs, "D", "d1", g, update=True)
    share.pull(ours, share.push(theirs))
    d = uid(ours, "D")
    ours.delete_node(label="D", actor="human")
    node(theirs, "X", "x1", g, update=True)
    target = share.push(theirs)

    moved = share.preview_move_base(ours, target)

    assert moved.plan.choices[f"removal:node:{d}"].selected == "deleted"
    assert moved.plan.unresolved == ()


def test_a_move_base_over_a_pure_rejection_is_not_clean(tmp_path: Path) -> None:
    """A draft whose one pending decision rejects Q's new Goal carries nothing
    and has no recognized removal, and its Move Base onto Q still keeps the
    Goal out (§ Move Base, the clean case)."""
    share, theirs, ours, _g, _base = _based(tmp_path)
    h = goal(theirs, "H")
    c = node(theirs, "C", "c0", h)
    pulled = share.push(theirs)
    preview = share.preview_pull(ours, pulled)
    assert operations.apply_preview(
        ours, ours.paths, preview, {f"unit:goal:{h}": "workspace", f"unit:node:{c}": "workspace"}
    ) is None

    moved = share.preview_move_base(ours, pulled)

    assert moved.carried == () and moved.plan.unresolved == ()
    assert moved.plan.writes == {} and moved.plan.deletions == ()


def test_a_move_base_onto_a_pending_keep_boths_successor_reaches_the_kept_copies(
    tmp_path: Path,
) -> None:
    """Carl, based on O, kept both of Bob's A and y from B, still pending; Bob's
    B2 changes them again. The pending source answers for that material
    (§ Move Base), so the base's own A and y align nothing: B2's A and y reach
    Carl's kept copies, which take Bob's change as a Pull of B2 would, and
    Carl's own copies stay."""
    y = file_unit_id(FileAnchor(kind="project"), "write-up/y.tex")
    share = Share(tmp_path)
    ada, bob, carl = share.workspace("ada"), share.workspace("bob"), share.workspace("carl")
    g = goal(ada, "G")
    a = node(ada, "A", "a0", g)
    write(ada, "write-up/y.tex", "y0")
    base = share.push(ada)
    share.move_base(bob, base)
    share.move_base(carl, base)
    node(bob, "A", "bob", g, update=True)
    write(bob, "write-up/y.tex", "bob y")
    pulled = share.push(bob)
    node(carl, "A", "carl", g, update=True)
    write(carl, "write-up/y.tex", "carl y")
    share.pull(carl, pulled, {f"unit:node:{a}": "keep_both", f"unit:research_file:{y}": "keep_both"})
    (copy,) = {label for label in node_rows(carl) if label != "A"}
    (kept,) = {path.name for path in (carl.paths.root / "write-up").iterdir()} - {"y.tex"}
    node(bob, "A", "bob2", g, update=True)
    write(bob, "write-up/y.tex", "bob y2")
    target = share.push(bob)

    preview = share.preview_move_base(carl, target)

    assert preview.plan.unresolved == ()
    assert operations.apply_preview(carl, carl.paths, preview) is None
    contents = {label: row["content"] for label, row in node_rows(carl).items()}
    assert contents == {"A": "carl", copy: "bob2"}
    assert (carl.paths.root / "write-up" / "y.tex").read_text() == "carl y"
    assert (carl.paths.root / "write-up" / kept).read_text() == "bob y2"


def test_a_move_base_reads_its_base_within_the_scope_it_was_adopted_under(
    tmp_path: Path,
) -> None:
    """The draft covers its base only within `base_scope` (§ `history.py`): after
    the scope widens, the base's notes were never adopted, so a note the target
    carries is an addition rather than a silent removal, a local note differing
    from the target's is offered, and the old base names none of them, so a
    Push under the wider scope publishes."""
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "N", "n0", g)
    write(theirs, "user-notes/shared.md", "theirs note")
    write(theirs, "user-notes/both.md", "theirs version")
    first = share.push(theirs, scope=("user_notes",))
    ours = share.workspace("ours")
    bookkeeping.select_scope(ours, share.origin_id, ())
    write(ours, "user-notes/both.md", "ours own version")
    share.move_base(ours, first)
    assert share.draft(ours).base_scope == ()
    bookkeeping.select_scope(ours, share.origin_id, ("user_notes",))
    node(theirs, "N", "n1", g, update=True)
    target = share.push(theirs, scope=("user_notes",))
    shared = file_unit_id(FileAnchor(kind="project"), "user-notes/shared.md")
    both = file_unit_id(FileAnchor(kind="project"), "user-notes/both.md")

    preview = share.preview_move_base(ours, target)

    assert preview.plan.removals == ()
    assert f"user_note_file:{shared}" in preview.plan.writes
    assert preview.plan.unresolved == (f"unit:user_note_file:{both}",)
    assert operations.apply_preview(
        ours, ours.paths, preview, {f"unit:user_note_file:{both}": "workspace"}
    ) is None
    assert (ours.paths.root / "user-notes" / "shared.md").read_text() == "theirs note"
    assert (ours.paths.root / "user-notes" / "both.md").read_text() == "ours own version"
    assert first not in {row.source_checkpoint for row in share.draft(ours).pending_sources}
    share.push(ours, scope=("user_notes",))


# --- change records -------------------------------------------------------------


def _change_nodes(store, label: str) -> dict[str, str | None]:
    """Each change row about the node once labelled ``label``: the uid it names."""
    with store.read_transaction() as conn:
        rows = conn.execute(
            "SELECT c.operation, n.uid FROM change_log c LEFT JOIN nodes n ON n.node_id = c.node_id "
            "WHERE c.node_label_snapshot = ?",
            (label,),
        ).fetchall()
    return {str(row["operation"]): row["uid"] for row in rows}


def test_a_node_kept_against_a_removal_keeps_its_change_records(tmp_path: Path) -> None:
    """The collaborator's deletion cleared their copy of Z's creation record; the
    removal's decision to keep Z settles that difference, so the record here
    still names Z rather than being taken, by default, as naming nothing."""
    share, _theirs, ours, *_ = _pulled_with_decisions(tmp_path)

    assert _change_nodes(ours, "Z")["create"] == uid(ours, "Z")


def _citations(store) -> list[str]:
    """Each report's record-directory citation, sorted."""
    return sorted(
        artifact["ref"]
        for report in store.list_communications(kind="report")
        for artifact in (report.get("payload") or {}).get("artifacts") or []
        if artifact.get("kind") == "record_dir"
    )


@pytest.mark.parametrize("answer", ["workspace", "incoming", "keep_both"])
def test_a_revisit_of_a_kept_record_directory_moves_its_citations_with_the_answer(
    tmp_path: Path, answer: str
) -> None:
    """Ada kept both of Bob's round `calc.1_R1`, so Bob's report cites the
    rename here (ruling R26). A Revisit reads Bob's report as citing the rename,
    so only the directory is offered: one-copy answers retire the rename and
    the report cites the directory left (ruling R41); `keep_both` leaves each
    report citing its own directory."""
    share = Share(tmp_path)
    ada, bob = share.workspace("ada"), share.workspace("bob")
    goal(ada, "G")
    share.pull(bob, share.push(ada))
    reference = record_directory(ada, "calc.1_R1", {"run.py": "print('ada')"})
    record_directory(bob, "calc.1_R1", {"run.py": "print('bob')"})
    pulled = share.push(bob)
    key = f"unit:record_directory:{reference}"
    share.pull(ada, pulled, {key: "keep_both"})
    record_root = ada.paths.root / reference
    (rename,) = {path.name for path in record_root.parent.iterdir()} - {"calc.1_R1"}
    renamed = f"{reference.rsplit('/', 1)[0]}/{rename}"
    assert _citations(ada) == sorted([reference, renamed])

    preview = share.preview_pull(ada, pulled, revisit=True)

    assert preview.plan.unresolved == (key,)
    given = {"incoming": preview.plan.sources[0]}.get(answer, answer)
    assert operations.apply_preview(ada, ada.paths, preview, {key: given}) is None
    directories = {path.name for path in record_root.parent.iterdir()}
    if answer == "keep_both":
        assert directories == {"calc.1_R1", rename}
        assert _citations(ada) == sorted([reference, renamed])
    else:
        assert directories == {"calc.1_R1"}
        assert _citations(ada) == [reference, reference]
        content = (record_root / "run.py").read_text()
        assert content == ("print('bob')" if answer == "incoming" else "print('ada')")


def test_a_change_record_its_nodes_deletion_cleared_follows_that_deletion(
    tmp_path: Path,
) -> None:
    """Dan rejected Ada's A and published D without it, moved to Ada's O, then
    pulled D and deleted A. The deletion cleared A's creation record here; a
    Move Base onto D, which lacks it, reads it as the base names it, about A,
    whose removal needs no decision there, so the record is not offered for
    removal on its own (§ Default treatment: a change record takes the
    decisions on its subject)."""
    share = Share(tmp_path)
    ada, dan = share.workspace("ada"), share.workspace("dan")
    g = goal(ada, "G")
    a = node(ada, "A", "a0", g)
    node(ada, "B", "b0", g)
    first = share.push(ada)
    share.pull(dan, first, {f"unit:node:{a}": "workspace"})
    own = share.push(dan)
    share.move_base(dan, first)
    assert set(node_rows(dan)) == {"A", "B"}
    share.pull(dan, own, {f"removal:node:{a}": "deleted"})
    assert set(node_rows(dan)) == {"B"}

    preview = share.preview_move_base(dan, own)

    assert preview.plan.unresolved == ()
    assert not [key for key in preview.plan.choices if key.startswith("removal:change_event:")]
    assert operations.apply_preview(dan, dan.paths, preview) is None
    assert _change_nodes(dan, "A")["create"] is None


def test_a_change_record_a_side_lacks_is_no_removal_of_its_own(tmp_path: Path) -> None:
    """Bob declined Ada's edit of A, so his checkpoint lacks her record of it
    while it still holds A. Ada's Pull of it raises no removal of that record:
    the record stays in her log whatever she decides about A (ruling R73)."""
    share = Share(tmp_path)
    ada, bob = share.workspace("ada"), share.workspace("bob")
    g = goal(ada, "G")
    a = node(ada, "A", "a0", g)
    share.move_base(bob, share.push(ada))
    node(ada, "A", "a1", g, update=True)
    edited = share.push(ada)
    share.pull(bob, edited, {f"unit:node:{a}": "workspace"})
    declined = share.push(bob)
    records = _change_nodes(ada, "A")

    preview = share.preview_pull(ada, declined)

    assert preview.plan.unresolved == ()
    assert not [key for key in preview.plan.choices if key.startswith("removal:change_event:")]
    assert not [unit for unit in preview.plan.deletions if unit.family == "change_event"]
    assert operations.apply_preview(ada, ada.paths, preview, {f"unit:node:{a}": "workspace"}) is None
    assert node_rows(ada)["A"]["content"] == "a1"
    assert _change_nodes(ada, "A") == records


def test_a_change_record_the_workspace_left_out_is_no_removal_of_its_own(tmp_path: Path) -> None:
    """Dan kept his own A against Ada's edit in a Move Base, so her record of
    that edit stayed out of his log while his base holds it. A later Move Base
    raises no removal of the record, his Push is accepted, and Ada's Pull of it
    raises none either (ruling R73)."""
    share = Share(tmp_path)
    ada, dan = share.workspace("ada"), share.workspace("dan")
    g = goal(ada, "G")
    a = node(ada, "A", "a0", g)
    share.move_base(dan, share.push(ada))
    node(ada, "A", "a1", g, update=True)
    edited = share.push(ada)
    node(dan, "A", "dan's", g, update=True)
    share.move_base(dan, edited, {f"unit:node:{a}": "workspace"})
    node(ada, "B", "b0", g)
    later = share.push(ada)

    preview = share.preview_move_base(dan, later)

    assert preview.plan.unresolved == ()
    assert not [key for key in preview.plan.choices if key.startswith("removal:change_event:")]
    assert operations.apply_preview(dan, dan.paths, preview) is None
    assert node_rows(dan)["A"]["content"] == "dan's"
    pulled = share.preview_pull(ada, share.push(dan))
    assert not [key for key in pulled.plan.choices if key.startswith("removal:change_event:")]


def test_a_revisit_does_not_offer_a_change_record_rebound_to_a_kept_copy(tmp_path: Path) -> None:
    """The kept-both copy took the collaborator's record of their edit; a Revisit
    offers the statement again, and the record follows it rather than being
    offered on its own as naming another node."""
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    pulled = share.push(theirs)
    node(ours, "X", "x ours", g, update=True)
    x = uid(ours, "X")
    share.pull(ours, pulled, {f"unit:node:{x}": "keep_both"})

    preview = share.preview_pull(ours, pulled, revisit=True)

    assert f"unit:node:{x}" in preview.plan.unresolved
    assert not [choice for choice in preview.plan.choices if choice.startswith("unit:change_event:")]


def _kept_with_a_dependent(tmp_path: Path):
    """Ada kept both of N1 against Bob's checkpoint, whose N3 rests on Bob's N1:
    Ada's N3 depends on the kept copy alone."""
    share = Share(tmp_path)
    ada, bob = share.workspace("ada"), share.workspace("bob")
    g = goal(ada, "G")
    n1 = node(ada, "N1", "n1", g)
    share.pull(bob, share.push(ada))
    node(ada, "N1", "n1, Ada's", g, update=True)
    node(bob, "N1", "n1, Bob's", g, update=True)
    node(bob, "N3", "N3 rests on N1", g, dependencies=["N1"])
    pulled = share.push(bob)
    share.pull(ada, pulled, {f"unit:node:{n1}": "keep_both"})
    (copy,) = {label for label in node_rows(ada) if label.startswith("N1_")}
    assert edges(ada) == {("N3", copy)}
    return share, ada, bob, n1, copy, pulled


@pytest.mark.parametrize("answer", ["workspace", "incoming"])
def test_a_revisit_answered_with_one_copy_moves_the_kept_copys_dependents(
    tmp_path: Path, answer: str
) -> None:
    """Ruling R41: one copy stays, the workspace's own identity, which the kept
    copy's dependents now reference; no support choice arises, and Bob, pulling
    Ada's next checkpoint with its defaults, keeps the dependency he authored."""
    share, ada, bob, n1, _copy, pulled = _kept_with_a_dependent(tmp_path)
    preview = share.preview_pull(ada, pulled, revisit=True)
    side = preview.plan.sources[0]

    assert preview.plan.unresolved == (f"unit:node:{n1}",)
    answered = {f"unit:node:{n1}": side if answer == "incoming" else "workspace"}
    assert operations.apply_preview(ada, ada.paths, preview, answered) is None
    assert set(node_rows(ada)) == {"N1", "N3"}
    assert edges(ada) == {("N3", "N1")}

    share.pull(bob, share.push(ada))
    assert edges(bob) == {("N3", "N1")}


def test_a_revisit_answered_keep_both_keeps_the_dependents_as_they_are(tmp_path: Path) -> None:
    """Ruling R41: `keep_both` keeps both copies as they are. Bob's N3 rests on
    his N1, which Ada holds as the kept copy, so N3 gains no dependency on Ada's
    own N1, and Bob inherits none."""
    share, ada, bob, n1, copy, pulled = _kept_with_a_dependent(tmp_path)
    preview = share.preview_pull(ada, pulled, revisit=True)

    assert preview.plan.unresolved == (f"unit:node:{n1}",)
    assert operations.apply_preview(
        ada, ada.paths, preview, {f"unit:node:{n1}": "keep_both"}
    ) is None
    assert edges(ada) == {("N3", copy)}

    share.pull(bob, share.push(ada))
    assert edges(bob) == {("N3", "N1")}


# --- the design's example -----------------------------------------------------


def test_the_design_example_a1_a2_b_reproduces_end_to_end(tmp_path: Path) -> None:
    """Design section 5: A₁ and A₂ kept both under source flags, one B with the
    combined dependencies, and the flags inherited below it.

    One collaborator pushes to the origin folder; the other pulls through it.
    """
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "A", "a definition", g)
    node(theirs, "B", "b", g, dependencies=["A"])
    node(theirs, "C", "c", g, dependencies=["B"])
    node(theirs, "D", "d", g, dependencies=["B"])
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    a_uid = uid(ours, "A")

    node(theirs, "A", "a definition, first reading", g, update=True)
    second = share.push(theirs)
    node(ours, "A", "a definition, second reading", g, update=True)
    preview = share.preview_pull(ours, second)
    assert preview.plan.unresolved == (f"unit:node:{a_uid}",)
    assert operations.apply_preview(
        ours, ours.paths, preview, {f"unit:node:{a_uid}": "keep_both"}
    ) is None

    rows = node_rows(ours)
    copy = next(label for label in rows if label.startswith("A_"))
    assert rows["A"]["content"] == "a definition, second reading"
    assert rows[copy]["content"] == "a definition, first reading"
    for label in ("A", copy):
        assert rows[label]["flagged"] == 1
    assert [label for label in rows if label == "B"] == ["B"]
    assert {("B", "A"), ("B", copy), ("C", "B"), ("D", "B")} == edges(ours)
    for label in ("B", "C", "D"):
        assert rows[label]["flagged"] == 0
        assert ours.get_node(label).node.flag_inherited_from in {"A", copy}
    events = [
        event
        for row in share.draft(ours).pending_sources
        if row.source_checkpoint == second
        for unit in row.units
        for event in unit.events
    ]
    assert [(event.kind, event.source_ref, event.local_ref) for event in events] == [
        ("substitution", a_uid, rows[copy]["uid"])
    ]


def test_a_turn_boundary_through_the_hooks_does_not_refresh_the_proposal(tmp_path: Path) -> None:
    """The real hook path: turn start, the identity bind `workflow.get_status`
    makes on every turn, the serve cursor, and turn end."""
    from openphysics.service import BackendService

    share, theirs, ours, g, _ = _pair(tmp_path)
    service = BackendService(ours.paths.root)
    service.on_turn_start(session_id="main-1")
    service.on_main_identity(session_id="main-1", role_set="orchestrator")
    service.on_turn_end(session_id="main-1")
    node(theirs, "X", "x theirs", g, update=True)
    preview = share.preview_pull(ours, share.push(theirs))

    service.on_turn_start(session_id="main-1")
    service.on_main_identity(session_id="main-1", role_set="orchestrator")
    ours.mark_session_served_full_snapshot("main-1")
    ours.write_serve_cursor("main-1", revisions={"graph": 1}, settings={})
    service.on_turn_end(session_id="main-1")

    assert operations.apply_preview(ours, ours.paths, preview) is None
    assert node_rows(ours)["X"]["content"] == "x theirs"


def test_an_edit_inside_an_import_root_refreshes_the_proposal(tmp_path: Path) -> None:
    """A directory family's members are signed, so a local edit inside an import
    root between preview and apply refreshes rather than being replaced."""
    from sharing_lab import write

    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "openphysics-imports/notes/a.md", "a")
    theirs.set_onboarded_files([{"import_id": "imp-1111111111111111",
                                 "path": "openphysics-imports/notes", "build_policy": "buildable"}])
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    write(theirs, "openphysics-imports/notes/a.md", "a, revised")
    preview = share.preview_pull(ours, share.push(theirs))

    write(ours, "openphysics-imports/notes/a.md", "a, edited here")
    write(ours, "openphysics-imports/notes/b.md", "my local addition")
    refreshed = operations.apply_preview(ours, ours.paths, preview)

    assert refreshed is not None
    root = ours.paths.root / "openphysics-imports/notes"
    assert (root / "a.md").read_text() == "a, edited here"
    assert (root / "b.md").read_text() == "my local addition"


def test_a_draft_only_change_refreshes_the_proposal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scope selection on the same origin that moves no signed input still moves
    the draft the preview was built against, and apply refreshes before it
    stages anything."""
    from openphysics.sharing import bookkeeping

    share, theirs, ours, g, _ = _pair(tmp_path, audience="personal")
    bookkeeping.select_scope(ours, share.origin_id, ())
    node(theirs, "X", "x theirs", g, update=True)
    preview = share.preview_pull(ours, share.push(theirs, ()))

    bookkeeping.select_scope(ours, share.origin_id, ("user_notes",))
    monkeypatch.setattr(operations, "install", _never_staged)
    refreshed = operations.apply_preview(ours, ours.paths, preview)

    assert refreshed is not None
    assert refreshed.signature == preview.signature
    assert node_rows(ours)["X"]["content"] == "x0"


def _never_staged(*args: object, **kwargs: object) -> None:
    raise AssertionError("a preview whose draft moved is refreshed before it stages")


def test_a_settings_writer_between_the_preview_and_its_commit_refreshes_the_proposal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dedicated settings writer runs while a Pull carrying `preferences` is
    applied. The apply starts, on a thread and a store of its own, as the
    writer's file write returns, and a later write transaction of the writer's
    waits until the apply has answered. The apply sees the writer's revision,
    so it answers the refreshed preview and installs nothing, and the writer's
    value stands in `config.json` with `settings` moved once (§ Preview
    validity)."""
    share = Share(tmp_path, audience="personal")
    theirs = share.workspace("theirs")
    theirs.patch_config("workflow.auto_guidance", True)
    checkpoint = share.push(theirs, ("preferences",))
    ours = share.workspace("ours")
    bookkeeping.select_scope(ours, share.origin_id, ("preferences",))
    preview = share.preview_pull(ours, checkpoint)
    answers = {choice: preview.plan.sources[0] for choice in preview.plan.unresolved}
    draft = share.draft(ours)
    revisions = ours.get_project_state_revision_snapshot()

    applier = OpenPhysicsStore(ours.paths.root)
    written, answered = threading.Event(), threading.Event()
    outcome: dict[str, Any] = {}
    stalls: list[str] = []
    write_file = ProjectPaths._write_config_unlocked
    begin = ours._begin_transaction

    def apply() -> None:
        try:
            outcome["answer"] = operations.apply_preview(
                applier, applier.paths, preview, answers,
                set_roster=lambda staff: applier.update_staff_setting(list(staff)),
                validate_roster=lambda staff: None,
            )
        except BaseException as exc:  # noqa: BLE001 - asserted on the test's thread
            outcome["error"] = exc
        finally:
            answered.set()

    applying = threading.Thread(target=apply)

    def written_then_applied(self: ProjectPaths, config: dict[str, Any]) -> None:
        write_file(self, config)
        if self is ours.paths and not written.is_set():
            written.set()
            applying.start()

    def held_begin(conn: Any, *, write: bool = False, check_install_marker: bool = True) -> None:
        if write and written.is_set() and not answered.wait(60):
            stalls.append("the apply did not answer within 60 s of the file's write")
        return begin(conn, write=write, check_install_marker=check_install_marker)

    with monkeypatch.context() as patch:
        patch.setattr(ProjectPaths, "_write_config_unlocked", written_then_applied)
        patch.setattr(ours, "_begin_transaction", held_begin)
        try:
            config = ours.update_flag_repair_mode(True)
        finally:
            if written.is_set():
                applying.join(120)
    assert not applying.is_alive(), "the apply is still running"

    raw = json.loads(ours.paths.config_path.read_text(encoding="utf-8"))
    after = ours.get_project_state_revision_snapshot()
    assert stalls == []
    assert "error" not in outcome, outcome.get("error")
    answer = outcome["answer"]
    assert answer is not None, "the apply installed the preview"
    assert answer.preview_id != preview.preview_id
    assert answer.signature != preview.signature
    assert ours.get_sharing_install_state() is None
    assert share.draft(ours) == draft
    assert config["workflow"]["flag_repair_mode"] is True
    assert raw["workflow"]["flag_repair_mode"] is True
    assert raw["workflow"].get("auto_guidance") is not True
    assert after["settings"]["revision"] == revisions["settings"]["revision"] + 1


# --- the inputs, read inside the signature bracket ----------------------------


def _write_as_the_inputs_are_read(monkeypatch: pytest.MonkeyPatch, write) -> list[int]:
    """Run ``write`` once at the shared workspace payload I/O boundary."""
    from openphysics.sharing import diff

    real = diff._state_payloads
    fired: list[int] = []

    def reading(state):
        if state.checkpoint is None and not fired:
            fired.append(1)
            write()
        return real(state)

    monkeypatch.setattr(diff, "_state_payloads", reading)
    return fired


def _signature_now(share: Share, store) -> str:
    """The input signature an apply reads for the draft's scope, as it stands."""
    from openphysics.sharing.capture import workspace_signature

    scope = share.draft(store).scope
    return workspace_signature(store, store.paths, operations._compared(store, store.paths, scope))


@pytest.mark.parametrize("operation", ["pull", "move_base"])
def test_a_write_landing_as_the_inputs_are_read_is_in_the_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """A preview reads its choices' inputs between the two readings of its
    signature (sharing.md § `operations.py`): a write landing as they are read
    moves the second reading, and the preview is built again over it, so its
    plan, its inputs and its signature describe one workspace."""
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    second = share.push(theirs)
    node(ours, "X", "x ours", g, update=True)
    fired = _write_as_the_inputs_are_read(
        monkeypatch, lambda: node(ours, "X", "x ours, edited", g, update=True)
    )

    build = share.preview_pull if operation == "pull" else share.preview_move_base
    preview = build(ours, second)

    assert fired
    assert preview.signature == _signature_now(share, ours)


def test_a_write_landing_as_an_answered_previews_inputs_are_read_refreshes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The preview an apply answers with a choice still open reads its inputs
    while the signature still reads as the preview's; a write landing as they
    are read answers the refreshed preview, which keeps the answers whose inputs
    still hold, and the next answer installs over the workspace as it stands."""
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    node(theirs, "Y", "y theirs", g, update=True)
    second = share.push(theirs)
    node(ours, "X", "x ours", g, update=True)
    node(ours, "Y", "y ours", g, update=True)
    preview = share.preview_pull(ours, second)
    x, y = f"unit:node:{uid(ours, 'X')}", f"unit:node:{uid(ours, 'Y')}"
    side = preview.plan.sources[0]
    assert set(preview.plan.unresolved) == {x, y}
    fired = _write_as_the_inputs_are_read(
        monkeypatch, lambda: node(ours, "X", "x ours, edited", g, update=True)
    )

    answered = operations.apply_preview(ours, ours.paths, preview, {y: side})

    assert fired and answered is not None
    assert answered.signature == _signature_now(share, ours)
    assert dict(answered.choices) == {y: side}
    assert answered.plan.unresolved == (x,)
    monkeypatch.undo()
    assert operations.apply_preview(ours, ours.paths, answered, {x: "workspace"}) is None
    rows = node_rows(ours)
    assert (rows["X"]["content"], rows["Y"]["content"]) == ("x ours, edited", "y theirs")


# --- the agents running in the workspace (ruling R51) -------------------------


def test_a_preview_names_the_agents_running_in_the_workspace(tmp_path: Path) -> None:
    """Each Goal `inflight`, by id and label, and each main session in a turn,
    as the preview is built; nothing where none runs."""
    from openphysics.sharing.types import RunningAgents
    from openphysics.workflow.transitions import queued_to_inflight, ready_to_queued

    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    second = share.push(theirs)
    for preview in (share.preview_pull(ours, second), share.preview_move_base(ours, second)):
        assert preview.running_agents == RunningAgents()

    horizon = ours.target_create(
        label="Horizon", deliverables=["x"], state="ready", actor="human"
    )["id"]
    ready_to_queued.apply(ours, horizon, actor="system")
    queued_to_inflight.apply(ours, horizon, actor="system")
    ours.mark_turn_running(session_id="main-1")
    ours.mark_turn_running(session_id="main-2")
    ours.mark_turn_idle(session_id="main-2")

    running = RunningAgents(goals=((horizon, "Horizon"),), main_sessions=("main-1",))
    for preview in (share.preview_pull(ours, second), share.preview_move_base(ours, second)):
        assert preview.running_agents == running
    covered = share.preview_pull(ours, share.draft(ours).pending_sources[0].source_checkpoint)
    assert covered.noop and covered.running_agents == running


def test_an_apply_reads_the_running_agents_again(tmp_path: Path) -> None:
    """The refreshed preview an apply answers, and the preview it answers with a
    choice still open, each read the agents as they run then."""
    from openphysics.sharing.types import RunningAgents

    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    node(theirs, "Y", "y theirs", g, update=True)
    second = share.push(theirs)
    node(ours, "X", "x ours", g, update=True)
    node(ours, "Y", "y ours", g, update=True)
    ours.mark_turn_running(session_id="main-1")
    preview = share.preview_pull(ours, second)
    assert preview.running_agents == RunningAgents(main_sessions=("main-1",))
    x, y = f"unit:node:{uid(ours, 'X')}", f"unit:node:{uid(ours, 'Y')}"

    ours.mark_turn_idle(session_id="main-1")
    answered = operations.apply_preview(ours, ours.paths, preview, {y: "workspace"})
    assert answered is not None and answered.plan.unresolved == (x,)
    assert answered.running_agents == RunningAgents()

    ours.mark_turn_running(session_id="main-1")
    node(ours, "Y", "y ours, again", g, update=True)
    refreshed = operations.apply_preview(ours, ours.paths, answered, {x: "workspace"})
    assert refreshed is not None and refreshed.signature != answered.signature
    assert refreshed.running_agents == RunningAgents(main_sessions=("main-1",))


# --- a database changed outside OpenPhysics (ruling R63) ---------------------


_T0 = datetime(2026, 9, 30, 10, 0, 0, tzinfo=UTC)


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Discovery's clock, which the settle window is measured by, set by hand."""
    now = {"seconds": 0}
    monkeypatch.setattr(
        discovery,
        "utc_now",
        lambda: (_T0 + timedelta(seconds=now["seconds"])).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    return now


def _recompressed(share: Share, checkpoint_id: str) -> None:
    """The checkpoint's database compressed again: the same rows under other
    bytes, well-formed and not what its manifest names."""
    path = share.origin.database_path(checkpoint_id)
    path.write_bytes(lzma.compress(lzma.decompress(path.read_bytes()), preset=1))


def _modified(share: Share, store, checkpoint_id: str, clock: dict[str, int]) -> None:
    """The checkpoint's database recompressed, first seen by ``store``'s handle,
    which cannot load it yet, and then the clock past the settle window."""
    _recompressed(share, checkpoint_id)
    with pytest.raises(CheckpointIncompleteError, match="still arriving"):
        share.preview_pull(store, checkpoint_id, revisit=True)
    clock["seconds"] += discovery._ARRIVAL_SETTLE_SECONDS


def test_a_pull_of_a_modified_database_installs_only_with_the_users_answer(
    tmp_path: Path, clock: dict[str, int]
) -> None:
    """The preview carries the warning; an apply without the answer installs
    nothing and leaves the preview applicable; with it, it installs; and a later
    preview of the checkpoint asks again, nothing having remembered the answer."""
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    second = share.push(theirs)
    _modified(share, ours, second, clock)
    draft = share.draft(ours)

    preview = share.preview_pull(ours, second)
    assert preview.database_modified

    with pytest.raises(DatabaseModifiedError) as refused:
        operations.apply_preview(ours, ours.paths, preview)
    assert str(refused.value) == operations.database_warning(second)
    assert node_rows(ours)["X"]["content"] == "x0"
    assert share.draft(ours) == draft
    assert ours.get_sharing_install_state() is None

    assert operations.apply_preview(ours, ours.paths, preview, load_modified=True) is None
    assert node_rows(ours)["X"]["content"] == "x theirs"

    again = share.preview_pull(ours, second, revisit=True)
    assert again.database_modified
    with pytest.raises(DatabaseModifiedError):
        operations.apply_preview(ours, ours.paths, again)


def test_a_move_base_onto_a_modified_database_moves_only_with_the_users_answer(
    tmp_path: Path, clock: dict[str, int]
) -> None:
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    second = share.push(theirs)
    _modified(share, ours, second, clock)

    preview = share.preview_move_base(ours, second)
    assert preview.database_modified
    with pytest.raises(DatabaseModifiedError):
        operations.apply_preview(ours, ours.paths, preview)
    assert share.draft(ours).base_checkpoint is None

    assert operations.apply_preview(ours, ours.paths, preview, load_modified=True) is None
    assert share.draft(ours).base_checkpoint == second


def test_a_refreshed_preview_of_a_modified_database_asks_again(
    tmp_path: Path, clock: dict[str, int]
) -> None:
    """A preview whose inputs moved is refreshed before the question: the
    refreshed preview carries the warning again, and its apply asks again."""
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    second = share.push(theirs)
    _modified(share, ours, second, clock)
    preview = share.preview_pull(ours, second)

    node(ours, "Z", "z0", g)
    refreshed = operations.apply_preview(ours, ours.paths, preview, load_modified=True)

    assert refreshed is not None and refreshed.database_modified
    with pytest.raises(DatabaseModifiedError):
        operations.apply_preview(ours, ours.paths, refreshed)
    assert node_rows(ours)["X"]["content"] == "x0"


def test_a_checkpoint_whose_database_verifies_is_not_asked_about(tmp_path: Path) -> None:
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    second = share.push(theirs)

    for preview in (share.preview_pull(ours, second), share.preview_move_base(ours, second)):
        assert not preview.database_modified
    assert operations.apply_preview(ours, ours.paths, share.preview_pull(ours, second)) is None
    assert node_rows(ours)["X"]["content"] == "x theirs"


def test_a_modified_base_is_read_and_named_without_the_question(tmp_path: Path, clock: dict[str, int]) -> None:
    """The checkpoint a preview is of is the one asked about: a Move Base's base
    is read without the question, and the preview names it (sharing.md
    § Reading a checkpoint). A changed source settles again and invalidates
    the prior cached materialization without an explicit cache eviction."""
    share, theirs, ours, g, first = _pair(tmp_path)
    share.move_base(ours, first)
    node(theirs, "X", "x theirs", g, update=True)
    second = share.push(theirs)
    _modified(share, ours, first, clock)

    preview = share.preview_move_base(ours, second)

    assert preview.materializations[first].database_modified
    assert not preview.database_modified
    assert preview.modified_reads == (first,)
    assert operations.apply_preview(ours, ours.paths, preview) is None
    assert share.draft(ours).base_checkpoint == second


def test_a_modified_comparison_checkpoint_is_read_and_named_without_the_question(
    tmp_path: Path, clock: dict[str, int],
) -> None:
    """A Pull compares against the checkpoint it already considered, which the
    preview names where its database was changed; the question is the pulled
    checkpoint's alone."""
    share, theirs, ours, g, first = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    second = share.push(theirs)
    _modified(share, ours, first, clock)

    preview = share.preview_pull(ours, second)

    assert first in preview.comparison.research
    assert preview.modified_reads == (first,)
    assert not preview.database_modified
    assert operations.apply_preview(ours, ours.paths, preview) is None
    assert node_rows(ours)["X"]["content"] == "x theirs"


# --- a local failure at the install plan's read of the incoming side ----------


def _copy_store_fails(patch: pytest.MonkeyPatch, database: Path) -> None:
    """Every store connection to ``database`` fails at its first statement
    with SQLite's local `SQLITE_IOERR_READ`."""
    import os
    import sqlite3

    from openphysics.store import _internal

    class Failing(_internal._StoreConnection):
        def execute(self, *args: Any, **kwargs: Any) -> Any:
            error = sqlite3.OperationalError("disk I/O error")
            error.sqlite_errorcode = sqlite3.SQLITE_IOERR_READ  # type: ignore[attr-defined]
            error.sqlite_errorname = "SQLITE_IOERR_READ"  # type: ignore[attr-defined]
            raise error

    real = sqlite3.connect
    target = database.resolve()

    def connect(path: Any, *args: Any, **kwargs: Any) -> Any:
        if (
            kwargs.get("factory") is _internal._StoreConnection
            and Path(os.fspath(path)).resolve() == target
        ):
            kwargs["factory"] = Failing
        return real(path, *args, **kwargs)

    patch.setattr(sqlite3, "connect", connect)


def test_an_apply_whose_read_of_the_incoming_reviews_fails_locally_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Pull whose plan takes a review pass from the incoming side reads that
    side's nodes from the checkpoint's copy as it builds the install plan; the
    copy's store failing there for a reason of the machine's refuses the apply
    with `CheckpointIncompleteError` naming the copy's directory, nothing staged
    or installed and the draft as it was; with the cause gone the same apply
    installs."""
    from openphysics.sharing import install as install_module

    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "Y", "y0", g)
    node(theirs, "X", "x0", g, dependencies=["Y"])
    theirs.judge_node(label="X", verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")
    assert node_rows(theirs)["X"]["review_state"] == "local_verified"
    checkpoint = share.push(theirs)
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, checkpoint)
    assert preview.plan.unresolved == ()
    draft = share.draft(ours)
    cache = ours.paths.openphysics_dir / "sharing" / "cache" / share.origin_id
    (root,) = (entry for entry in cache.glob(f"{checkpoint}.*") if entry.is_dir())
    staging = ours.paths.openphysics_dir / "sharing" / "staging"

    with monkeypatch.context() as patch:
        _copy_store_fails(patch, root / "materialized.db")
        with pytest.raises(CheckpointIncompleteError) as refused:
            operations.apply_preview(ours, ours.paths, preview)

    assert str(refused.value) == (
        "the checkpoint could not be read on this machine: disk I/O error "
        f"(SQLITE_IOERR_READ) (local copy in {root})"
    )
    assert not staging.exists() or list(staging.iterdir()) == []
    assert ours.get_sharing_install_state() is None
    assert node_rows(ours) == {}
    assert share.draft(ours) == draft

    real = install_module._incoming_reviews
    supplied: list[Any] = []

    def recording(*args: Any, **kwargs: Any) -> Any:
        supplied.append(real(*args, **kwargs))
        return supplied[-1]

    monkeypatch.setattr(install_module, "_incoming_reviews", recording)
    assert operations.apply_preview(ours, ours.paths, preview) is None
    assert [set(reviews) for reviews in supplied] == [{uid(theirs, "X")}]
    assert node_rows(ours)["X"]["content"] == "x0"
