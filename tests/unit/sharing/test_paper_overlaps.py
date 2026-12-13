"""A paper that overlaps a held paper (ruling R54; sharing.md § Default treatment).

An incoming paper sharing a canonical identifier with a workspace paper without
matching it one to one (ruling R45) is set apart and offered against that paper:
taken as its version, or rejected. It is never planned as an addition, and the
install never merges two rows. The evidence is F4's review, X1: a preprint and
its journal version against one paper carrying both identifiers (many-to-one),
and one paper carrying both against the workspace's two (one-to-many).

A record names a note under its paper's citation identity, which an install's
identifier merge can raise, and which differs between collaborators keying one
paper differently: the records read through the identifier they name, for a
taken paper and a paper matched one to one alike (ruling R36).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import ConflictError
from openphysics.sharing import operations
from openphysics.sharing.families import literature_entry
from openphysics.sharing.reconcile import apply_choices
from openphysics.sharing.types import CaptureContext, ReconciliationPlan
from openphysics.store import OpenPhysicsStore

from install_lab import Share
from sharing_lab import paper, write


TEXKEY, ARXIV, DOI = "Ada:2025", "2501.00001", "10.1/x"
WHOLE = {"inspire_texkey": TEXKEY, "arxiv_id": ARXIV, "doi": DOI}
PREPRINT = {"arxiv_id": ARXIV}
JOURNAL = {"doi": DOI}
BOTH = {"arxiv_id": ARXIV, "doi": DOI}


def _paper(
    store: OpenPhysicsStore,
    identifiers: Mapping[str, str],
    *,
    note: str,
    relevance: str,
    tag: str,
    build_policy: str = "buildable",
) -> None:
    """A paper with a relevance, a tag and a `read.md` note under a note id of its own."""
    row = paper(
        store, dict(identifiers), relevance=relevance, tags=[tag], build_policy=build_policy
    )
    relative = f"literature/{row['folder']}/read.md"
    write(store, relative, note)
    store.insert_paper_note(
        paper_id=int(row["paper_id"]), author_role="digester", file_path=relative
    )


def _held(store: OpenPhysicsStore) -> list[dict[str, Any]]:
    """Every paper, with what an overlap must leave alone on a rejection."""
    held = []
    for row in store.list_papers():
        folder = store.paths.literature_dir / str(row["folder"])
        held.append(
            {
                "identifiers": {
                    key: row[key] for key in ("inspire_texkey", "arxiv_id", "doi") if row.get(key)
                },
                "relevance": row["relevance"],
                "tags": sorted(row["tags"]),
                "files": {
                    path.name: path.read_text(encoding="utf-8") for path in sorted(folder.glob("*.md"))
                },
                "notes": sorted(
                    note["file_path"]
                    for note in store.list_paper_notes(paper_id=int(row["paper_id"]))
                ),
            }
        )
    return sorted(held, key=lambda entry: sorted(entry["identifiers"].items()))


def _overlap(paper_id: str, held: str) -> str:
    return f"overlap:literature_entry:{paper_id}:literature_entry:{held}"


def _setup(tmp_path: Path, case: str, *, journal_policy: str = "buildable"):
    """The workspace ``mine`` and the checkpoint ``theirs`` publishes, for one X1 case."""
    share = Share(tmp_path, audience="personal")
    mine, theirs = share.workspace("mine"), share.workspace("theirs")
    if case in ("many_to_one", "many_to_one_same_key"):
        mine_ids = WHOLE if case == "many_to_one" else BOTH
        _paper(mine, mine_ids, note="MY-NOTE", relevance="mine", tag="m")
        _paper(theirs, PREPRINT, note="PREPRINT-NOTE", relevance="preprint", tag="p")
        _paper(
            theirs, JOURNAL, note="JOURNAL-NOTE", relevance="journal", tag="j",
            build_policy=journal_policy,
        )
    else:
        theirs_ids = WHOLE if case == "one_to_many" else BOTH
        _paper(mine, PREPRINT, note="MY-PREPRINT-NOTE", relevance="my preprint", tag="mp")
        _paper(mine, JOURNAL, note="MY-JOURNAL-NOTE", relevance="my journal", tag="mj")
        _paper(theirs, theirs_ids, note="THEIR-NOTE", relevance="theirs", tag="t")
    checkpoint = share.push(theirs, ("restricted_literature",))
    return share, mine, theirs, checkpoint


#: Each case's overlaps, as (incoming paper, workspace paper).
OVERLAPS = {
    "many_to_one": {(f"arxiv:{ARXIV}", f"texkey:{TEXKEY}"), (f"doi:{DOI}", f"texkey:{TEXKEY}")},
    "many_to_one_same_key": {(f"arxiv:{ARXIV}", f"arxiv:{ARXIV}"), (f"doi:{DOI}", f"arxiv:{ARXIV}")},
    "one_to_many": {(f"texkey:{TEXKEY}", f"arxiv:{ARXIV}"), (f"texkey:{TEXKEY}", f"doi:{DOI}")},
    "one_to_many_same_key": {(f"arxiv:{ARXIV}", f"arxiv:{ARXIV}"), (f"arxiv:{ARXIV}", f"doi:{DOI}")},
}


def _paper_writes(plan: ReconciliationPlan) -> dict[str, Mapping[str, Any]]:
    return {
        key: payload
        for key, payload in plan.writes.items()
        if key.partition(":")[0]
        in (
            "literature_entry", "restricted_literature_entry",
            "research_file", "restricted_literature_file",
        )
    }


# --- the offer ----------------------------------------------------------------


@pytest.mark.parametrize("case", sorted(OVERLAPS))
def test_an_overlapping_paper_is_offered_against_the_held_paper_and_never_added(
    tmp_path: Path, case: str
) -> None:
    """X1, both cases, and each with the incoming paper keyed like a held one:
    every overlap is an `overlap:` choice with no default, and neither the
    papers nor their notes are written or offered as additions."""
    share, mine, _, checkpoint = _setup(tmp_path, case)

    preview = share.preview_pull(mine, checkpoint)

    side = preview.plan.sources[0]
    offered = {
        choice_id: choice for choice_id, choice in preview.plan.choices.items()
        if choice.kind == "overlap"
    }
    assert set(offered) == {_overlap(paper_id, held) for paper_id, held in OVERLAPS[case]}
    for (paper_id, held) in OVERLAPS[case]:
        choice = offered[_overlap(paper_id, held)]
        assert choice.unit.unit_id == paper_id and choice.related.unit_id == held
        assert choice.options == ("workspace", side) and choice.selected is None
    assert set(preview.plan.unresolved) == set(offered)
    assert preview.plan.choices.keys() == offered.keys()
    assert _paper_writes(preview.plan) == {} and preview.plan.deletions == ()


@pytest.mark.parametrize("journal_policy", ["buildable", "do_not_build"])
def test_the_overlap_is_offered_across_the_two_literature_families(
    tmp_path: Path, journal_policy: str
) -> None:
    """The journal version overlaps the held paper whichever family holds it,
    and its choice names the family it sits in there."""
    share, mine, _, checkpoint = _setup(tmp_path, "many_to_one", journal_policy=journal_policy)

    preview = share.preview_pull(mine, checkpoint)

    journal = preview.plan.choices[_overlap(f"doi:{DOI}", f"texkey:{TEXKEY}")]
    assert journal.unit.family == literature_entry.FAMILY_BY_POLICY[journal_policy]
    assert journal.related.family == "literature_entry"
    assert _paper_writes(preview.plan) == {}


# --- rejecting ----------------------------------------------------------------


@pytest.mark.parametrize("case", sorted(OVERLAPS))
def test_a_rejection_leaves_the_held_papers_as_they_are(tmp_path: Path, case: str) -> None:
    """Rejecting every overlap installs nothing about the papers: each held
    paper keeps its identifiers, its note, its relevance and its tags, and the
    draft records each incoming paper rejected."""
    share, mine, _, checkpoint = _setup(tmp_path, case)
    before = _held(mine)
    preview = share.preview_pull(mine, checkpoint)

    share.pull(mine, checkpoint, {choice_id: "workspace" for choice_id in preview.plan.unresolved})

    assert _held(mine) == before
    (pending,) = share.draft(mine).pending_sources
    assert {
        unit.unit.unit_id: unit.disposition for unit in pending.units
        if unit.unit.family.endswith("literature_entry")
    } == {paper_id: "rejected" for paper_id, _ in OVERLAPS[case]}


# --- taking -------------------------------------------------------------------


def test_taking_the_preprint_writes_it_as_the_held_papers_version(tmp_path: Path) -> None:
    """Many-to-one: the preprint taken as the held paper's version is that
    paper's statement under its own identity and identifiers; its note, which
    collides with the held paper's, is decided as the side's copy of that note.
    The rejected journal version writes nothing, and no row merges."""
    share, mine, _, checkpoint = _setup(tmp_path, "many_to_one")
    preview = share.preview_pull(mine, checkpoint)
    side = preview.plan.sources[0]
    held = f"texkey:{TEXKEY}"
    answers = {
        _overlap(f"arxiv:{ARXIV}", held): side,
        _overlap(f"doi:{DOI}", held): "workspace",
    }

    answered = operations.apply_preview(mine, mine.paths, preview, answers)

    assert answered is not None
    note = f'unit:research_file:[{{"kind":"paper_dir","paper":"{held}"}},"read.md"]'
    assert answered.plan.unresolved == (note,)
    assert answered.plan.choices[note].kind == "alternatives"
    version = answered.plan.writes[f"literature_entry:{held}"]
    assert version["identity"] == held and version["identifiers"] == WHOLE
    assert version["relevance"] == "preprint" and version["tags"] == ["p"]

    assert operations.apply_preview(mine, mine.paths, answered, {note: side}) is None
    (row,) = _held(mine)
    assert row["identifiers"] == WHOLE
    assert (row["relevance"], row["tags"]) == ("preprint", ["p"])
    assert row["files"] == {"read.md": "PREPRINT-NOTE"}
    (pending,) = share.draft(mine).pending_sources
    decided = {unit.unit.unit_id: unit.disposition for unit in pending.units}
    assert decided[f"arxiv:{ARXIV}"] == "retained" and decided[f"doi:{DOI}"] == "rejected"


def test_a_take_and_its_siblings_rejection_survive_a_refresh(tmp_path: Path) -> None:
    """§ Preview validity: a refresh over unchanged inputs reuses every answer.
    The take re-reads the side with its paper as the held paper's version; the
    inputs are bound as the plan compared them before any answer, so the take,
    the sibling's rejection and the answer to the note the take raised are all
    kept."""
    share, mine, _, checkpoint = _setup(tmp_path, "many_to_one")
    preview = share.preview_pull(mine, checkpoint)
    side = preview.plan.sources[0]
    held = f"texkey:{TEXKEY}"
    note = f'unit:research_file:[{{"kind":"paper_dir","paper":"{held}"}},"read.md"]'
    answers = {
        _overlap(f"arxiv:{ARXIV}", held): side,
        _overlap(f"doi:{DOI}", held): "workspace",
    }
    resolved = operations.resolve_preview(mine, mine.paths, preview, answers)
    assert resolved.plan.unresolved == (note,)
    resolved = operations.resolve_preview(mine, mine.paths, resolved, {**answers, note: side})
    assert resolved.plan.unresolved == ()

    refreshed = operations.refresh_preview(mine, mine.paths, resolved)

    assert refreshed.choices == {**answers, note: side}
    assert refreshed.plan.unresolved == ()
    assert refreshed.inputs == resolved.inputs


def test_taking_the_merged_paper_carries_the_identifiers_no_other_paper_holds(
    tmp_path: Path,
) -> None:
    """One-to-many (ruling R69): the incoming paper taken as the journal
    version's version carries the texkey, which no workspace paper holds, and
    leaves out the arxiv id, which the preprint row holds; each choice names
    what a take would leave out. The row's key and folder follow the texkey,
    the notes with them, and the preprint row is untouched."""
    share, mine, _, checkpoint = _setup(tmp_path, "one_to_many")
    preview = share.preview_pull(mine, checkpoint)
    side = preview.plan.sources[0]
    incoming = f"texkey:{TEXKEY}"
    onto_preprint, onto_journal = _overlap(incoming, f"arxiv:{ARXIV}"), _overlap(incoming, f"doi:{DOI}")
    assert preview.plan.choices[onto_preprint].fields == ("identifiers.doi",)
    assert preview.plan.choices[onto_journal].fields == ("identifiers.arxiv_id",)
    answers = {onto_preprint: "workspace", onto_journal: side}
    answered = operations.apply_preview(mine, mine.paths, preview, answers)
    assert answered is not None
    note = f'unit:research_file:[{{"kind":"paper_dir","paper":"doi:{DOI}"}},"read.md"]'
    assert answered.plan.unresolved == (note,)
    version = answered.plan.writes[f"literature_entry:doi:{DOI}"]
    assert version["identifiers"] == {"inspire_texkey": TEXKEY, "doi": DOI}
    assert version["identity"] == incoming

    assert operations.apply_preview(mine, mine.paths, answered, {note: "keep_both"}) is None

    preprint, journal = _held(mine)
    assert preprint == {
        "identifiers": PREPRINT, "relevance": "my preprint", "tags": ["mp"],
        "files": {"read.md": "MY-PREPRINT-NOTE"},
        "notes": [f"literature/{ARXIV}/read.md"],
    }
    assert journal["identifiers"] == {"inspire_texkey": TEXKEY, "doi": DOI}
    assert (journal["relevance"], journal["tags"]) == ("theirs", ["t"])
    folder = mine.find_paper(JOURNAL)["folder"]
    assert folder == "Ada_2025"
    assert journal["files"]["read.md"] == "MY-JOURNAL-NOTE"
    assert "THEIR-NOTE" in journal["files"].values()
    assert all(path.startswith(f"literature/{folder}/") for path in journal["notes"])
    assert not (mine.paths.literature_dir / "10.1_x").exists()


def test_a_later_change_to_a_taken_papers_kept_note_reaches_its_copy(tmp_path: Path) -> None:
    """The taken preprint's note, kept both beside the workspace's, is changed
    by the collaborator: taken again, the change is an update of the kept copy
    with no further choice, and the workspace's own note stands (ruling R36)."""
    share, mine, theirs, first = _setup(tmp_path, "many_to_one")
    held = f"texkey:{TEXKEY}"
    choice = _overlap(f"arxiv:{ARXIV}", held)
    preview = share.preview_pull(mine, first)
    side = preview.plan.sources[0]
    answered = operations.apply_preview(
        mine, mine.paths, preview, {choice: side, _overlap(f"doi:{DOI}", held): "workspace"}
    )
    assert answered is not None
    (note,) = answered.plan.unresolved
    assert operations.apply_preview(mine, mine.paths, answered, {note: "keep_both"}) is None
    (row,) = _held(mine)
    (kept,) = [name for name in row["files"] if name != "read.md"]
    write(theirs, f"literature/{theirs.find_paper(PREPRINT)['folder']}/read.md", "PREPRINT-NOTE v2")
    second = share.push(theirs, ("restricted_literature",))

    again = share.preview_pull(mine, second)

    assert again.plan.unresolved == (choice,)
    assert operations.apply_preview(
        mine, mine.paths, again, {choice: again.plan.sources[0]}
    ) is None
    (row,) = _held(mine)
    assert row["files"] == {"read.md": "MY-NOTE", kept: "PREPRINT-NOTE v2"}
    # The note continued the kept copy, recorded under the preprint it came from.
    records = {pending.source_checkpoint: pending for pending in share.draft(mine).pending_sources}
    ((unit, disposition, events),) = [
        (unit.unit.unit_id, unit.disposition, unit.events) for unit in records[second].units
    ]
    assert (unit, disposition) == (f"arxiv:{ARXIV}", "retained")
    ((kind, source_ref, local_ref),) = [(e.kind, e.source_ref, e.local_ref) for e in events]
    assert kind == "substitution"
    assert source_ref == f'[{{"kind":"paper_dir","paper":"arxiv:{ARXIV}"}},"read.md"]'
    assert local_ref == f'[{{"kind":"paper_dir","paper":"{held}"}},"{kept}"]'


def test_a_rejected_paper_keyed_like_the_held_one_is_recorded_rejected(tmp_path: Path) -> None:
    """The preprint carries the held paper's own identity: rejecting it while
    taking the journal version records the preprint rejected and the journal
    version retained, each under its own identity."""
    share, mine, _, checkpoint = _setup(tmp_path, "many_to_one_same_key")
    preview = share.preview_pull(mine, checkpoint)
    side = preview.plan.sources[0]
    held = f"arxiv:{ARXIV}"
    answered = operations.apply_preview(mine, mine.paths, preview, {
        _overlap(f"arxiv:{ARXIV}", held): "workspace", _overlap(f"doi:{DOI}", held): side,
    })
    assert answered is not None
    assert operations.apply_preview(
        mine, mine.paths, answered, {choice_id: side for choice_id in answered.plan.unresolved}
    ) is None

    (pending,) = share.draft(mine).pending_sources
    assert {
        unit.unit.unit_id: unit.disposition for unit in pending.units
        if unit.unit.family.endswith("literature_entry")
    } == {f"arxiv:{ARXIV}": "rejected", f"doi:{DOI}": "retained"}


def test_no_overlap_is_offered_against_a_held_paper_the_scope_omits(tmp_path: Path) -> None:
    """A collaborators origin omits restricted literature: the workspace's paper,
    marked do-not-build, supplies no comparison value, so the incoming papers
    overlapping it are neither offered nor written, and nothing is recorded."""
    share = Share(tmp_path, audience="collaborators")
    mine, theirs = share.workspace("mine"), share.workspace("theirs")
    _paper(mine, WHOLE, note="MY-NOTE", relevance="mine", tag="m", build_policy="do_not_build")
    _paper(theirs, PREPRINT, note="PREPRINT-NOTE", relevance="preprint", tag="p")
    _paper(theirs, JOURNAL, note="JOURNAL-NOTE", relevance="journal", tag="j")
    checkpoint = share.push(theirs, ())
    before = _held(mine)

    preview = share.preview_pull(mine, checkpoint)

    assert preview.plan.choices == {} and _paper_writes(preview.plan) == {}
    share.pull(mine, checkpoint)
    assert _held(mine) == before
    (pending,) = share.draft(mine).pending_sources
    assert not [unit for unit in pending.units if unit.unit.family.endswith("literature_entry")]


def test_a_taken_version_is_the_statement_whatever_the_comparison(tmp_path: Path) -> None:
    """A paper taken again after it changed is the held paper's statement with
    no further offer, and its note, unchanged since the comparison state, leaves
    the workspace's local edit of the note standing."""
    share, mine, theirs, first = _setup(tmp_path, "many_to_one")
    held = f"texkey:{TEXKEY}"
    preview = share.preview_pull(mine, first)
    side = preview.plan.sources[0]
    answered = operations.apply_preview(mine, mine.paths, preview, {
        _overlap(f"arxiv:{ARXIV}", held): side, _overlap(f"doi:{DOI}", held): "workspace",
    })
    assert answered is not None
    (note,) = answered.plan.unresolved
    assert operations.apply_preview(mine, mine.paths, answered, {note: side}) is None
    folder = mine.find_paper(WHOLE)["folder"]
    write(mine, f"literature/{folder}/read.md", "MY-EDIT")
    theirs.update_paper(PREPRINT, relevance="preprint, revised", actor="human")
    second = share.push(theirs, ("restricted_literature",))

    preview = share.preview_pull(mine, second)

    choice = _overlap(f"arxiv:{ARXIV}", held)
    assert preview.plan.unresolved == (choice,)
    share.pull(mine, second, {choice: preview.plan.sources[0]})
    (row,) = _held(mine)
    assert row["relevance"] == "preprint, revised"
    assert row["files"] == {"read.md": "MY-EDIT"}


# --- conflicting answers --------------------------------------------------------


@pytest.mark.parametrize("case", ["many_to_one", "one_to_many"])
def test_two_takes_conflict_and_neither_applies(tmp_path: Path, case: str) -> None:
    """Two papers taken as one paper's version, or one paper as two papers':
    neither answer applies, both stay offered with no selection, and the plan
    names them as one set. Answering one of them otherwise settles the other."""
    share, mine, _, checkpoint = _setup(tmp_path, case)
    preview = share.preview_pull(mine, checkpoint)
    side = preview.plan.sources[0]
    ids = sorted(preview.plan.unresolved)
    assert ids == sorted(_overlap(paper_id, held) for paper_id, held in OVERLAPS[case])

    plan = apply_choices(preview.plan, {choice_id: side for choice_id in ids})

    assert plan.conflicts == (tuple(ids),)
    assert sorted(plan.unresolved) == ids
    assert all(plan.choices[choice_id].selected is None for choice_id in ids)
    assert _paper_writes(plan) == {}

    settled = apply_choices(plan, {ids[1]: "workspace"})
    assert settled.conflicts == ()
    assert settled.choices[ids[0]].selected == side
    assert settled.choices[ids[1]].selected == "workspace"


# --- history --------------------------------------------------------------------


def test_an_unchanged_overlapping_paper_is_not_offered_again(tmp_path: Path) -> None:
    """Once considered, an overlapping paper the comparison state sets apart
    unchanged is not offered again: the rejection stands. A change to one of
    the two offers that one alone."""
    share, mine, theirs, first = _setup(tmp_path, "many_to_one")
    preview = share.preview_pull(mine, first)
    share.pull(mine, first, {choice_id: "workspace" for choice_id in preview.plan.unresolved})
    before = _held(mine)
    again = share.push(theirs, ("restricted_literature",))

    repeated = share.preview_pull(mine, again)

    assert repeated.plan.choices == {} and _paper_writes(repeated.plan) == {}
    theirs.update_paper(JOURNAL, relevance="journal, revised", actor="human")
    changed = share.push(theirs, ("restricted_literature",))
    offered = share.preview_pull(mine, changed)
    assert offered.plan.unresolved == (_overlap(f"doi:{DOI}", f"texkey:{TEXKEY}"),)
    assert _held(mine) == before


# --- Move Base ------------------------------------------------------------------


def _split_target(tmp_path: Path, held_ids: Mapping[str, str], *, local_edit: bool):
    """A workspace whose paper its base holds, and a target holding the
    preprint and the journal version apart."""
    share = Share(tmp_path, audience="personal")
    mine, theirs = share.workspace("mine"), share.workspace("theirs")
    _paper(mine, held_ids, note="MY-NOTE", relevance="mine", tag="m")
    share.push(mine, ())
    if local_edit:
        mine.update_paper(PREPRINT, relevance="mine, edited", actor="human")
    _paper(theirs, PREPRINT, note="PREPRINT-NOTE", relevance="preprint", tag="p")
    _paper(theirs, JOURNAL, note="JOURNAL-NOTE", relevance="journal", tag="j")
    return share, mine, theirs, share.push(theirs, ())


@pytest.mark.parametrize("held_ids", [WHOLE, BOTH], ids=["other-key", "same-key"])
def test_a_clean_move_base_adopts_the_target_papers(
    tmp_path: Path, held_ids: Mapping[str, str]
) -> None:
    """The workspace's paper is not local work, so the Move Base adopts the
    target's reading (ruling R68): no choice is offered, the held paper goes,
    and the preprint and the journal version are installed, each with its note
    placed in its own folder, whether or not one carries the held paper's
    identity."""
    share, mine, theirs, target = _split_target(tmp_path, held_ids, local_edit=False)

    preview = share.preview_move_base(mine, target)

    assert preview.plan.choices == {}
    share.move_base(mine, target)
    assert _held(mine) == _held(theirs)
    assert share.draft(mine).base_checkpoint == target


def _note(store: OpenPhysicsStore, identifiers: Mapping[str, str], name: str, body: str) -> None:
    """One more note file, with its row, beside a paper the store holds."""
    row = store.find_paper(dict(identifiers))
    relative = f"literature/{row['folder']}/{name}"
    write(store, relative, body)
    store.insert_paper_note(paper_id=int(row["paper_id"]), author_role="digester", file_path=relative)


@pytest.mark.parametrize("shape", ["renamed-note", "extra-note", "other-key", "other-key-orphan"])
def test_a_clean_move_base_finishes_whatever_the_held_paper_notes(
    tmp_path: Path, shape: str
) -> None:
    """The adopted target paper carries the deleted held paper's identifier and
    the held paper holds a note the target lacks: the install finishes, the
    result is the target's, and a deletion names the held paper's own note
    alone, so a file of the same name in the adopted paper's folder stands."""
    share = Share(tmp_path, audience="personal")
    mine, theirs = share.workspace("mine"), share.workspace("theirs")
    held = {"arxiv_id": ARXIV, "doi": DOI}
    if shape == "renamed-note":
        row = paper(mine, held, relevance="mine", tags=["m"])
        _note(mine, held, "mine.md", "MY-NOTE")
    else:
        _paper(mine, held, note="MY-NOTE", relevance="mine", tag="m")
        _note(mine, held, "extra.md" if shape == "extra-note" else "mine.md", "MY-OTHER-NOTE")
    share.push(mine, ())
    preprint = PREPRINT if shape in ("renamed-note", "extra-note") else {"inspire_texkey": "T:2025", "arxiv_id": ARXIV}
    _paper(theirs, preprint, note="PREPRINT-NOTE", relevance="preprint", tag="p")
    _paper(theirs, JOURNAL, note="JOURNAL-NOTE", relevance="journal", tag="j")
    target = share.push(theirs, ())
    if shape == "other-key-orphan":
        write(mine, "literature/T_2025/mine.md", "ORPHAN")

    preview = share.preview_move_base(mine, target)

    assert preview.plan.choices == {}
    share.move_base(mine, target)
    assert mine.get_sharing_install_state() is None
    if shape == "other-key-orphan":
        orphan = mine.paths.literature_dir / "T_2025" / "mine.md"
        assert orphan.read_text(encoding="utf-8") == "ORPHAN"
        orphan.unlink()
    assert _held(mine) == _held(theirs)


def test_a_later_take_of_another_paper_meets_the_workspaces_own_note(tmp_path: Path) -> None:
    """The preprint was taken and its note kept both; later the journal version
    is taken as the same paper's version. Its note continues nothing here, so
    it is offered against the workspace's own note, never against the
    preprint's kept copy, and no substitution is recorded for it (ruling R36)."""
    share, mine, theirs, first = _setup(tmp_path, "many_to_one")
    held = f"texkey:{TEXKEY}"
    take_preprint, take_journal = _overlap(f"arxiv:{ARXIV}", held), _overlap(f"doi:{DOI}", held)
    preview = share.preview_pull(mine, first)
    side = preview.plan.sources[0]
    answered = operations.apply_preview(
        mine, mine.paths, preview, {take_preprint: side, take_journal: "workspace"}
    )
    assert answered is not None
    (note,) = answered.plan.unresolved
    assert operations.apply_preview(mine, mine.paths, answered, {note: "keep_both"}) is None
    (row,) = _held(mine)
    (kept,) = [name for name in row["files"] if name != "read.md"]
    theirs.update_paper(JOURNAL, relevance="journal, revised", actor="human")
    write(theirs, f"literature/{theirs.find_paper(JOURNAL)['folder']}/read.md", "JOURNAL-NOTE v2")
    second = share.push(theirs, ("restricted_literature",))

    later = share.preview_pull(mine, second)
    side = later.plan.sources[0]
    raised = operations.apply_preview(mine, mine.paths, later, {take_journal: side})

    assert raised is not None
    own = f'unit:research_file:[{{"kind":"paper_dir","paper":"{held}"}},"read.md"]'
    assert raised.plan.unresolved == (own,)
    assert operations.apply_preview(mine, mine.paths, raised, {own: side}) is None
    (row,) = _held(mine)
    assert row["files"] == {"read.md": "JOURNAL-NOTE v2", kept: "PREPRINT-NOTE"}
    records = {pending.source_checkpoint: pending for pending in share.draft(mine).pending_sources}
    assert [
        (unit.unit.unit_id, unit.disposition, unit.events) for unit in records[second].units
    ] == [(f"doi:{DOI}", "retained", ())]


def test_a_revisit_reopens_a_taken_notes_keep_both(tmp_path: Path) -> None:
    """A Revisit of the checkpoint whose preprint was taken, its note kept both:
    taken again, the note's decision is offered again against the workspace's
    own note, and keeping both keeps the copy already kept (ruling R41)."""
    share, mine, _, first = _setup(tmp_path, "many_to_one")
    held = f"texkey:{TEXKEY}"
    take_preprint, take_journal = _overlap(f"arxiv:{ARXIV}", held), _overlap(f"doi:{DOI}", held)
    preview = share.preview_pull(mine, first)
    side = preview.plan.sources[0]
    answered = operations.apply_preview(
        mine, mine.paths, preview, {take_preprint: side, take_journal: "workspace"}
    )
    assert answered is not None
    (note,) = answered.plan.unresolved
    assert operations.apply_preview(mine, mine.paths, answered, {note: "keep_both"}) is None
    before = _held(mine)

    revisit = share.preview_pull(mine, first, revisit=True)
    reopened = operations.apply_preview(
        mine, mine.paths, revisit, {take_preprint: side, take_journal: "workspace"}
    )

    assert reopened is not None and reopened.plan.unresolved == (note,)
    assert "keep_both" in reopened.plan.choices[note].options
    assert operations.apply_preview(mine, mine.paths, reopened, {note: "keep_both"}) is None
    assert _held(mine) == before


def test_a_taken_note_at_an_identity_another_lineage_continues_takes_a_fresh_one(
    tmp_path: Path,
) -> None:
    """The preprint was taken and its note kept both; a Revisit answered with
    the workspace's copy makes the workspace's own note continue the
    preprint's (ruling R41). The journal version, taken later, brings a note of
    the same name that continues nothing here: it takes a fresh identity beside
    the workspace's note rather than being compared with it (ruling R36)."""
    share, mine, theirs, first = _setup(tmp_path, "many_to_one")
    held = f"texkey:{TEXKEY}"
    take_preprint, take_journal = _overlap(f"arxiv:{ARXIV}", held), _overlap(f"doi:{DOI}", held)
    preview = share.preview_pull(mine, first)
    side = preview.plan.sources[0]
    takes = {take_preprint: side, take_journal: "workspace"}
    answered = operations.apply_preview(mine, mine.paths, preview, takes)
    assert answered is not None
    (note,) = answered.plan.unresolved
    assert operations.apply_preview(mine, mine.paths, answered, {note: "keep_both"}) is None
    reopened = operations.apply_preview(
        mine, mine.paths, share.preview_pull(mine, first, revisit=True), takes
    )
    assert reopened is not None and reopened.plan.unresolved == (note,)
    assert operations.apply_preview(mine, mine.paths, reopened, {note: "workspace"}) is None
    assert _held(mine)[0]["files"] == {"read.md": "MY-NOTE"}
    theirs.update_paper(JOURNAL, relevance="journal, revised", actor="human")
    write(theirs, f"literature/{theirs.find_paper(JOURNAL)['folder']}/read.md", "JOURNAL-NOTE v2")
    second = share.push(theirs, ("restricted_literature",))

    later = share.preview_pull(mine, second)
    side = later.plan.sources[0]
    raised = operations.apply_preview(mine, mine.paths, later, {take_journal: side})

    journal_note = f'[{{"kind":"paper_dir","paper":"doi:{DOI}"}},"read.md"]'
    assert raised is not None
    (fresh,) = raised.plan.unresolved
    assert fresh.startswith(f"unit:research_file:{journal_note}@")
    assert operations.apply_preview(mine, mine.paths, raised, {fresh: side}) is None
    (row,) = _held(mine)
    (beside,) = [name for name in row["files"] if name != "read.md"]
    assert row["files"] == {"read.md": "MY-NOTE", beside: "JOURNAL-NOTE v2"}
    records = {pending.source_checkpoint: pending for pending in share.draft(mine).pending_sources}
    ((unit, disposition, events),) = [
        (unit.unit.unit_id, unit.disposition, unit.events) for unit in records[second].units
    ]
    assert (unit, disposition) == (f"doi:{DOI}", "retained")
    assert [(e.kind, e.source_ref, e.local_ref) for e in events] == [(
        "substitution", journal_note, f'[{{"kind":"paper_dir","paper":"{held}"}},"{beside}"]'
    )]


def test_a_move_base_reads_its_comparison_states_through_the_take(tmp_path: Path) -> None:
    """The workspace's base is its own push. A Pull took the preprint as its
    paper's version and kept both of the note; the Move Base onto the
    collaborator's revision of that note takes the preprint again. The pending
    Pull, a comparison state setting the preprint apart against the same paper,
    reads it through the take, so the revision is an update of the kept copy;
    the paper's notes are the pending Pull's material, decided against it, so
    the workspace's own note stands as that Pull left it (ruling R28)."""
    share = Share(tmp_path, audience="personal")
    mine, theirs = share.workspace("mine"), share.workspace("theirs")
    _paper(mine, WHOLE, note="MY-NOTE", relevance="mine", tag="m")
    _paper(theirs, PREPRINT, note="PREPRINT-NOTE", relevance="preprint", tag="p")
    _paper(theirs, JOURNAL, note="JOURNAL-NOTE", relevance="journal", tag="j")
    share.push(mine, ())
    first = share.push(theirs, ())
    held = f"texkey:{TEXKEY}"
    take_preprint, take_journal = _overlap(f"arxiv:{ARXIV}", held), _overlap(f"doi:{DOI}", held)
    preview = share.preview_pull(mine, first)
    answered = operations.apply_preview(
        mine, mine.paths, preview, {take_preprint: preview.plan.sources[0], take_journal: "workspace"}
    )
    assert answered is not None
    (note,) = answered.plan.unresolved
    assert operations.apply_preview(mine, mine.paths, answered, {note: "keep_both"}) is None
    (kept,) = [name for name in _held(mine)[0]["files"] if name != "read.md"]
    theirs.update_paper(PREPRINT, relevance="preprint, revised", actor="human")
    write(theirs, f"literature/{theirs.find_paper(PREPRINT)['folder']}/read.md", "PREPRINT-NOTE v2")
    target = share.push(theirs, ())

    moving = share.preview_move_base(mine, target)
    side = moving.plan.sources[0]

    # The take is the only decision: the copy is written and the workspace's
    # own note is no removal.
    assert moving.plan.unresolved == (take_preprint,)
    assert operations.apply_preview(mine, mine.paths, moving, {take_preprint: side}) is None
    assert _held(mine)[0]["files"] == {"read.md": "MY-NOTE", kept: "PREPRINT-NOTE v2"}


@pytest.mark.parametrize("note_changed", [False, True], ids=["plain", "note"])
def test_a_move_base_reads_its_base_through_the_take(tmp_path: Path, note_changed: bool) -> None:
    """The base set the target's papers apart against a paper merged here since:
    taking the target's preprint as that paper's version reads the base's
    preprint the same way, so the base's note under the paper, which the
    workspace no longer holds, is a recognized removal, deleted by default
    where the target left it as the base had it and open where it changed."""
    share = Share(tmp_path, audience="personal")
    mine, theirs = share.workspace("mine"), share.workspace("theirs")
    _paper(theirs, PREPRINT, note="PREPRINT-NOTE", relevance="preprint", tag="p")
    _paper(theirs, JOURNAL, note="JOURNAL-NOTE", relevance="journal", tag="j")
    share.move_base(mine, share.push(theirs, ()))
    mine.upsert_paper_metadata({**WHOLE, "title": "A paper", "relevance": "merged"}, actor="human")
    theirs.update_paper(PREPRINT, relevance="preprint, revised", actor="human")
    if note_changed:
        write(theirs, f"literature/{theirs.find_paper(PREPRINT)['folder']}/read.md", "PREPRINT-NOTE v2")
    target = share.push(theirs, ())
    preview = share.preview_move_base(mine, target)
    side = preview.plan.sources[0]
    held = f"texkey:{TEXKEY}"
    # The journal version is as the base had it, so only the preprint is offered.
    assert preview.plan.unresolved == (_overlap(f"arxiv:{ARXIV}", held),)

    plan = apply_choices(preview.plan, {_overlap(f"arxiv:{ARXIV}", held): side})

    removal = f'removal:research_file:[{{"kind":"paper_dir","paper":"{held}"}},"read.md"]'
    assert removal in plan.choices
    assert plan.choices[removal].selected == (None if note_changed else "deleted")
    assert not any(key.startswith("research_file:") for key in plan.writes)


def test_a_move_base_with_local_work_offers_the_target_papers(tmp_path: Path) -> None:
    """The workspace changed its paper since the base: it is the user's own
    work, so the target's papers are offered against it, and a rejection
    keeps it as the workspace holds it."""
    share, mine, _, target = _split_target(tmp_path, WHOLE, local_edit=True)
    before = _held(mine)

    preview = share.preview_move_base(mine, target)

    held = f"texkey:{TEXKEY}"
    assert set(preview.plan.choices) == {
        _overlap(f"arxiv:{ARXIV}", held), _overlap(f"doi:{DOI}", held)
    }
    assert _paper_writes(preview.plan) == {} and preview.plan.deletions == ()
    share.move_base(mine, target, {choice_id: "workspace" for choice_id in preview.plan.unresolved})
    assert _held(mine) == before


def test_a_move_base_with_local_work_takes_a_target_paper_as_its_version(tmp_path: Path) -> None:
    """Taking the target's preprint as the changed paper's version: the
    statement is the version's, the row keeps its identifiers, and the take
    raises no further choice: the record of the local edit, which the target
    lacks, stays in the log (ruling R73)."""
    share, mine, _, target = _split_target(tmp_path, WHOLE, local_edit=True)
    preview = share.preview_move_base(mine, target)
    side = preview.plan.sources[0]
    held = f"texkey:{TEXKEY}"

    assert operations.apply_preview(mine, mine.paths, preview, {
        _overlap(f"arxiv:{ARXIV}", held): side, _overlap(f"doi:{DOI}", held): "workspace",
    }) is None

    (row,) = _held(mine)
    assert row["identifiers"] == WHOLE
    assert (row["relevance"], row["tags"]) == ("preprint", ["p"])
    assert row["files"] == {"read.md": "PREPRINT-NOTE"}
    assert share.draft(mine).base_checkpoint == target


# --- a paper's identity under its records ---------------------------------------

#: The collaborator's preprint, carrying an INSPIRE texkey the workspace's paper lacks.
KEYED_PREPRINT = {"inspire_texkey": "T:2025", "arxiv_id": ARXIV}
RAISED = "texkey:T:2025"


def _raised_key(tmp_path: Path):
    """The workspace holds ``BOTH``, keyed by its arXiv id; Pull C1 takes the
    keyed preprint as its version, rejects the journal version and keeps both
    of the note. The take carries the texkey, so the install raises the
    paper's key (ruling R69) after the note was kept under the old one."""
    share = Share(tmp_path, audience="personal")
    mine, theirs = share.workspace("mine"), share.workspace("theirs")
    _paper(mine, BOTH, note="MY-NOTE", relevance="mine", tag="m")
    _paper(theirs, KEYED_PREPRINT, note="PREPRINT-NOTE", relevance="preprint", tag="p")
    _paper(theirs, JOURNAL, note="JOURNAL-NOTE", relevance="journal", tag="j")
    first = share.push(theirs, ())
    held = f"arxiv:{ARXIV}"
    preview = share.preview_pull(mine, first)
    answered = operations.apply_preview(mine, mine.paths, preview, {
        _overlap(RAISED, held): preview.plan.sources[0], _overlap(f"doi:{DOI}", held): "workspace",
    })
    assert answered is not None
    (note,) = answered.plan.unresolved
    assert operations.apply_preview(mine, mine.paths, answered, {note: "keep_both"}) is None
    (row,) = _held(mine)
    assert row["identifiers"] == {"inspire_texkey": "T:2025", **BOTH}
    (kept,) = [name for name in row["files"] if name != "read.md"]
    return share, mine, theirs, first, kept


def test_a_later_change_reaches_a_kept_copy_under_the_raised_key(tmp_path: Path) -> None:
    """The record names the kept copy under the key the paper had when it was
    kept; read through the identifier it names, it is the copy the paper holds
    under its raised key, so the collaborator's later change to the note is an
    update of that copy (ruling R36)."""
    share, mine, theirs, _, kept = _raised_key(tmp_path)
    write(theirs, f"literature/{theirs.find_paper(KEYED_PREPRINT)['folder']}/read.md", "PREPRINT-NOTE v2")
    second = share.push(theirs, ())
    take = _overlap(RAISED, RAISED)

    preview = share.preview_pull(mine, second)
    side = preview.plan.sources[0]

    assert preview.plan.unresolved == (take,)
    copy = f'[{{"kind":"paper_dir","paper":"{RAISED}"}},"{kept}"]'
    choice = apply_choices(preview.plan, {take: side}).choices[f"unit:research_file:{copy}"]
    assert (choice.kind, choice.selected) == ("update", side)
    assert operations.apply_preview(mine, mine.paths, preview, {take: side}) is None
    (row,) = _held(mine)
    assert row["files"] == {"read.md": "MY-NOTE", kept: "PREPRINT-NOTE v2"}
    records = {pending.source_checkpoint: pending for pending in share.draft(mine).pending_sources}
    assert [
        (unit.unit.unit_id, unit.disposition, [(e.source_ref, e.local_ref) for e in unit.events])
        for unit in records[second].units
    ] == [(RAISED, "retained", [(f'[{{"kind":"paper_dir","paper":"{RAISED}"}},"read.md"]', copy)])]


@pytest.mark.parametrize("answer", ["keep_both", "workspace"])
def test_a_revisit_decides_a_kept_copy_under_the_raised_key(tmp_path: Path, answer: str) -> None:
    """A Revisit of the checkpoint offers the note again (ruling R41) beside the
    copy the paper holds under its raised key, which the user has edited:
    keeping both leaves that copy as it stands, with no second one, and the
    workspace's answer removes it."""
    share, mine, _, first, kept = _raised_key(tmp_path)
    write(mine, f"literature/{mine.find_paper(BOTH)['folder']}/{kept}", "MY-EDIT-OF-KEPT")
    revisit = share.preview_pull(mine, first, revisit=True)
    side = revisit.plan.sources[0]

    reopened = operations.apply_preview(mine, mine.paths, revisit, {
        _overlap(RAISED, RAISED): side, _overlap(f"doi:{DOI}", RAISED): "workspace",
    })

    note = f'unit:research_file:[{{"kind":"paper_dir","paper":"{RAISED}"}},"read.md"]'
    assert reopened is not None and reopened.plan.unresolved == (note,)
    assert operations.apply_preview(mine, mine.paths, reopened, {note: answer}) is None
    (row,) = _held(mine)
    assert row["files"] == (
        {"read.md": "MY-NOTE", kept: "MY-EDIT-OF-KEPT"} if answer == "keep_both"
        else {"read.md": "MY-NOTE"}
    )


def test_a_one_to_one_paper_whose_key_an_install_raised_keeps_its_notes_lineage(
    tmp_path: Path,
) -> None:
    """No overlap: the collaborator's paper carries a texkey the workspace's
    lacks and matches it one to one. Answering the paper with the side merges
    the texkey, which raises the key, and the note is kept both; the
    collaborator's later change to it is an update of the kept copy under the
    raised key, never offered against the workspace's own note (ruling R36)."""
    share = Share(tmp_path, audience="personal")
    mine, theirs = share.workspace("mine"), share.workspace("theirs")
    keyed = {"inspire_texkey": TEXKEY, "doi": DOI}
    _paper(mine, JOURNAL, note="MY-NOTE", relevance="mine", tag="m")
    _paper(theirs, keyed, note="THEIR-NOTE", relevance="theirs", tag="t")
    preview = share.preview_pull(mine, share.push(theirs, ()))
    side = preview.plan.sources[0]
    note = f'unit:research_file:[{{"kind":"paper_dir","paper":"doi:{DOI}"}},"read.md"]'
    answers = {f"unit:literature_entry:doi:{DOI}": side, note: "keep_both"}
    assert set(preview.plan.unresolved) == set(answers)
    assert operations.apply_preview(mine, mine.paths, preview, answers) is None
    (row,) = _held(mine)
    assert row["identifiers"] == keyed
    (kept,) = [name for name in row["files"] if name != "read.md"]
    write(theirs, f"literature/{theirs.find_paper(keyed)['folder']}/read.md", "THEIR-NOTE v2")

    later = share.preview_pull(mine, share.push(theirs, ()))

    held = f"texkey:{TEXKEY}"
    choice = later.plan.choices[f'unit:research_file:[{{"kind":"paper_dir","paper":"{held}"}},"{kept}"]']
    assert later.plan.unresolved == ()
    assert (choice.kind, choice.selected) == ("update", later.plan.sources[0])
    assert operations.apply_preview(mine, mine.paths, later, {}) is None
    (row,) = _held(mine)
    assert row["files"] == {"read.md": "MY-NOTE", kept: "THEIR-NOTE v2"}


def test_a_collaborators_lineage_reads_through_the_paper_it_names(tmp_path: Path) -> None:
    """The collaborator keys the paper by a texkey the workspace's row lacks.
    Both pulled a third checkpoint's note; the collaborator kept it both beside
    its own note of that name, and its lineage names the kept copy under its
    own key. Read through the identifier it names, that copy continues the note
    the workspace took, and the collaborator's own note takes a fresh identity
    beside it (ruling R36)."""
    share = Share(tmp_path, audience="personal")
    mine, theirs, third = (share.workspace(name) for name in ("mine", "theirs", "third"))
    keyed = {"inspire_texkey": TEXKEY, "doi": DOI}
    _paper(third, keyed, note="THIRD-NOTE", relevance="third", tag="t")
    first = share.push(third, ())
    row = paper(mine, dict(JOURNAL), relevance="mine", tags=["m"], build_policy="buildable")
    write(mine, f"literature/{row['folder']}/mine.md", "MINE")
    # The workspace keeps its own statement, and so its key.
    share.pull(mine, first, {f"unit:literature_entry:doi:{DOI}": "workspace"})
    _paper(theirs, keyed, note="THEIR-NOTE", relevance="theirs", tag="t")
    preview = share.preview_pull(theirs, first)
    side = preview.plan.sources[0]
    answers = {
        choice_id: "keep_both" if "keep_both" in preview.plan.choices[choice_id].options else side
        for choice_id in preview.plan.unresolved
    }
    assert operations.apply_preview(theirs, theirs.paths, preview, answers) is None
    assert sorted(_held(theirs)[0]["files"].values()) == ["THEIR-NOTE", "THIRD-NOTE"]

    later = share.preview_pull(mine, share.push(theirs, ()))

    entry = f"unit:literature_entry:doi:{DOI}"
    assert later.plan.unresolved == (entry,)
    assert operations.apply_preview(mine, mine.paths, later, {entry: "workspace"}) is None
    (row,) = _held(mine)
    (beside,) = [name for name in row["files"] if name not in ("mine.md", "read.md")]
    assert row["files"] == {"mine.md": "MINE", "read.md": "THIRD-NOTE", beside: "THEIR-NOTE"}


# --- the install ----------------------------------------------------------------


def test_the_literature_install_refuses_a_paper_naming_two_rows(tmp_path: Path) -> None:
    """A published paper whose identifiers name two local papers is refused,
    naming the unit and both folders; neither row changes."""
    share = Share(tmp_path, audience="personal")
    mine, theirs = share.workspace("mine"), share.workspace("theirs")
    _paper(mine, PREPRINT, note="MY-PREPRINT-NOTE", relevance="my preprint", tag="mp")
    _paper(mine, JOURNAL, note="MY-JOURNAL-NOTE", relevance="my journal", tag="mj")
    _paper(theirs, WHOLE, note="THEIR-NOTE", relevance="theirs", tag="t")
    before = _held(mine)
    reading = CaptureContext(store=theirs, paths=theirs.paths, scope=())
    with theirs.read_transaction() as connection:
        published = literature_entry.FAMILY.serialize(
            replace(reading, connection=connection), f"texkey:{TEXKEY}"
        )

    with pytest.raises(ConflictError, match=r"literature_entry 'Ada:2025'.*2 papers"):
        mine.apply_shared_literature_entries([literature_entry.FAMILY.deserialize(published)])
    assert _held(mine) == before
