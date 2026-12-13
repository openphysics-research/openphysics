"""A side aligned by how the workspace holds each member of its covered history.

A side's unit continuing a member of a checkpoint C the draft covers takes the
identity the workspace holds C's member under: through the records naming C,
each read through its recorder, and as the member itself where nothing along
that history renames it (`sharing.md` § Default treatment, § `history.py`'s
`held_identities`). These scenarios write through daemons two forms of the
identity-holding edge case: a side's unit continuing
a member the workspace holds as itself beside one a record renames, which
reaches two of the workspace's identities and is left where it is; and a member
no record the draft answers for the side substitutes, which the workspace holds
under its row's rename.
"""

from __future__ import annotations

from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.types import FileAnchor

from share_e2e import Scenario

Y = "write-up/y.tex"


def _file(path: str) -> str:
    return file_unit_id(FileAnchor(kind="project"), path)


def test_a_side_reaching_the_pullers_own_member_and_a_renamed_one_is_left_where_it_is(
    scenario: Scenario,
) -> None:
    """Ada publishes O with y. Dan, holding his own y, keeps both of O's (`O.y
    → y_O8`), revises his copy and publishes D. Ada revises y and publishes P,
    then pulls D: Dan's revision aligns onto her y and she keeps both (`D.y_O8
    → y_O8_D8`), and Dan's own y is added beside it. Bob moves to P, revises y
    and publishes X. X's y continues P's y, which Ada holds as itself, and O's
    y, which she holds as y_O8_D8: it is left at y, an update of Ada's y, which
    she has not changed since P, and Dan's revision stays as it is."""
    ada, bob, dan = scenario.workspaces_for("Ada", "Bob", "Dan")
    folder = scenario.folder("group")
    origin = ada.create_origin(folder, label="Group", audience="collaborators")
    for workspace in (bob, dan):
        assert workspace.attach(folder) == origin
    ada.write(Y, "y0\n")
    o = ada.push(origin)
    dan.write(Y, "Dan's y\n")
    dan.pull(origin, o, {f"unit:research_file:{_file(Y)}": "keep_both"})
    dan.write(f"write-up/y_{o[:8]}.tex", "Dan's revision of y0\n")
    d = dan.push(origin)
    ada.write(Y, "Ada's y1\n")
    p = ada.push(origin)
    ada.pull(origin, d, {f"unit:research_file:{_file(Y)}": "keep_both"})
    bob.move_base(origin, p)
    bob.write(Y, "Bob's revision of Ada's y1\n")
    x = bob.push(origin)

    preview = ada.pull_preview(origin, x)
    assert preview["unresolved"] == []
    assert [(c["choice_id"], c["kind"]) for c in preview["choices"]] == [
        (f"unit:research_file:{_file(Y)}", "update")
    ]
    applied = ada.apply(origin, preview)
    assert applied["ok"] is True and applied.get("applied") is True, applied
    assert {path.name: path.read_text() for path in (ada.root / "write-up").iterdir()} == {
        "y.tex": "Bob's revision of Ada's y1\n",
        f"y_{d[:8]}.tex": "Dan's y\n",
        f"y_{o[:8]}_{d[:8]}.tex": "Dan's revision of y0\n",
    }


def test_a_member_no_record_substitutes_aligns_onto_the_identity_the_drafts_history_holds(
    scenario: Scenario,
) -> None:
    """Ada publishes C with y; Bob moves to C and publishes R, carrying C's y as
    itself. Dan, holding his own y, pulls R and keeps both (`R.y → y_R8`).
    Carl, holding his own y, pulls C, keeps both (`C.y → y_C8`), revises his
    copy and publishes S. No record Dan's draft answers for S substitutes C's
    y, and Dan holds it as y_R8 through R's entry and his row: S's y_C8 aligns
    onto y_R8, an update of Dan's copy of Ada's y, and Carl's own y is offered
    against Dan's own."""
    ada, bob, carl, dan = scenario.workspaces_for("Ada", "Bob", "Carl", "Dan")
    folder = scenario.folder("group")
    origin = ada.create_origin(folder, label="Group", audience="collaborators")
    for workspace in (bob, carl, dan):
        assert workspace.attach(folder) == origin
    ada.write(Y, "y0\n")
    c = ada.push(origin)
    bob.move_base(origin, c)
    r = bob.push(origin)
    dan.write(Y, "Dan's y\n")
    dan.pull(origin, r, {f"unit:research_file:{_file(Y)}": "keep_both"})
    carl.write(Y, "Carl's y\n")
    carl.pull(origin, c, {f"unit:research_file:{_file(Y)}": "keep_both"})
    carl.write(f"write-up/y_{c[:8]}.tex", "Ada's y, revised by Carl\n")
    s = carl.push(origin)

    preview = dan.pull_preview(origin, s)
    copy = _file(f"write-up/y_{r[:8]}.tex")
    assert preview["unresolved"] == [f"unit:research_file:{_file(Y)}"]
    assert sorted((c["choice_id"], c["kind"]) for c in preview["choices"]) == [
        (f"unit:research_file:{_file(Y)}", "alternatives"),
        (f"unit:research_file:{copy}", "update"),
    ]
    applied = dan.apply(origin, preview, {f"unit:research_file:{_file(Y)}": "workspace"})
    assert applied["ok"] is True and applied.get("applied") is True, applied
    assert {path.name: path.read_text() for path in (dan.root / "write-up").iterdir()} == {
        "y.tex": "Dan's y\n",
        f"y_{r[:8]}.tex": "Ada's y, revised by Carl\n",
    }
