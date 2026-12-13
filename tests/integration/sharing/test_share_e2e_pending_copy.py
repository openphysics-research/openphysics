"""A Move Base over a pending Pull that kept both of a file.

A pending Pull's decisions stand in a Move Base (ruling R28): the material its
boundary names is decided against the comparison states the target answers
for, not against the base, and the boundary names that material where the
Pull put it, a kept copy under its own path (`sharing.md` § Move Base,
§ `reconcile.py`'s `pending`; design § 10: identity substitutions update the
local boundaries). These scenarios run through daemons: a Move Base to a
checkpoint that continues the copy's source, the shape of walk seed 2002's
eighth preview (`units/f18.md`), and a Move Base to the pending source itself.
"""

from __future__ import annotations

from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.types import FileAnchor

from share_e2e import Scenario

Y = "write-up/y.tex"


def _file(path: str) -> str:
    return file_unit_id(FileAnchor(kind="project"), path)


def _files(workspace) -> dict[str, str]:
    return {path.name: path.read_text() for path in (workspace.root / "write-up").iterdir()}


def test_a_move_base_leaves_a_pending_pulls_kept_copy_as_that_pull_left_it(
    scenario: Scenario,
) -> None:
    """Ada publishes O with y. Carl moves to O, revises y and publishes C. Dan,
    holding his own y, publishes D, then pulls C and keeps both (`C.y → y_C8`).
    Bob moves to O, writes z and publishes B. Dan moves his base to B: B's y
    continues O's y, which Dan holds as `y_C8`, and is unchanged since O, so
    Carl's revision there stands as Dan's Pull left it, and Dan's own y with
    it: nothing is offered."""
    ada, bob, carl, dan = scenario.workspaces_for("Ada", "Bob", "Carl", "Dan")
    folder = scenario.folder("group")
    origin = ada.create_origin(folder, label="Group", audience="collaborators")
    for workspace in (bob, carl, dan):
        assert workspace.attach(folder) == origin
    ada.write(Y, "y0\n")
    o = ada.push(origin)
    carl.move_base(origin, o)
    carl.write(Y, "Carl's y\n")
    c = carl.push(origin)
    dan.write(Y, "Dan's y\n")
    dan.push(origin)
    dan.pull(origin, c, {f"unit:research_file:{_file(Y)}": "keep_both"})
    bob.move_base(origin, o)
    bob.write("write-up/z.tex", "Bob's z\n")
    b = bob.push(origin)

    preview = dan.move_base_preview(origin, b)
    assert preview["unresolved"] == []
    assert preview["choices"] == []
    applied = dan.apply(origin, preview)
    assert applied["ok"] is True and applied.get("applied") is True, applied
    assert _files(dan) == {
        "y.tex": "Dan's y\n",
        f"y_{c[:8]}.tex": "Carl's y\n",
        "z.tex": "Bob's z\n",
    }


def test_a_move_base_to_the_pending_source_offers_nothing_of_its_kept_copy(
    scenario: Scenario,
) -> None:
    """Bob publishes B with y. Carl, holding his own y, pulls B and keeps both
    (`B.y → y_B8`), then revises his copy. Carl moves his base to B: the copy
    is the pending Pull's material, which B has not changed, so Carl's revision
    stands and nothing is offered."""
    bob, carl = scenario.workspaces_for("Bob", "Carl")
    folder = scenario.folder("group")
    origin = bob.create_origin(folder, label="Group", audience="collaborators")
    assert carl.attach(folder) == origin
    bob.write(Y, "Bob's y\n")
    b = bob.push(origin)
    carl.write(Y, "Carl's y\n")
    carl.pull(origin, b, {f"unit:research_file:{_file(Y)}": "keep_both"})
    carl.write(f"write-up/y_{b[:8]}.tex", "Carl's revision of Bob's y\n")

    preview = carl.move_base_preview(origin, b)
    assert preview["unresolved"] == []
    assert preview["choices"] == []
    applied = carl.apply(origin, preview)
    assert applied["ok"] is True and applied.get("applied") is True, applied
    assert _files(carl) == {
        "y.tex": "Carl's y\n",
        f"y_{b[:8]}.tex": "Carl's revision of Bob's y\n",
    }
