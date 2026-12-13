"""Structured Diff over two comparable states (sharing.md § Diff, § `diff.py`).

Each side is either the live workspace or a checkpoint materialized into this
installation's schema, read through the same serializers. The comparison rules
are the design's section 9: text exactly, unordered relationships as sets of
identities, meaningful order kept, and an omitted category yielding nothing.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.sharing import families
from openphysics.sharing.diff import (
    align_literature,
    changed_fields,
    comparable_workspace,
    diff_states,
    state_payloads,
)
from openphysics.sharing import history
from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.reconcile import plan_move_base, plan_pull
from openphysics.sharing.types import FileAnchor, FileDiff, OriginDraft, UnitDiff, UnitRef

from sharing_lab import Lab, goal, node, paper, record_directory, uid, write
from test_graph_family_round_trip import build_fixture
from test_history import decided, full, pending

pytestmark = pytest.mark.explicit_node_target


PERSONAL = ("main_agent", "preferences", "presentation", "restricted_literature", "user_notes")


def test_a_workspace_equals_its_own_checkpoint(tmp_path: Path) -> None:
    """Every family compares equal against the materialization of its capture.

    The fixture carries a unit of every graph family, so this holds the
    serializer, the bulk helpers and the comparison rules to one another: what
    a materialization re-serializes is what the workspace serializes.
    """
    lab = Lab(tmp_path)
    store = build_fixture(tmp_path / "workspace")
    write(store, "write-up/intro.tex", "\\section{Intro}")
    write(store, "user-notes/idea.md", "an idea")
    write(store, ".openphysics/main_agent/roadmap.md", "# Roadmap")
    record_directory(store, "calc.1_R1", {"run.py": "print(1)", "out/result.txt": "1"})
    write(store, "openphysics-imports/notes/a.md", "an import")
    store.set_onboarded_files(
        [{"import_id": "imp-1111111111111111", "path": "openphysics-imports/notes",
          "build_policy": "buildable", "origin": "/elsewhere"}]
    )
    paper(store, {"arxiv_id": "2501.00001"}, note="a buildable read")
    paper(store, {"doi": "10.1000/xyz"}, build_policy="do_not_build", note="a restricted read")
    scope = PERSONAL
    checkpoint = lab.publish(store, scope=scope)

    result = diff_states(lab.workspace(store, scope), lab.checkpoint(store, checkpoint))

    assert set(result.families) == set(families.FAMILY_REGISTRY)
    held = state_payloads(lab.workspace(store, scope))
    vacuous = {name for name in result.families if not held.get(name)}
    assert vacuous == {"workspace_bookkeeping"}
    differing = {
        name: (family.added, family.removed, family.changed)
        for name, family in result.families.items()
        if family.added or family.removed or family.changed
    }
    assert differing == {}
    assert result.families["node"].coverage == "compared"
    assert result.families["workspace_bookkeeping"].coverage == "omitted_both"
    assert result.left == "workspace"
    assert result.right.endswith(f":{checkpoint}")


def test_additions_removals_and_changes_are_named_with_their_fields(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    target = goal(store, "Horizon")
    kept = node(store, "KEPT", "S = A/4", target)
    gone = node(store, "GONE", "x", target)
    write(store, "write-up/intro.tex", "first")
    before = lab.publish(store)

    node(store, "KEPT", "S = A/4 + c", target, update=True)
    store.delete_node(label="GONE", actor="human")
    fresh = node(store, "FRESH", "y", target)
    write(store, "write-up/intro.tex", "second")
    write(store, "write-up/methods.tex", "new")

    result = diff_states(lab.checkpoint(store, before), lab.workspace(store))
    nodes = result.families["node"]
    assert nodes.added == (UnitRef("node", fresh),)
    assert nodes.removed == (UnitRef("node", gone),)
    changed = {diff.unit: diff.fields for diff in nodes.changed}
    assert "content" in changed[UnitRef("node", kept)]
    assert "label" not in changed[UnitRef("node", kept)]
    files = result.families["research_file"]
    project = FileAnchor(kind="project")
    assert files.added == (FileDiff("research_file", project, "write-up/methods.tex"),)
    assert files.changed == (FileDiff("research_file", project, "write-up/intro.tex"),)
    assert files.removed == ()


def test_unordered_relationships_compare_as_sets() -> None:
    """A top-level `live` list is a set of identities; other lists keep order."""
    assert changed_fields("node", {"dependencies": ["a", "b"]}, {"dependencies": ["b", "a"]}) == ()
    assert changed_fields("goal", {"dependencies": ["g1", "g2"]}, {"dependencies": ["g2", "g1"]}) == ()
    assert changed_fields("cluster_node", {"members": ["n1", "n2"]}, {"members": ["n2", "n1"]}) == ()
    assert changed_fields("node", {"dependencies": ["a"]}, {"dependencies": ["a", "b"]}) == ("dependencies",)
    # Stage product order is meaningful, and prose lists keep their order.
    first = {"node": "n1", "label_snapshot": "A", "sort_order": 0, "resolved_hash": None}
    second = {"node": "n2", "label_snapshot": "B", "sort_order": 1, "resolved_hash": None}
    assert changed_fields("stage", {"products": [first, second]}, {"products": [second, first]}) == ("products",)
    assert changed_fields("goal", {"deliverables": ["x", "y"]}, {"deliverables": ["y", "x"]}) == ("deliverables",)
    # Text compares exactly.
    assert changed_fields("node", {"content": "S=A/4"}, {"content": "S = A/4"}) == ("content",)
    # A field present on one side only differs.
    assert changed_fields("node_assessment", {"node": "n"}, {"node": "n", "concern": {"reason": "r"}}) == ("concern",)


def test_coverage_follows_the_two_effective_scopes(tmp_path: Path) -> None:
    """An omitted category yields no addition, no removal and no change."""
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    write(store, "user-notes/idea.md", "an idea")
    without_notes = lab.publish(store)
    with_notes = lab.publish(store, scope=("user_notes",))
    write(store, "user-notes/idea.md", "a better idea")

    left = lab.workspace(store, ("user_notes",))
    omitted = diff_states(left, lab.checkpoint(store, without_notes))
    assert omitted.families["user_note_file"].coverage == "omitted_right"
    assert omitted.families["user_note_file"].removed == ()
    assert diff_states(lab.checkpoint(store, without_notes), left).families[
        "user_note_file"
    ].coverage == "omitted_left"
    compared = diff_states(left, lab.checkpoint(store, with_notes))
    assert compared.families["user_note_file"].coverage == "compared"
    assert len(compared.families["user_note_file"].changed) == 1


def test_a_checkpoint_side_holds_no_scope_beyond_its_own(tmp_path: Path) -> None:
    """Asking a materialized side for a key its checkpoint omitted omits it."""
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    checkpoint = lab.publish(store)
    side = lab.checkpoint(store, checkpoint, scope=("user_notes", "bookkeeping"))
    assert side.context.scope == ()
    assert side.checkpoint is not None and side.checkpoint.checkpoint_id == checkpoint
    assert lab.workspace(store, ("bookkeeping", "user_notes")).context.scope == ("user_notes",)


def test_an_unknown_scope_key_is_refused(tmp_path: Path) -> None:
    store = Lab(tmp_path).project("workspace")
    with pytest.raises(ValidationError):
        comparable_workspace(store, store.paths, ("everything",))  # type: ignore[arg-type]


def test_state_payloads_read_units_files_and_directories(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    target = goal(store, "Horizon")
    area = node(store, "AREA", "S = A/4", target)
    write(store, "write-up/intro.tex", "hello")
    payloads = state_payloads(lab.workspace(store))
    assert payloads["node"][area]["content"] == "S = A/4"
    entry = payloads["research_file"][file_unit_id(FileAnchor(kind="project"), "write-up/intro.tex")]
    assert entry["path"] == "write-up/intro.tex" and len(entry["object"]) == 64
    assert "user_note_file" not in payloads
    assert uid(store, "AREA") == area


def test_a_paper_matches_across_identifiers_and_families(tmp_path: Path) -> None:
    """A higher-priority identifier on one side does not make two papers (R19)."""
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    paper(store, {"arxiv_id": "2501.00001"})
    before = lab.publish(store)
    store.update_paper({"arxiv_id": "2501.00001"}, relevance="central", actor="human")
    store.upsert_paper_metadata(
        {"arxiv_id": "2501.00001", "inspire_texkey": "Ada:2025", "title": "A paper"}, actor="human"
    )
    diff = diff_states(lab.checkpoint(store, before), lab.workspace(store))
    entries = diff.families["literature_entry"]
    assert entries.added == () and entries.removed == ()
    (changed,) = entries.changed
    # Keyed by the left side's identity, which the right side's paper matches.
    assert changed.unit == UnitRef("literature_entry", "arxiv:2501.00001")
    assert {"identity", "identifiers", "relevance"} <= set(changed.fields)


def test_alignment_moves_a_papers_notes_and_change_events_with_it() -> None:
    reference = {"arxiv:2501.00001": ("literature_entry", {"arxiv_id": "2501.00001"})}
    placed = {
        "texkey:Ada:2025": (
            "restricted_literature_entry", {"inspire_texkey": "Ada:2025", "arxiv_id": "2501.00001"}
        )
    }
    note = file_unit_id(FileAnchor(kind="paper_dir", paper="texkey:Ada:2025"), "read.md")
    payloads = {
        "restricted_literature_entry": {"texkey:Ada:2025": {"identity": "texkey:Ada:2025"}},
        "restricted_literature_file": {
            note: {"anchor": {"kind": "paper_dir", "paper": "texkey:Ada:2025"}, "path": "read.md", "object": "0" * 64}
        },
        "change_event": {"chg-1": {"target_kind": "paper", "target": "texkey:Ada:2025"}},
    }
    aligned, papers = align_literature(reference, payloads, placed)
    assert set(papers) == {"arxiv:2501.00001"}
    assert set(aligned["restricted_literature_entry"]) == {"arxiv:2501.00001"}
    moved = file_unit_id(FileAnchor(kind="paper_dir", paper="arxiv:2501.00001"), "read.md")
    assert set(aligned["restricted_literature_file"]) == {moved}
    assert aligned["change_event"]["chg-1"]["target"] == "arxiv:2501.00001"
    assert "texkey:Ada:2025" in payloads["restricted_literature_entry"]


def test_two_papers_matching_one_reference_paper_keep_their_own_identities() -> None:
    """R45: alignment is one to one, so neither is keyed by the paper both match."""
    reference = {
        "texkey:Ada:2025": (
            "literature_entry",
            {"inspire_texkey": "Ada:2025", "arxiv_id": "2501.00001", "doi": "10.1/x"},
        )
    }
    placed = {
        "arxiv:2501.00001": ("literature_entry", {"arxiv_id": "2501.00001"}),
        "doi:10.1/x": ("literature_entry", {"doi": "10.1/x"}),
    }
    preprint_note = file_unit_id(FileAnchor(kind="paper_dir", paper="arxiv:2501.00001"), "read.md")
    payloads = {
        "literature_entry": {
            "arxiv:2501.00001": {"identity": "arxiv:2501.00001"},
            "doi:10.1/x": {"identity": "doi:10.1/x"},
        },
        "research_file": {
            preprint_note: {
                "anchor": {"kind": "paper_dir", "paper": "arxiv:2501.00001"},
                "path": "read.md",
                "object": "0" * 64,
            }
        },
        "change_event": {
            "chg-1": {"target_kind": "paper", "target": "arxiv:2501.00001"},
            "chg-2": {"target_kind": "paper", "target": "doi:10.1/x"},
        },
    }
    aligned, papers = align_literature(reference, payloads, placed)
    assert papers == placed
    assert set(aligned["literature_entry"]) == {"arxiv:2501.00001", "doi:10.1/x"}
    assert set(aligned["research_file"]) == {preprint_note}
    assert {key: event["target"] for key, event in aligned["change_event"].items()} == {
        "chg-1": "arxiv:2501.00001",
        "chg-2": "doi:10.1/x",
    }


@pytest.mark.parametrize(
    ("reference", "papers", "expected"),
    [
        pytest.param(
            {
                "arxiv:X": ("literature_entry", {"arxiv_id": "X", "doi": "Z"}),
                "doi:Y": ("literature_entry", {"doi": "Y"}),
            },
            {
                "texkey:T": ("literature_entry", {"inspire_texkey": "T", "arxiv_id": "X", "doi": "Y"}),
                "doi:Z": ("literature_entry", {"doi": "Z"}),
            },
            {"texkey:T", "doi:Z"},
            id="the-other-sharer-matches-two",
        ),
        pytest.param(
            {
                "arxiv:X": ("literature_entry", {"arxiv_id": "X", "doi": "Z"}),
                "texkey:T": ("literature_entry", {"inspire_texkey": "T"}),
            },
            {
                "texkey:T": ("literature_entry", {"inspire_texkey": "T", "arxiv_id": "X"}),
                "doi:Z": ("literature_entry", {"doi": "Z"}),
            },
            {"texkey:T", "doi:Z"},
            id="the-other-sharer-holds-a-reference-identity",
        ),
        pytest.param(
            {"arxiv:X": ("literature_entry", {"arxiv_id": "X", "doi": "Z"})},
            {"doi:Z": ("literature_entry", {"doi": "Z"})},
            {"arxiv:X"},
            id="one-to-one",
        ),
    ],
)
def test_a_paper_is_aligned_only_where_it_alone_shares_the_reference_paper(
    reference: dict, papers: dict, expected: set[str]
) -> None:
    """R45: a second paper of the side sharing identifiers with the reference
    paper blocks the match, whatever else that second paper matches."""
    payloads = {"literature_entry": {identity: {"identity": identity} for identity in papers}}
    aligned, _ = align_literature(reference, payloads, papers)
    assert set(aligned["literature_entry"]) == expected


def test_a_diff_keeps_a_paper_a_one_to_many_paper_also_shares(tmp_path: Path) -> None:
    """R45: the incoming P shares identifiers with the workspace's R1, and so
    does the incoming Q, which also matches R2; P is not reported as R1."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    paper(mine, {"arxiv_id": "2501.00001", "doi": "10.1/z"}, relevance="R1")
    paper(mine, {"doi": "10.1/y"}, relevance="R2")
    theirs = lab.project("theirs")
    paper(theirs, {"inspire_texkey": "Ada:2025", "arxiv_id": "2501.00001", "doi": "10.1/y"})
    paper(theirs, {"doi": "10.1/z"}, relevance="P")

    diff = diff_states(lab.workspace(mine), lab.checkpoint(mine, lab.publish(theirs)))

    entries = diff.families["literature_entry"]
    assert {ref.unit_id for ref in entries.added} == {"texkey:Ada:2025", "doi:10.1/z"}
    assert {ref.unit_id for ref in entries.removed} == {"arxiv:2501.00001", "doi:10.1/y"}
    assert entries.changed == ()


def test_a_move_base_plans_a_paper_only_a_pending_comparison_holds(tmp_path: Path) -> None:
    """A paper held by a pending unit's comparison state alone reaches the plan
    with no payload on the workspace, the target or the base, and the plan
    reads its family as a buildable paper's.

    O is the root; P adds a paper, T edits Goal H. The workspace moved from P
    to T carrying Goal G, and the paper did not go with it. Z integrates T and
    P and does not hold the paper.
    """
    lab = Lab(tmp_path)
    root = lab.project("root")
    carried = goal(root, "G")
    edited = goal(root, "H")
    node(root, "A", "a = 1", carried)
    node(root, "B", "b = 1", edited)
    common = lab.publish(root)
    adding = lab.clone(root, "adding")
    paper(adding, {"arxiv_id": "2501.00001"})
    with_paper = lab.publish(adding, provenance=[full(common)])
    editing = lab.clone(root, "editing")
    node(editing, "B", "b = 2", edited, update=True)
    base = lab.publish(editing, provenance=[full(common)])
    integrating = lab.clone(editing, "integrating")
    node(integrating, "B", "b = 3", edited, update=True)
    target = lab.publish(integrating, provenance=[full(base), full(with_paper)])
    mine = lab.clone(editing, "mine")
    node(mine, "A", "a = 2", carried, update=True)
    unit = UnitRef("goal", carried)
    draft = OriginDraft(
        origin_id=lab.origin.identity().origin_id,
        base_checkpoint=base,
        pending_sources=(pending(with_paper, "units", units=[decided(unit)]),),
    )
    answer = history.comparison_states(lab.origin, draft, target)
    assert set(answer.units[unit]) == {base, with_paper}
    states = {
        checkpoint: lab.checkpoint(mine, checkpoint)
        for checkpoint in {*answer.research, *answer.units[unit]}
    }

    plan = plan_move_base(
        lab.workspace(mine),
        lab.checkpoint(mine, target),
        lab.checkpoint(mine, base),
        [unit],
        pending=[unit],
        comparison=answer,
        states=states,
    )

    assert plan.unresolved == ()
    assert not any(key.partition(":")[0] == "literature_entry" for key in plan.writes)


def _preprint_and_journal(tmp_path: Path, journal_policy: str):
    """A workspace holding one paper under three identifiers, and a checkpoint
    holding its preprint and its journal version as two papers, each with a note."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    paper(
        mine,
        {"inspire_texkey": "Ada:2025", "arxiv_id": "2501.00001", "doi": "10.1/x"},
        note="my read",
    )
    theirs = lab.project("theirs")
    paper(theirs, {"arxiv_id": "2501.00001"}, note="preprint read", relevance="preprint")
    paper(
        theirs,
        {"doi": "10.1/x"},
        build_policy=journal_policy,
        note="journal read",
        relevance="journal",
    )
    for identifiers, reason in (({"arxiv_id": "2501.00001"}, "p"), ({"doi": "10.1/x"}, "j")):
        theirs.update_paper(identifiers, add_tags=[reason], actor="human")
    scope = ("restricted_literature",)
    checkpoint = lab.publish(theirs, scope=scope)
    return lab, mine, lab.checkpoint(mine, checkpoint), scope


@pytest.mark.parametrize(
    ("journal_policy", "journal_family", "journal_notes"),
    [
        ("buildable", "literature_entry", "research_file"),
        ("do_not_build", "restricted_literature_entry", "restricted_literature_file"),
    ],
)
def test_a_diff_shows_two_papers_matching_one_as_they_stand(
    tmp_path: Path, journal_policy: str, journal_family: str, journal_notes: str
) -> None:
    """R45: the preprint and the journal version each arrive under their own
    identity, in the same literature family and across the two."""
    lab, mine, incoming, scope = _preprint_and_journal(tmp_path, journal_policy)

    diff = diff_states(lab.workspace(mine, scope), incoming)

    added = {
        ref for name in ("literature_entry", "restricted_literature_entry")
        for ref in diff.families[name].added
    }
    assert added == {
        UnitRef("literature_entry", "arxiv:2501.00001"),
        UnitRef(journal_family, "doi:10.1/x"),
    }
    assert diff.families["literature_entry"].removed == (
        UnitRef("literature_entry", "texkey:Ada:2025"),
    )
    assert all(
        not diff.families[name].changed
        for name in ("literature_entry", "restricted_literature_entry")
    )
    note = lambda identity: FileAnchor(kind="paper_dir", paper=identity)  # noqa: E731
    notes_added = {
        (entry.family, entry.anchor, entry.path)
        for name in ("research_file", "restricted_literature_file")
        for entry in diff.families[name].added
    }
    assert notes_added == {
        ("research_file", note("arxiv:2501.00001"), "read.md"),
        (journal_notes, note("doi:10.1/x"), "read.md"),
    }
    assert diff.families["research_file"].removed == (
        FileDiff("research_file", note("texkey:Ada:2025"), "read.md"),
    )


@pytest.mark.parametrize("journal_policy", ["buildable", "do_not_build"])
def test_a_pull_offers_two_papers_matching_one_against_it_and_writes_neither(
    tmp_path: Path, journal_policy: str
) -> None:
    """R45 and R54: neither paper is folded into the workspace's paper, and
    neither is an addition: each is offered against it, and nothing about
    them — fields, notes or change events — is written until it is answered."""
    lab, mine, incoming, scope = _preprint_and_journal(tmp_path, journal_policy)

    plan = plan_pull(lab.workspace(mine, scope), [incoming])

    held = "texkey:Ada:2025"
    assert set(plan.unresolved) == {
        f"overlap:literature_entry:{paper}:literature_entry:{held}"
        for paper in ("arxiv:2501.00001", "doi:10.1/x")
    }
    assert not any(
        key.partition(":")[0]
        in (
            "literature_entry", "restricted_literature_entry",
            "research_file", "restricted_literature_file",
        )
        or (key.startswith("change_event:") and payload["target_kind"] == "paper")
        for key, payload in plan.writes.items()
    )


def test_a_build_policy_change_is_one_changed_paper(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    paper(store, {"arxiv_id": "2501.00001"}, note="first read")
    scope = ("restricted_literature",)
    before = lab.publish(store, scope=scope)
    store.update_paper({"arxiv_id": "2501.00001"}, set_build_policy="do_not_build", actor="human")

    diff = diff_states(lab.checkpoint(store, before), lab.workspace(store, scope))
    assert diff.families["literature_entry"].removed == ()
    assert diff.families["restricted_literature_entry"].added == ()
    (changed,) = diff.families["restricted_literature_entry"].changed
    assert changed.unit == UnitRef("restricted_literature_entry", "arxiv:2501.00001")
    assert "build_policy" in changed.fields
    # The note file moves families with its paper and is otherwise unchanged.
    assert diff.families["research_file"].removed == ()
    assert diff.families["restricted_literature_file"].added == ()


@pytest.mark.parametrize("left_note", [None, "first read"])
def test_diff_reports_native_side_references_after_paper_alignment(tmp_path: Path, left_note: str | None) -> None:
    """A shared DOI aligns different citation IDs and differently scoped families.

    Inspection must use the actual side's family and file identity even for a
    file newly added on the aligned side.
    """
    from openphysics.sharing_surface import _diff_view

    lab = Lab(tmp_path)
    left = lab.project("left")
    right = lab.project("right")
    paper(left, {"inspire_texkey": "Ada:2025", "doi": "10.1/x"}, note=left_note)
    paper(right, {"doi": "10.1/x"}, build_policy="do_not_build", note="second read")
    scope = ("restricted_literature",)
    result = _diff_view(diff_states(lab.workspace(left, scope), lab.workspace(right, scope)))

    (changed,) = result["families"]["restricted_literature_entry"]["changed"]
    assert changed["left_unit"] == {"family": "literature_entry", "id": "texkey:Ada:2025"}
    assert changed["right_unit"] == {"family": "restricted_literature_entry", "id": "doi:10.1/x"}
    files = result["families"]["restricted_literature_file"]
    (entry,) = files["changed" if left_note else "added"]
    assert entry["right_unit"] == {
        "family": "restricted_literature_file",
        "id": file_unit_id(FileAnchor(kind="paper_dir", paper="doi:10.1/x"), "read.md"),
    }
    if left_note:
        assert entry["left_unit"] == {
            "family": "research_file",
            "id": file_unit_id(FileAnchor(kind="paper_dir", paper="texkey:Ada:2025"), "read.md"),
        }
    else:
        assert "left_unit" not in entry


def test_a_paper_in_a_family_one_scope_omits_has_no_comparison_value(tmp_path: Path) -> None:
    """R19: neither an addition nor a removal where one side cannot see the family."""
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    paper(store, {"arxiv_id": "2501.00001"}, build_policy="do_not_build")
    other = lab.clone(store, "other")
    other.update_paper({"arxiv_id": "2501.00001"}, set_build_policy="buildable", actor="human")
    # The workspace holds the paper restricted and compares under no optional
    # scope; the checkpoint holds it buildable.
    buildable = lab.publish(other)
    diff = diff_states(lab.workspace(store), lab.checkpoint(store, buildable))
    assert diff.families["literature_entry"].added == ()
    assert diff.families["restricted_literature_entry"].coverage == "omitted_both"


def test_a_change_event_compares_only_where_both_scopes_carry_its_category(tmp_path: Path) -> None:
    """B1: a preference row is omitted material, never a removal, where one scope omits it."""
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    store.patch_config("workflow.auto_guidance", True)
    narrowed = lab.publish(store)
    with_preferences = lab.publish(store, scope=("preferences",))
    workspace = lab.workspace(store, ("preferences",))
    assert diff_states(workspace, lab.checkpoint(store, narrowed)).families["change_event"].removed == ()
    store.patch_config("workflow.auto_guidance", False)
    compared = diff_states(lab.checkpoint(store, with_preferences), lab.workspace(store, ("preferences",)))
    assert len(compared.families["change_event"].added) == 1


def test_a_diff_over_a_materialization_whose_rows_read_fails_locally_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The checkpoint side's file and member rows, read through a finished
    materialization, failing for a reason of the machine's: the Diff refuses
    as a checkpoint not read on this machine (sharing.md § Arrival states)."""
    import sqlite3

    from openphysics.errors import CheckpointIncompleteError
    from openphysics.sharing import database

    from openphysics.sharing.materialize import materialize

    lab = Lab(tmp_path)
    store = lab.project("workspace")
    write(store, "write-up/intro.tex", "hello")
    checkpoint_id = lab.publish(store)
    side = lab.checkpoint(store, checkpoint_id)
    root = materialize(lab.origin, checkpoint_id, store.paths).root

    def failing(_conn: object) -> object:
        error = sqlite3.OperationalError("disk I/O error")
        error.sqlite_errorcode = sqlite3.SQLITE_IOERR_READ  # type: ignore[attr-defined]
        error.sqlite_errorname = "SQLITE_IOERR_READ"  # type: ignore[attr-defined]
        raise error

    monkeypatch.setattr(database, "checkpoint_file_rows", failing)
    with pytest.raises(CheckpointIncompleteError) as refused:
        diff_states(lab.workspace(store), side)
    assert str(refused.value) == (
        "the checkpoint could not be read on this machine: disk I/O error (SQLITE_IOERR_READ) "
        f"(local copy in {root})"
    )


@pytest.fixture()
def committing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A workspace another store holds an install marker on, in `committing`,
    and the waits a connection makes for it made short; the store that holds
    it clears it."""
    from openphysics.store import OpenPhysicsStore, _internal

    monkeypatch.setattr(_internal, "_INSTALL_POLL_SECONDS", 0.05)
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    write(store, "write-up/intro.tex", "hello")
    installer = OpenPhysicsStore(store.paths.root)
    installer.attach_sharing_origin(
        "origin-0123456789abcdef", label="Group", audience="collaborators",
        format_version=1, folder_path=str(tmp_path / "group"),
    )
    installer.ensure_sharing_draft("origin-0123456789abcdef", scope=())
    installer.begin_sharing_install(
        operation="pull", origin_id="origin-0123456789abcdef", checkpoint_id="c" * 64,
        holder_token="tok-installer", staging_dir=".openphysics/sharing/staging/inst-1",
        journal_path=".openphysics/sharing/staging/inst-1/journal.jsonl",
    )
    installer.set_sharing_install_phase("committing", holder_token="tok-installer")
    return lab, store, installer


def test_a_workspace_diff_begun_while_an_install_commits_waits_for_it(
    committing: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read waits as any store connection does (§ The marker): it returns
    once the install clears inside the wait, and refuses as an install in
    progress where it does not."""
    import threading
    import time

    from openphysics.errors import InstallInProgressError
    from openphysics.store import _internal

    lab, store, installer = committing
    monkeypatch.setattr(_internal, "_INSTALL_WAIT_SECONDS", 0.5)
    started = time.monotonic()
    with pytest.raises(InstallInProgressError):
        state_payloads(lab.workspace(store))
    assert time.monotonic() - started >= 0.5

    monkeypatch.setattr(_internal, "_INSTALL_WAIT_SECONDS", 20.0)
    clearing = threading.Timer(
        0.3, lambda: installer.clear_sharing_install(holder_token="tok-installer")
    )
    clearing.start()
    started = time.monotonic()
    try:
        payloads = state_payloads(lab.workspace(store))
    finally:
        clearing.join(timeout=20)
    assert time.monotonic() - started >= 0.25
    assert file_unit_id(FileAnchor(kind="project"), "write-up/intro.tex") in payloads["research_file"]


def test_a_directory_family_is_reported_by_manifest_id(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    first = record_directory(store, "calc.1_R1", {"run.py": "print(1)"})
    before = lab.publish(store)
    write(store, f"{first}/run.py", "print(2)")
    second = record_directory(store, "calc.1_R2", {"run.py": "print(3)"})

    diff = diff_states(lab.checkpoint(store, before), lab.workspace(store))
    directories = diff.families["record_directory"]
    assert directories.added == (UnitRef("record_directory", second),)
    assert directories.changed == (UnitDiff(UnitRef("record_directory", first), ("entries",)),)
