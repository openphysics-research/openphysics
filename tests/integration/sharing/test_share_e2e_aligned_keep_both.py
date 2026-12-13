"""Keeping both of a unit an alignment moved, and the removal an alignment's move
does not make (ruling R71).

A Pull aligns an incoming unit onto the local identity its lineage continues
and displaces the side's own unit standing there (ruling R36). Keeping both of
the aligned copy keeps it as the side's own unit: its substitution is recorded
from the identity the side holds it under, a file's kept copy takes the rename
of the path the side published, and the side's disposition names each member
once, so the next Push is accepted. And where the comparison state holds at a
local identity a member the incoming side carries at a unit its alignment
leaves elsewhere, the side proposes no removal there.

The contracts: `sharing.md` § Default treatment, § Keep-both, removals and
support, § Deterministic renames and § Dispositions; these scenarios pin the
keeping-both and removal sequences through the next Pull.
"""

from __future__ import annotations

from typing import Any

import pytest

from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.types import FileAnchor

from share_e2e import Scenario, Workspace, identities

Y = "write-up/y.tex"


def _file(path: str) -> str:
    return file_unit_id(FileAnchor(kind="project"), path)


def _row(workspace: Workspace, origin: str, source: str) -> dict[str, Any]:
    (row,) = [
        row for row in workspace.draft(origin)["pending_sources"] if row["source"] == source
    ]
    return row


def _events(row: dict[str, Any]) -> dict[str, set[tuple[str, str]]]:
    """Each unit of a pending row with the substitutions it records."""
    return {
        unit["id"]: {(event["from"], event["to"]) for event in unit.get("substitutions", ())}
        for unit in row["units"]
    }


def _entry_events(folder, checkpoint: str, source: str) -> list[tuple[str, str]]:
    manifest = OriginStore(folder).read_checkpoint(checkpoint).manifest
    (entry,) = [entry for entry in manifest.provenance if entry.source == source]
    return [
        (event.source_ref, str(event.local_ref))
        for disposition in entry.units
        for event in disposition.events
        if event.kind == "substitution"
    ]


def _aligned_node_copy(scenario: Scenario):
    ada, dan = scenario.workspaces_for("Ada", "Dan")
    folder = scenario.folder("group")
    origin = ada.create_origin(folder, label="Group", audience="collaborators")
    assert dan.attach(folder) == origin
    goal = ada.goal("G")
    a = ada.node("A", "A0", goal)
    o = ada.push(origin)
    dan.move_base(origin, o)
    dan.node("A", "Dan's A", goal, update=True)
    s = dan.push(origin)
    ada.node("A", "Ada's A", goal, update=True)
    ada.pull(origin, s, {f"unit:node:{a}": "keep_both"})
    (copy,) = [row["uid"] for row in ada.nodes().values() if row["content"] == "Dan's A"]
    ada.node(ada.label_of(copy), "Dan's A, revised by Ada", goal, update=True)
    x = ada.push(origin)
    dan.node("A", "Dan's A, second", goal, update=True)
    dan.pull(origin, x, {f"unit:node:{a}": "keep_both"})
    held = {row["content"]: row["uid"] for row in dan.nodes().values()}
    return ada, dan, folder, origin, goal, a, copy, x, held["Ada's A"], held["Dan's A, revised by Ada"]


def _aligned_file_copy(scenario: Scenario):
    ada, dan = scenario.workspaces_for("Ada", "Dan")
    folder = scenario.folder("group")
    origin = dan.create_origin(folder, label="Group", audience="collaborators")
    assert ada.attach(folder) == origin
    dan.write(Y, "Dan's y\n")
    s = dan.push(origin)
    ada.write(Y, "Ada's y\n")
    ada.pull(origin, s, {f"unit:research_file:{_file(Y)}": "keep_both"})
    copy = f"write-up/y_{s[:8]}.tex"
    ada.write(copy, "Dan's y, revised by Ada\n")
    x = ada.push(origin)
    dan.write(Y, "Dan's y, second\n")
    dan.pull(origin, x, {f"unit:research_file:{_file(Y)}": "keep_both"})
    displaced, kept = f"write-up/y_{x[:8]}.tex", f"write-up/y_{s[:8]}_{x[:8]}.tex"
    return ada, dan, folder, origin, copy, x, displaced, kept


def test_publishing_grouped_node_decisions_keeps_the_latest_update_target(scenario: Scenario) -> None:
    ada, dan, folder, origin, goal, a, copy, x, displaced, kept = _aligned_node_copy(scenario)
    ada.node(ada.label_of(copy), "Ada's second revision", goal, update=True)
    x2 = ada.push(origin)
    dan.node(dan.label_of(kept), "Dan's revision of the retained copy", goal, update=True)
    dan.pull(origin, x2, {f"unit:node:{kept}": "keep_both"})
    (second,) = [row["uid"] for row in dan.nodes().values() if row["content"] == "Ada's second revision"]
    ada.node(ada.label_of(copy), "Ada's third revision", goal, update=True)
    x3 = ada.push(origin)
    pending = dan.pull_preview(origin, x3)
    assert pending["unresolved"] == []
    assert [(choice["choice_id"], choice["kind"]) for choice in pending["choices"]] == [
        (f"unit:node:{second}", "update"),
    ]
    z = dan.push(origin)
    assert set(_entry_events(folder, z, x)) == {(a, displaced), (copy, kept)}
    assert set(_entry_events(folder, z, x2)) == {(a, displaced), (copy, second)}
    published = dan.pull_preview(origin, x3)
    assert published["unresolved"] == []
    assert [(choice["choice_id"], choice["kind"]) for choice in published["choices"]] == [
        (f"unit:node:{second}", "update"),
    ]
    assert dan.apply(origin, published).get("applied") is True
    contents = {row["uid"]: row["content"] for row in dan.nodes().values()}
    assert contents[second] == "Ada's third revision"
    assert contents[kept] == "Dan's revision of the retained copy"


@pytest.mark.parametrize("published", [False, True], ids=["pending", "published"])
def test_a_later_node_change_reaches_the_aligned_kept_copy(
    scenario: Scenario, published: bool,
) -> None:
    ada, dan, _, origin, goal, a, copy, x, displaced, kept = _aligned_node_copy(scenario)
    if published:
        dan.push(origin)
    ada.node(ada.label_of(copy), "Ada's next revision", goal, update=True)
    x2 = ada.push(origin)

    preview = dan.pull_preview(origin, x2)
    assert preview["unresolved"] == []
    assert [(choice["choice_id"], choice["kind"]) for choice in preview["choices"]] == [
        (f"unit:node:{kept}", "update")
    ]
    applied = dan.apply(origin, preview)
    assert applied["ok"] is True and applied.get("applied") is True, applied
    assert {row["uid"]: row["content"] for row in dan.nodes().values()} == {
        a: "Dan's A, second", displaced: "Ada's A", kept: "Ada's next revision",
    }
    before = dan.draft(origin)
    assert dan.pull_preview(origin, x2)["noop"] is True
    assert dan.draft(origin) == before
    assert dan.pull_preview(origin, x)["noop"] is True


@pytest.mark.parametrize("published", [False, True], ids=["pending", "published"])
def test_a_later_file_change_reaches_the_aligned_kept_copy(
    scenario: Scenario, published: bool,
) -> None:
    ada, dan, _, origin, copy, x, displaced, kept = _aligned_file_copy(scenario)
    if published:
        dan.push(origin)
    ada.write(copy, "Ada's next revision\n")
    x2 = ada.push(origin)

    preview = dan.pull_preview(origin, x2)
    assert preview["unresolved"] == []
    assert [(choice["choice_id"], choice["kind"]) for choice in preview["choices"]] == [
        (f"unit:research_file:{_file(kept)}", "update")
    ]
    applied = dan.apply(origin, preview)
    assert applied["ok"] is True and applied.get("applied") is True, applied
    assert {path.name: path.read_text() for path in (dan.root / "write-up").iterdir()} == {
        "y.tex": "Dan's y, second\n",
        displaced.rsplit("/", 1)[1]: "Ada's y\n",
        kept.rsplit("/", 1)[1]: "Ada's next revision\n",
    }
    before = dan.draft(origin)
    assert dan.pull_preview(origin, x2)["noop"] is True
    assert dan.draft(origin) == before
    assert dan.pull_preview(origin, x)["noop"] is True


@pytest.mark.parametrize("published", [False, True], ids=["pending", "published"])
@pytest.mark.parametrize("answer", ["keep_both", "workspace", "source"])
def test_revisiting_an_aligned_node_reopens_the_actual_keep_both(
    scenario: Scenario, published: bool, answer: str,
) -> None:
    _, dan, _, origin, goal, a, copy, x, displaced, kept = _aligned_node_copy(scenario)
    if published:
        dan.push(origin)
    b = dan.node("B", "Later unrelated work", goal)
    preview = dan.pull_preview(origin, x, revisit=True)
    assert preview["unresolved"] == [f"unit:node:{a}"]
    choice = next(choice for choice in preview["choices"] if choice["choice_id"] == f"unit:node:{a}")
    assert choice["kind"] == "alternatives"
    taken = choice["options"][1] if answer == "source" else answer
    applied = dan.apply(origin, preview, {choice["choice_id"]: taken})
    assert applied["ok"] is True and applied.get("applied") is True, applied
    expected = {a: "Dan's A, revised by Ada" if answer == "source" else "Dan's A, second",
                displaced: "Ada's A", b: "Later unrelated work"}
    if answer == "keep_both":
        expected[kept] = "Dan's A, revised by Ada"
    assert {row["uid"]: row["content"] for row in dan.nodes().values()} == expected
    substitutions = {(a, displaced), (copy, kept if answer == "keep_both" else a)}
    row = _row(dan, origin, x)
    assert _events(row) == {goal: substitutions}
    (goal_row,) = [unit for unit in row["units"] if unit["id"] == goal]
    assert identities(goal_row.get("removals", [])) == (
        [] if answer == "keep_both"
        else [{"family": "node", "id": kept, "decision": "deleted"}]
    )
    assert dan.pull_preview(origin, x)["noop"] is True
    z = dan.push(origin)
    assert set(_entry_events(scenario.folder("group"), z, x)) == substitutions


@pytest.mark.parametrize("published", [False, True], ids=["pending", "published"])
@pytest.mark.parametrize("answer", ["keep_both", "workspace", "source"])
def test_revisiting_an_aligned_file_reopens_the_actual_keep_both(
    scenario: Scenario, published: bool, answer: str,
) -> None:
    _, dan, folder, origin, copy, x, displaced, kept = _aligned_file_copy(scenario)
    if published:
        dan.push(origin)
    dan.write("write-up/z.tex", "Later unrelated work\n")
    preview = dan.pull_preview(origin, x, revisit=True)
    assert preview["unresolved"] == [f"unit:research_file:{_file(Y)}"]
    choice = next(choice for choice in preview["choices"] if choice["choice_id"] == f"unit:research_file:{_file(Y)}")
    assert choice["kind"] == "alternatives"
    taken = choice["options"][1] if answer == "source" else answer
    applied = dan.apply(origin, preview, {choice["choice_id"]: taken})
    assert applied["ok"] is True and applied.get("applied") is True, applied
    expected = {"y.tex": "Dan's y, revised by Ada\n" if answer == "source" else "Dan's y, second\n",
                displaced.rsplit("/", 1)[1]: "Ada's y\n", "z.tex": "Later unrelated work\n"}
    if answer == "keep_both":
        expected[kept.rsplit("/", 1)[1]] = "Dan's y, revised by Ada\n"
    assert {path.name: path.read_text() for path in (dan.root / "write-up").iterdir()} == expected
    substitutions = {(_file(Y), _file(displaced)), (_file(copy), _file(kept if answer == "keep_both" else Y))}
    row = _row(dan, origin, x)
    assert _events(row) == {
        _file(Y): {(_file(Y), _file(displaced))},
        _file(copy): {(_file(copy), _file(kept if answer == "keep_both" else Y))},
    }
    (copy_row,) = [unit for unit in row["units"] if unit["id"] == _file(copy)]
    assert identities(copy_row.get("removals", [])) == (
        [] if answer == "keep_both"
        else [{"family": "research_file", "id": _file(kept), "decision": "deleted"}]
    )
    assert dan.pull_preview(origin, x)["noop"] is True
    z = dan.push(origin)
    assert set(_entry_events(folder, z, x)) == substitutions


def test_keeping_both_of_a_node_an_alignment_moved_records_it_once(scenario: Scenario) -> None:
    """Dan revises A and publishes S; Ada, with her own reading, keeps both of
    Dan's (`S.A → A′`), revises her copy and publishes X. Dan revises A again
    and pulls X: X's A′ aligns onto his A and X's own A is displaced. Keeping
    both installs the three readings, and Dan's row for X records X's A once,
    to its displaced copy, and X's A′ once, to its kept copy. His next Push is
    accepted with those two events."""
    ada, dan = scenario.workspaces_for("Ada", "Dan")
    folder = scenario.folder("group")
    origin = ada.create_origin(folder, label="Group", audience="collaborators")
    assert dan.attach(folder) == origin
    goal = ada.goal("G")
    a = ada.node("A", "A0", goal)
    o = ada.push(origin)
    dan.move_base(origin, o)
    dan.node("A", "Dan's A", goal, update=True)
    s = dan.push(origin)
    ada.node("A", "Ada's A", goal, update=True)
    ada.pull(origin, s, {f"unit:node:{a}": "keep_both"})
    (a_prime,) = [row["uid"] for row in ada.nodes().values() if row["content"] == "Dan's A"]
    ada.node(ada.label_of(a_prime), "Dan's A, revised by Ada", goal, update=True)
    x = ada.push(origin)
    dan.node("A", "Dan's A, second", goal, update=True)

    preview = dan.pull_preview(origin, x)
    assert preview["unresolved"] == [f"unit:node:{a}"]
    applied = dan.apply(origin, preview, {f"unit:node:{a}": "keep_both"})
    assert applied["ok"] is True and applied.get("applied") is True, applied

    held = {row["content"]: row["uid"] for row in dan.nodes().values()}
    assert held["Dan's A, second"] == a
    displaced, kept = held["Ada's A"], held["Dan's A, revised by Ada"]
    assert len({a, a_prime, displaced, kept}) == 4
    assert _events(_row(dan, origin, x)) == {goal: {(a, displaced), (a_prime, kept)}}

    z = dan.push(origin)
    assert sorted(_entry_events(folder, z, x)) == sorted([(a, displaced), (a_prime, kept)])


def test_keeping_both_of_a_file_an_alignment_moved_writes_it_from_its_own_path(
    scenario: Scenario,
) -> None:
    """The same sequence on `write-up/y.tex`: Ada's keep-both of Dan's root S
    (`S.y → y_S8`), her revision of that copy, Dan's revision and Pull of X.
    Keeping both writes Ada's revision of Dan's y at `y_S8_X8`, the rename of
    the path X published it at, beside Ada's own y displaced to `y_X8`; each
    substitution is recorded once, under its own file, and the next Push is
    accepted."""
    ada, dan = scenario.workspaces_for("Ada", "Dan")
    folder = scenario.folder("group")
    origin = dan.create_origin(folder, label="Group", audience="collaborators")
    assert ada.attach(folder) == origin
    dan.write(Y, "Dan's y\n")
    s = dan.push(origin)
    ada.write(Y, "Ada's y\n")
    ada.pull(origin, s, {f"unit:research_file:{_file(Y)}": "keep_both"})
    copy = f"write-up/y_{s[:8]}.tex"
    assert (ada.root / copy).read_text() == "Dan's y\n"
    ada.write(copy, "Dan's y, revised by Ada\n")
    x = ada.push(origin)
    dan.write(Y, "Dan's y, second\n")

    preview = dan.pull_preview(origin, x)
    assert preview["unresolved"] == [f"unit:research_file:{_file(Y)}"]
    applied = dan.apply(origin, preview, {f"unit:research_file:{_file(Y)}": "keep_both"})
    assert applied["ok"] is True and applied.get("applied") is True, applied

    displaced, kept = f"write-up/y_{x[:8]}.tex", f"write-up/y_{s[:8]}_{x[:8]}.tex"
    assert {path.name: path.read_text() for path in (dan.root / "write-up").iterdir()} == {
        "y.tex": "Dan's y, second\n",
        f"y_{x[:8]}.tex": "Ada's y\n",
        f"y_{s[:8]}_{x[:8]}.tex": "Dan's y, revised by Ada\n",
    }
    assert _events(_row(dan, origin, x)) == {
        _file(Y): {(_file(Y), _file(displaced))},
        _file(copy): {(_file(copy), _file(kept))},
    }

    z = dan.push(origin)
    assert sorted(_entry_events(folder, z, x)) == sorted(
        [(_file(Y), _file(displaced)), (_file(copy), _file(kept))]
    )


def test_keeping_both_of_a_record_directory_an_alignment_moved_renames_it_from_its_own_path(
    scenario: Scenario,
) -> None:
    """The same sequence on a round's record directory `r.1_R1`: Ada keeps both
    of Dan's (`S.r.1_R1 → r.1_R1_S8`) beside her own, adds to that copy and
    publishes X; Dan adds to his. Keeping both writes Ada's copy of Dan's round
    at `r.1_R1_S8_X8`, beside Ada's own round displaced to `r.1_R1_X8`, which
    the report arriving with it cites; each substitution is recorded once, and
    the next Push is accepted."""
    ada, dan = scenario.workspaces_for("Ada", "Dan")
    folder = scenario.folder("group")
    origin = dan.create_origin(folder, label="Group", audience="collaborators")
    assert ada.attach(folder) == origin
    round_ = dan.record_directory("r.1_R1", {"out.txt": "Dan's round"})
    s = dan.push(origin)
    ada.record_directory("r.1_R1", {"out.txt": "Ada's round"})
    ada.pull(origin, s, {f"unit:record_directory:{round_}": "keep_both"})
    copy = f"{round_}_{s[:8]}"
    ada.write(f"{copy}/extra.txt", "Ada's addition to Dan's round")
    x = ada.push(origin)
    dan.write(f"{round_}/extra.txt", "Dan's addition")

    preview = dan.pull_preview(origin, x)
    assert preview["unresolved"] == [f"unit:record_directory:{round_}"]
    applied = dan.apply(origin, preview, {f"unit:record_directory:{round_}": "keep_both"})
    assert applied["ok"] is True and applied.get("applied") is True, applied

    displaced, kept = f"{round_}_{x[:8]}", f"{round_}_{s[:8]}_{x[:8]}"
    rounds = dan.root / ".openphysics/record/code"
    assert {
        directory.name: {member.name: member.read_text() for member in directory.iterdir()}
        for directory in rounds.iterdir()
    } == {
        "r.1_R1": {"out.txt": "Dan's round", "extra.txt": "Dan's addition"},
        f"r.1_R1_{x[:8]}": {"out.txt": "Ada's round"},
        f"r.1_R1_{s[:8]}_{x[:8]}": {
            "out.txt": "Dan's round", "extra.txt": "Ada's addition to Dan's round",
        },
    }
    cited = sorted(
        artifact["ref"]
        for row in dan.store.list_communications()
        if row["kind"] == "report"
        for artifact in (row.get("payload") or {}).get("artifacts", [])
    )
    assert cited == sorted([round_, displaced])
    assert {
        unit: events for unit, events in _events(_row(dan, origin, x)).items() if events
    } == {round_: {(round_, displaced)}, copy: {(copy, kept)}}

    z = dan.push(origin)
    assert sorted(_entry_events(folder, z, x)) == sorted([(round_, displaced), (copy, kept)])


def test_keeping_both_of_an_import_an_alignment_moved_renames_its_root_from_its_own(
    scenario: Scenario,
) -> None:
    """The same sequence on a copied file onboarded as its own import root,
    `h.pdf`: Ada keeps both of Dan's (under a fresh `imp-` identity at
    `h_S8.pdf`), revises that copy and publishes X; Dan revises his. Keeping
    both keeps Ada's copy of Dan's import under a fresh identity at
    `h_S8_X8.pdf`, beside Ada's own import displaced to `h_X8.pdf`; each
    identity and root is recorded once, and the next Push is accepted."""
    ada, dan = scenario.workspaces_for("Ada", "Dan")
    folder = scenario.folder("group")
    origin = dan.create_origin(folder, label="Group", audience="collaborators")
    assert ada.attach(folder) == origin
    imported, root = "imp-00000000000000aa", "openphysics-imports/h.pdf"
    dan.file_import(imported, root, b"%PDF Dan")
    s = dan.push(origin)
    ada.file_import(imported, root, b"%PDF Ada")
    ada.pull(origin, s, {f"unit:imported_material:{imported}": "keep_both"})
    ((copy, copy_root),) = [
        (row["import_id"], row["path"])
        for row in ada.store.get_onboarded_files()
        if row["import_id"] != imported
    ]
    assert copy_root == f"openphysics-imports/h_{s[:8]}.pdf"
    ada.write(copy_root, b"%PDF Dan, revised by Ada")
    x = ada.push(origin)
    dan.write(root, b"%PDF Dan, second")

    preview = dan.pull_preview(origin, x)
    assert preview["unresolved"] == [f"unit:imported_material:{imported}"]
    applied = dan.apply(origin, preview, {f"unit:imported_material:{imported}": "keep_both"})
    assert applied["ok"] is True and applied.get("applied") is True, applied

    displaced_root = f"openphysics-imports/h_{x[:8]}.pdf"
    kept_root = f"openphysics-imports/h_{s[:8]}_{x[:8]}.pdf"
    roots = {row["path"]: row["import_id"] for row in dan.store.get_onboarded_files()}
    assert set(roots) == {root, displaced_root, kept_root} and roots[root] == imported
    displaced, kept = roots[displaced_root], roots[kept_root]
    assert len({imported, copy, displaced, kept}) == 4
    assert {path.name: path.read_bytes() for path in (dan.root / "openphysics-imports").iterdir()} == {
        "h.pdf": b"%PDF Dan, second",
        f"h_{x[:8]}.pdf": b"%PDF Ada",
        f"h_{s[:8]}_{x[:8]}.pdf": b"%PDF Dan, revised by Ada",
    }
    assert _events(_row(dan, origin, x)) == {
        imported: {(imported, displaced), (root, displaced_root)},
        copy: {(copy, kept), (copy_root, kept_root)},
    }

    z = dan.push(origin)
    assert sorted(_entry_events(folder, z, x)) == sorted(
        [(imported, displaced), (root, displaced_root), (copy, kept), (copy_root, kept_root)]
    )


def _declining_displaced(workspace: Workspace, origin: str, checkpoint: str) -> None:
    preview = workspace.pull_preview(origin, checkpoint)
    answers = {
        choice["choice_id"]: "workspace"
        for choice in preview["choices"]
        if choice["kind"] == "addition" and "@" in choice["choice_id"]
    }
    assert answers, preview["choices"]
    applied = workspace.apply(origin, preview, answers)
    assert applied["ok"] is True and applied.get("applied") is True, applied


def test_a_file_an_alignment_leaves_off_the_pullers_own_is_no_removal_of_it(
    scenario: Scenario,
) -> None:
    """`units/f16.md`'s file sequence: Fay publishes F with y; Dan, holding his
    own y, keeps both (`F.y → y_F8`) and publishes D; Ada moves to F and pulls
    D, declining D's own y; Wes publishes P, a root with his own y; Ada keeps
    both of it and publishes E; Wes pulls E, declining its displaced y, and
    publishes Q. Dan pulls Q: Q's y continues D's y, which Q holds as itself,
    and D's `y_F8`, which Ada's record renames to y. It reaches both of Dan's
    copies, so it is left at y and offered as an update of Dan's y; D holds
    Fay's y at `y_F8`, which Q carries as y, so Dan's copy of it is no
    removal."""
    fay, dan, ada, wes = scenario.workspaces_for("Fay", "Dan", "Ada", "Wes")
    folder = scenario.folder("group")
    origin = fay.create_origin(folder, label="Group", audience="collaborators")
    for workspace in (dan, ada, wes):
        assert workspace.attach(folder) == origin
    fay.write(Y, "Fay's y\n")
    f = fay.push(origin)
    dan.write(Y, "Dan's y\n")
    dan.pull(origin, f, {f"unit:research_file:{_file(Y)}": "keep_both"})
    d = dan.push(origin)
    ada.move_base(origin, f)
    _declining_displaced(ada, origin, d)
    wes.write(Y, "Wes's y\n")
    p = wes.push(origin)
    ada.pull(origin, p, {f"unit:research_file:{_file(Y)}": "keep_both"})
    e = ada.push(origin)
    _declining_displaced(wes, origin, e)
    q = wes.push(origin)

    preview = dan.pull_preview(origin, q)
    assert preview["unresolved"] == []
    assert [(c["choice_id"], c["kind"]) for c in preview["choices"]] == [
        (f"unit:research_file:{_file(Y)}", "update")
    ]
    applied = dan.apply(origin, preview)
    assert applied["ok"] is True and applied.get("applied") is True, applied
    assert {path.name: path.read_text() for path in (dan.root / "write-up").iterdir()} == {
        "y.tex": "Wes's y\n",
        f"y_{f[:8]}.tex": "Fay's y\n",
    }


def test_a_node_an_alignment_leaves_off_the_pullers_own_is_no_removal_of_it(
    scenario: Scenario,
) -> None:
    """`units/f16.md`'s P5. Bob revises A (B1); Ada revises A, keeps both of
    Bob's (`B1.A → A′`) and publishes P; Bob pulls P, declining the displaced
    copy of Ada's reading, and publishes Q, whose A continues P's A′ and P's A,
    which no substitution renames. Carl revises A and pulls P, keeping both of
    Ada's (`P.A → A5`) and taking A′. His Pull of Q reaches A5 and A′, so Q's
    A is left at A and offered against Carl's revision, and P, its comparison
    state, holds Ada's reading at A5 and Bob's at A′, both of which Q carries:
    neither is a removal. Carl keeps both (`Q.A → A6`). Ada's Pull of Q reaches
    her A and A′: Q's A is left at A, an update of her reading to Bob's, and
    her A′ is no removal. Ada revises her A and publishes R. Carl is offered
    Ada's revision against his own A, and no removal of a copy he holds."""
    ada, bob, carl = scenario.workspaces_for("Ada", "Bob", "Carl")
    folder = scenario.folder("group")
    origin = ada.create_origin(folder, label="Group", audience="collaborators")
    assert bob.attach(folder) == origin
    assert carl.attach(folder) == origin
    goal = ada.goal("G")
    a = ada.node("A", "A0", goal)
    o = ada.push(origin)
    bob.move_base(origin, o)
    carl.move_base(origin, o)
    bob.node("A", "Bob's A", goal, update=True)
    b1 = bob.push(origin)
    ada.node("A", "Ada's A", goal, update=True)
    ada.pull(origin, b1, {f"unit:node:{a}": "keep_both"})
    p = ada.push(origin)
    _declining_displaced(bob, origin, p)
    q = bob.push(origin)
    carl.node("A", "Carl's A", goal, update=True)
    carl.pull(origin, p, {f"unit:node:{a}": "keep_both"})
    preview = carl.pull_preview(origin, q)
    assert [choice for choice in preview["unresolved"] if choice.startswith("removal:node:")] == []
    assert (f"unit:node:{a}", "alternatives") in [
        (c["choice_id"], c["kind"]) for c in preview["choices"]
    ]
    answers = {choice: "kept_flagged" for choice in preview["unresolved"] if choice.startswith("removal:")}
    applied = carl.apply(origin, preview, {**answers, f"unit:node:{a}": "keep_both"})
    assert applied["ok"] is True and applied.get("applied") is True, applied
    preview = ada.pull_preview(origin, q)
    assert [choice for choice in preview["unresolved"] if choice.startswith("removal:node:")] == []
    assert (f"unit:node:{a}", "update") in [(c["choice_id"], c["kind"]) for c in preview["choices"]]
    answers = {choice: "kept_flagged" for choice in preview["unresolved"] if choice.startswith("removal:")}
    applied = ada.apply(origin, preview, answers)
    assert applied["ok"] is True and applied.get("applied") is True, applied
    assert sorted(row["content"] for row in ada.nodes().values()) == ["Bob's A", "Bob's A"]
    ada.node("A", "Ada's A, revised", goal, update=True)
    r = ada.push(origin)

    preview = carl.pull_preview(origin, r)
    assert preview["unresolved"] == [f"unit:node:{a}"]
    assert [(c["choice_id"], c["kind"]) for c in preview["choices"]] == [
        (f"unit:node:{a}", "alternatives")
    ]
