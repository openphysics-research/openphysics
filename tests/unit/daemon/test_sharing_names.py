"""The names the sharing views carry, per daemon-api-contract.md §Sharing.

Every unit a preview, a Diff, a contents listing or a draft names comes with
its display name (`sharing.md` §Daemon routes), each incoming side with its
collaborator name and its checkpoint's note label, and a keep-both says what
its copies are called. Two workspaces share one origin: `theirs` publishes and
`ours` integrates, through the routes.
"""

from __future__ import annotations

import hashlib
import os
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.families import display_name, unit_references
from openphysics.sharing.types import FileAnchor

from sharing_fixtures import Workspace, create_origin, workspace


NODE_FIELDS: dict[str, Any] = {
    "description": "a statement",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
    "actor": "human",
}

NOTES = file_unit_id(FileAnchor(kind="project"), "write-up/notes.tex")


def goal(ws: Workspace, label: str) -> str:
    return ws.store.target_create(label=label, deliverables=["a result"], actor="human")["id"]


def node(
    ws: Workspace, label: str, content: str, target: str, *,
    update: bool = False, dependencies: tuple[str, ...] = (),
) -> None:
    ws.store.store_node(
        label=label,
        content=content,
        target=target,
        dependencies=list(dependencies),
        may_update=True if update else None,
        **NODE_FIELDS,
    )


def uid(ws: Workspace, label: str) -> str:
    with ws.store.read_transaction() as connection:
        row = connection.execute("SELECT uid FROM nodes WHERE label = ?", (label,)).fetchone()
    assert row is not None, label
    return str(row["uid"])


def write_up(ws: Workspace, text: str) -> None:
    folder = ws.backend.paths.root / "write-up"
    folder.mkdir(exist_ok=True)
    (folder / "notes.tex").write_text(text)


def push(ws: Workspace, origin_id: str, name: str, label: str = "") -> str:
    previewed = ws.client.post(
        f"/sharing/origins/{origin_id}/push/preview",
        json={"collaborator_name": name, "label": label},
    ).json()
    assert previewed["ok"] is True, previewed
    confirmed = ws.client.post(
        f"/sharing/origins/{origin_id}/push", json={"attempt_id": previewed["attempt_id"]}
    ).json()
    assert confirmed["ok"] is True, confirmed
    return confirmed["checkpoint_id"]


def labels(ws: Workspace) -> list[str]:
    with ws.store.read_transaction() as connection:
        return sorted(str(row["label"]) for row in connection.execute("SELECT label FROM nodes"))


def attach(ws: Workspace, folder: Path) -> None:
    attached = ws.client.post("/sharing/origins/attach", json={"folder": str(folder)}).json()
    assert attached["ok"] is True, attached


def record_directory(ws: Workspace, name: str, members: dict[str, str]) -> str:
    """A closed round's record directory: its files, and the report citing it."""
    reference = f".openphysics/record/code/{name}"
    for relative, body in members.items():
        path = ws.backend.paths.root / reference / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    ws.store.upsert_communication(
        kind="report",
        role_set="calculator",
        payload={"summary": name, "artifacts": [{"kind": "record_dir", "ref": reference}]},
    )
    return reference


def pull_preview(ws: Workspace, origin_id: str, checkpoint: str) -> dict[str, Any]:
    previewed = ws.client.post(
        f"/sharing/origins/{origin_id}/pull/preview", json={"checkpoint": checkpoint}
    ).json()
    assert previewed["ok"] is True, previewed
    return previewed


def resolve(ws: Workspace, origin_id: str, preview: dict[str, Any], answers: dict[str, str]) -> dict[str, Any]:
    resolved = ws.client.post(
        f"/sharing/origins/{origin_id}/pull/resolve",
        json={"preview_id": preview["preview_id"], "choices": answers},
    ).json()
    assert resolved["ok"] is True, resolved
    return resolved


def apply(ws: Workspace, origin_id: str, preview: dict[str, Any]) -> None:
    applied = ws.client.post(
        f"/sharing/origins/{origin_id}/pull",
        json={"preview_id": preview["preview_id"], "choices": preview["answers"]},
    ).json()
    assert applied["ok"] is True, applied


def choice(preview: dict[str, Any], choice_id: str) -> dict[str, Any]:
    return next(row for row in preview["choices"] if row["choice_id"] == choice_id)


@dataclass
class Pair:
    theirs: Workspace
    ours: Workspace
    origin_id: str
    goal: str
    second: str
    preview: dict[str, Any]


@pytest.fixture()
def pair(tmp_path: Path) -> Pair:
    """`theirs` (Ada) published G with X and write-up/notes.tex; `ours` pulled
    it; both then edited X and the file, and Ada pushed again, labelled. The
    preview is ours' Pull of that second checkpoint."""
    theirs = workspace(tmp_path / "theirs")
    origin_id = create_origin(theirs, tmp_path / "group")
    g = goal(theirs, "Null congruence")
    node(theirs, "X", "x0", g)
    write_up(theirs, "base\n")
    first = push(theirs, origin_id, "Ada")
    ours = workspace(tmp_path / "ours")
    attached = ours.client.post(
        "/sharing/origins/attach", json={"folder": str(tmp_path / "group")}
    ).json()
    assert attached["ok"] is True, attached
    apply(ours, origin_id, pull_preview(ours, origin_id, first))
    node(theirs, "X", "x theirs", g, update=True)
    write_up(theirs, "base\ntheir line\n")
    second = push(theirs, origin_id, "Ada", label="Ricci contraction")
    node(ours, "X", "x ours", g, update=True)
    write_up(ours, "base\nour line\n")
    return Pair(theirs, ours, origin_id, g, second, pull_preview(ours, origin_id, second))


# --- the preview ----------------------------------------------------------------


def test_a_preview_names_each_unit_and_side_it_shows(pair: Pair) -> None:
    """Each side by its checkpoint and collaborator name; the note's label is
    the history listing's to give, since a Pull reads no note."""
    preview = pair.preview
    x = uid(pair.ours, "X")
    side = f"{pair.origin_id}:{pair.second}"

    unit = choice(preview, f"unit:node:{x}")
    assert unit["unit"] == {"family": "node", "id": x, "name": "X"}
    assert unit["contribution"] == {"family": "goal", "id": pair.goal, "name": "Null congruence"}
    assert unit["copies"] == []
    notes = choice(preview, f"unit:research_file:{NOTES}")
    assert notes["unit"]["name"] == "write-up/notes.tex"
    assert preview["sides"] == [{
        "side": side,
        "origin_id": pair.origin_id,
        "checkpoint_id": pair.second,
        "collaborator_name": "Ada",
    }]
    names = preview["plan"]["names"]
    assert all(key in names for key in preview["plan"]["writes"])
    assert all(f"node:{key}" in names for key in preview["plan"]["assessments"])


def test_keeping_both_names_each_copy_and_the_label_the_user_types(pair: Pair) -> None:
    x = uid(pair.ours, "X")
    node_choice, file_choice = f"unit:node:{x}", f"unit:research_file:{NOTES}"
    kept = resolve(
        pair.ours, pair.origin_id, pair.preview, {node_choice: "keep_both", file_choice: "keep_both"}
    )

    (copy,) = choice(kept, node_choice)["copies"]
    assert copy["family"] == "node" and copy["id"] != x
    assert copy["name"] == f"X_{copy['id'][len('node-'):][:6].upper()}"
    assert kept["plan"]["names"][f"node:{copy['id']}"] == copy["name"]
    assert kept["plan"]["names"][f"node:{x}"] == "X"
    label = next(row for row in kept["choices"] if row["kind"] == "label")
    assert label["unit"] == copy and label["selected"] == "suffix"
    (renamed,) = choice(kept, file_choice)["copies"]
    c8 = pair.second[:8]
    assert renamed["name"] == f"write-up/notes_{c8}.tex"
    substitutions = {event["family"]: event for event in kept["plan"]["substitutions"]}
    assert substitutions["node"]["from_name"] == "X"
    assert substitutions["node"]["to_name"] == copy["name"]
    assert substitutions["node"]["continues"] is False
    assert substitutions["research_file"]["from_name"] == "write-up/notes.tex"
    assert substitutions["research_file"]["to_name"] == renamed["name"]
    assert substitutions["research_file"]["continues"] is False
    assert kept["plan"]["renames"] == [{
        "family": "node",
        "id": copy["id"],
        "from": "X",
        "to": copy["name"],
        "held": False,
        "holder": {"family": "node", "id": x, "name": "X"},
    }]

    typed = resolve(
        pair.ours, pair.origin_id, kept,
        {node_choice: "keep_both", file_choice: "keep_both", label["choice_id"]: "X_ADA"},
    )

    assert choice(typed, node_choice)["copies"] == [{**copy, "name": "X_ADA"}]
    assert choice(typed, label["choice_id"])["unit"]["name"] == "X_ADA"
    assert [rename["to"] for rename in typed["plan"]["renames"]] == ["X_ADA"]


def test_a_merge_pulled_back_says_which_of_the_readers_units_each_continues(pair: Pair) -> None:
    """Ada pulls the merge Bob made keeping both: Bob's copy of her version
    continues her X, and Bob's own version arrives beside it, renamed."""
    x = uid(pair.ours, "X")
    node_choice = f"unit:node:{x}"
    apply(pair.ours, pair.origin_id, resolve(pair.ours, pair.origin_id, pair.preview, {
        node_choice: "keep_both", f"unit:research_file:{NOTES}": "workspace",
    }))
    merge = push(pair.ours, pair.origin_id, "Bob", label="Merged")

    back = pull_preview(pair.theirs, pair.origin_id, merge)

    theirs_x = uid(pair.theirs, "X")
    events = {event["to"]: event for event in back["plan"]["substitutions"] if event["family"] == "node"}
    continued = events[theirs_x]
    assert continued["continues"] is True and continued["to_name"] == "X"
    arriving = next(event for to, event in events.items() if to != theirs_x)
    assert arriving["from"] == x and arriving["from_name"] == "X"
    assert arriving["continues"] is False
    assert arriving["to_name"].startswith("X_") and arriving["to_name"] != "X"
    (rename,) = back["plan"]["renames"]
    assert (rename["id"], rename["from"], rename["to"]) == (arriving["to"], "X", arriving["to_name"])
    assert rename["holder"] == {"family": "node", "id": theirs_x, "name": "X"}
    assert back["sides"] == [{"side": f"{pair.origin_id}:{merge}", "origin_id": pair.origin_id,
                              "checkpoint_id": merge, "collaborator_name": "Bob"}]


# --- the other views ------------------------------------------------------------


def test_the_diff_names_each_entry(pair: Pair) -> None:
    right = f"{pair.origin_id}:{pair.second}"
    diff = pair.ours.client.get("/sharing/diff", params={"left": "workspace", "right": right}).json()

    (changed,) = diff["families"]["node"]["changed"]
    assert changed["name"] == "X"
    (notes,) = diff["families"]["research_file"]["changed"]
    assert notes["name"] == "write-up/notes.tex"
    node(pair.ours, "Z", "z", pair.goal)
    later = pair.ours.client.get("/sharing/diff", params={"left": right, "right": "workspace"}).json()
    assert {"family": "node", "id": uid(pair.ours, "Z"), "name": "Z"} in later["families"]["node"]["added"]
    assert {"family": "node_assessment", "id": uid(pair.ours, "Z"), "name": "assessment of Z"} in (
        later["families"]["node_assessment"]["added"]
    )


def test_the_contents_name_each_record(pair: Pair) -> None:
    contents = pair.ours.client.get(
        f"/sharing/origins/{pair.origin_id}/checkpoints/{pair.second}/contents"
    ).json()
    x = uid(pair.ours, "X")

    named = {(row["family"], row["id"]): row["name"] for row in contents["units"]}
    assert named[("node", x)] == "X"
    assert named[("node_assessment", x)] == "assessment of X"
    assert named[("goal", pair.goal)] == "Null congruence"
    assert named[("research_file", NOTES)] == "write-up/notes.tex"


def test_the_draft_names_the_units_its_dispositions_record(pair: Pair) -> None:
    x = uid(pair.ours, "X")
    kept = resolve(pair.ours, pair.origin_id, pair.preview, {
        f"unit:node:{x}": "keep_both", f"unit:research_file:{NOTES}": "keep_both",
    })
    apply(pair.ours, pair.origin_id, kept)

    draft = pair.ours.client.get(f"/sharing/origins/{pair.origin_id}/draft").json()

    (pending,) = [row for row in draft["pending_sources"] if row["source"] == pair.second]
    units = {(unit["family"], unit["id"]): unit for unit in pending["units"]}
    goal_unit = units[("goal", pair.goal)]
    assert goal_unit["name"] == "Null congruence"
    (substitution,) = goal_unit["substitutions"]
    assert (substitution["from_name"], substitution["to_name"]) == ("X", f"X_{substitution['to'][5:11].upper()}")
    file_unit = units[("research_file", NOTES)]
    assert file_unit["name"] == "write-up/notes.tex"
    (renamed,) = file_unit["substitutions"]
    assert renamed["to_name"] == f"write-up/notes_{pair.second[:8]}.tex"


# --- inspection reads -----------------------------------------------------------


def test_a_file_choice_carries_the_bytes_each_side_holds(pair: Pair) -> None:
    route = f"/sharing/origins/{pair.origin_id}/pull/choice"
    params = {"preview_id": pair.preview["preview_id"], "choice_id": f"unit:research_file:{NOTES}"}

    read = pair.ours.client.get(route, params=params).json()

    contents = {side["side"]: side["content"] for side in read["sides"] if side["role"] == "Selected record"}
    ours, theirs = contents["workspace"], contents[f"{pair.origin_id}:{pair.second}"]
    assert (ours["encoding"], ours["data"], ours["size"]) == ("utf-8", "base\nour line\n", 14)
    assert (theirs["encoding"], theirs["data"]) == ("utf-8", "base\ntheir line\n")
    assert ours["object"] != theirs["object"]
    write_up(pair.ours, "base\nedited after the preview\n")
    again = pair.ours.client.get(route, params=params).json()
    held = next(side["content"] for side in again["sides"] if side["side"] == "workspace")
    assert held["object"] == ours["object"]
    assert "data" not in held and "size" not in held


def restricted_note(ws: Workspace, text: str, *, policy: str = "do_not_build") -> str:
    """A `do_not_build` paper with a note `read.md` of ``text``: the note's unit id."""
    row = ws.store.upsert_paper_metadata(
        {
            "inspire_texkey": "Ada:2025", "title": "A paper", "authors": ["Ada"],
            "abstract": "An abstract.", "publication_year": 2025, "bibtex": "@article{x,}",
            "build_policy": policy,
        },
        actor="human",
    )
    path = ws.backend.paths.root / "literature" / str(row["folder"]) / "read.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return file_unit_id(FileAnchor(kind="paper_dir", paper="texkey:Ada:2025"), "read.md")


def test_a_restricted_papers_note_choice_carries_the_bytes_each_side_holds(tmp_path: Path) -> None:
    """The choice is keyed under `research_file`; the workspace holds the note
    as a `restricted_literature_file`."""
    theirs = workspace(tmp_path / "theirs")
    origin_id = create_origin(theirs, tmp_path / "mine", audience="personal")
    note = restricted_note(theirs, "their text\n")
    checkpoint = push(theirs, origin_id, "Ada")
    ours = workspace(tmp_path / "ours")
    attach(ours, tmp_path / "mine")
    restricted_note(ours, "our text\n")
    preview = pull_preview(ours, origin_id, checkpoint)

    read = ours.client.get(f"/sharing/origins/{origin_id}/pull/choice", params={
        "preview_id": preview["preview_id"], "choice_id": f"unit:research_file:{note}",
    }).json()

    contents = {side["side"]: side["content"] for side in read["sides"] if side["role"] == "Selected record"}
    ours_side, theirs_side = contents["workspace"], contents[f"{origin_id}:{checkpoint}"]
    assert (ours_side["encoding"], ours_side["data"], ours_side["size"]) == ("utf-8", "our text\n", 9)
    assert (theirs_side["encoding"], theirs_side["data"], theirs_side["size"]) == ("utf-8", "their text\n", 11)


def test_the_workspace_read_answers_a_file_with_its_bytes(pair: Pair) -> None:
    read = pair.ours.client.get(
        "/sharing/workspace/unit", params={"family": "research_file", "id": NOTES}
    )

    assert read.status_code == 200, read.text
    body = read.json()
    assert body["shape"] == "file"
    assert body["content"]["data"] == "base\nour line\n"
    assert body["content"]["path"] == "write-up/notes.tex"
    incoming = pair.ours.client.get(
        f"/sharing/origins/{pair.origin_id}/checkpoints/{pair.second}/unit",
        params={"family": "research_file", "id": NOTES},
    ).json()
    assert incoming["content"]["object"] != body["content"]["object"]
    missing = pair.ours.client.get(
        "/sharing/workspace/unit",
        params={"family": "research_file", "id": file_unit_id(FileAnchor(kind="project"), "write-up/absent.tex")},
    )
    assert missing.status_code == 400
    assert "has no research_file unit" in missing.json()["detail"]


# --- the names themselves -----------------------------------------------------------


def test_each_family_is_named_by_what_it_is_and_the_unit_it_speaks_of() -> None:
    held: dict[tuple[str, str], dict[str, Any]] = {
        ("node", "node-1"): {"label": "RAYCHAUDHURI"},
        ("goal", "target-1"): {"label": "Null congruence"},
        ("stage", "stage-1"): {"handle": "FOCUS"},
        ("literature_entry", "texkey:Ada:2025"): {
            "identifiers": {"inspire_texkey": "Ada:2025"}, "title": "Focusing"
        },
        ("literature_entry", "arxiv:2502.00002"): {"identifiers": {"arxiv_id": "2502.00002"}, "title": "Shear"},
        ("node_review_judgment", "j-1"): {"node": "node-1"},
        ("node_review_judgment", "j-2"): {"node": "node-gone", "node_label_snapshot": "OLD"},
        ("change_event", "chg-1"): {"target_kind": "target", "target": "target-1"},
        ("product_judgment", "pj-1"): {"product_kind": "prenode", "product_ref": "stage-1"},
        ("communication", "c-1"): {"kind": "report", "target": "target-1"},
        ("imported_material", "imp-1"): {"root": "openphysics-imports/handout.pdf"},
    }

    def read(family: str, unit_id: str) -> dict[str, Any] | None:
        return held.get((family, unit_id))

    working = file_unit_id(
        FileAnchor(kind="working_dir", target="target-1", revision=2, dir="code"), "solver.py"
    )
    beside = file_unit_id(FileAnchor(kind="paper_dir", paper="texkey:Ada:2025"), "notes.md")
    assert display_name("node", "node-1", read) == "RAYCHAUDHURI"
    assert display_name("node_assessment", "node-1", read) == "assessment of RAYCHAUDHURI"
    assert display_name("node_review_judgment", "j-1", read) == "verdict on RAYCHAUDHURI"
    assert display_name("node_review_judgment", "j-2", read) == "verdict on OLD"
    assert display_name("change_event", "chg-1", read) == "change to Null congruence"
    assert display_name("product_judgment", "pj-1", read) == "verdict on FOCUS"
    assert display_name("communication", "c-1", read) == "report on Null congruence"
    assert display_name("literature_entry", "texkey:Ada:2025", read) == "Ada:2025"
    assert display_name("literature_entry", "arxiv:2502.00002", read) == "Shear"
    assert display_name("research_file", working, read) == "solver.py in code of Null congruence"
    assert display_name("restricted_literature_file", beside, read) == "notes.md beside Ada:2025"
    assert display_name("imported_material", "imp-1", read) == "openphysics-imports/handout.pdf"
    assert display_name("record_directory", ".openphysics/record/calculations/r1", read) == (
        ".openphysics/record/calculations/r1"
    )
    assert display_name("node", "node-unknown", read) == "node-unknown"


def test_a_change_record_is_named_by_what_it_records() -> None:
    held = {("node", "node-1"): {"label": "RAYCHAUDHURI"}}

    def read(family: str, unit_id: str) -> dict[str, Any] | None:
        return held.get((family, unit_id))

    def change(**fields: Any) -> str:
        payload = {"target_kind": "node", "target": "node-1", **fields}
        return display_name("change_event", "chg-1", lambda f, u: payload if f == "change_event" else read(f, u))

    assert change(operation="update", field="content") == "update of content on RAYCHAUDHURI"
    assert change(operation="rename", field=None) == "rename of RAYCHAUDHURI"
    assert change(operation="delete", field=None) == "Deletion history for RAYCHAUDHURI"
    assert change(operation=None, field=None) == "change to RAYCHAUDHURI"


def test_a_records_references_are_listed_by_field_family_and_identity() -> None:
    held = {("cluster_node", "cl-2"): {"label": "inner"}}

    def read(family: str, unit_id: str) -> dict[str, Any] | None:
        return held.get((family, unit_id))

    assert unit_references(
        "node", {"dependencies": ["node-1", "node-2"], "target": "target-1", "provenance_report": None}, read
    ) == (
        ("dependencies", "node", "node-1"), ("dependencies", "node", "node-2"), ("target", "goal", "target-1"),
    )
    assert unit_references(
        "stage", {"prenode": "node-3", "target": "target-1", "products": [{"node": "node-4"}]}, read
    ) == (("prenode", "node", "node-3"), ("target", "goal", "target-1"), ("products[].node", "node", "node-4"))
    assert unit_references("cluster_node", {"members": ["node-1", "cl-2"], "graph": "g-1"}, read) == (
        ("graph", "cluster_graph", "g-1"), ("members", "node", "node-1"), ("members", "cluster_node", "cl-2"),
    )
    assert unit_references("communication", {"target": "target-1", "payload": {"artifacts": [
        {"kind": "record_dir", "ref": ".openphysics/record/code/r1"}, {"kind": "file", "ref": "a.txt"},
    ]}}, read) == (
        ("target", "goal", "target-1"),
        ("payload.artifacts[].ref", "record_directory", ".openphysics/record/code/r1"),
    )
    assert unit_references("change_event", {"target_kind": "paper", "target": "texkey:A:1"}, read) == (
        ("target", "literature_entry", "texkey:A:1"),
    )
    assert unit_references("product_judgment", {"product_kind": "file", "product_ref": "a.txt"}, read) == ()


# --- references, held units and what a read takes -------------------------------


def test_a_record_read_names_each_unit_its_references_name(pair: Pair) -> None:
    """The workspace read, a checkpoint read and a choice read each carry the
    units a record's references name, by name."""
    x = uid(pair.ours, "X")
    node(pair.ours, "Y", "y", pair.goal, dependencies=("X",))
    y = uid(pair.ours, "Y")
    goal_ref = {"field": "target", "family": "goal", "id": pair.goal, "name": "Null congruence"}

    here = pair.ours.client.get("/sharing/workspace/unit", params={"family": "node", "id": y}).json()
    there = pair.ours.client.get(
        f"/sharing/origins/{pair.origin_id}/checkpoints/{pair.second}/unit",
        params={"family": "node", "id": x},
    ).json()
    read = pair.ours.client.get(f"/sharing/origins/{pair.origin_id}/pull/choice", params={
        "preview_id": pair.preview["preview_id"], "choice_id": f"unit:node:{x}",
    }).json()

    assert here["references"] == [
        {"field": "dependencies", "family": "node", "id": x, "name": "X"}, goal_ref,
    ]
    assert there["references"] == [goal_ref]
    assert {side["side"] for side in read["sides"]} == {"workspace", f"{pair.origin_id}:{pair.second}"}
    assert all(side["references"] == [goal_ref] for side in read["sides"])


def test_a_substitution_names_its_source_as_its_own_checkpoint_does(tmp_path: Path) -> None:
    """Ada and Bob each keep both of X and push; Ada's Pull of Bob's merge says
    which of her units each of his continues, each of his named as his
    checkpoint names it, not under the label it aligns to."""
    ada = workspace(tmp_path / "ada")
    origin_id = create_origin(ada, tmp_path / "group")
    g = goal(ada, "G")
    node(ada, "X", "x0", g)
    first = push(ada, origin_id, "Ada")
    bob = workspace(tmp_path / "bob")
    attach(bob, tmp_path / "group")
    apply(bob, origin_id, pull_preview(bob, origin_id, first))
    x = uid(ada, "X")
    node(ada, "X", "x ada", g, update=True)
    ada_edits = push(ada, origin_id, "Ada", label="Ada edits")
    node(bob, "X", "x bob", g, update=True)
    bob_edits = push(bob, origin_id, "Bob", label="Bob edits")
    for ws, checkpoint in ((ada, bob_edits), (bob, ada_edits)):
        previewed = pull_preview(ws, origin_id, checkpoint)
        apply(ws, origin_id, resolve(ws, origin_id, previewed, {f"unit:node:{x}": "keep_both"}))
    merged = push(bob, origin_id, "Bob", label="Bob merged")

    back = pull_preview(ada, origin_id, merged)

    contents = ada.client.get(f"/sharing/origins/{origin_id}/checkpoints/{merged}/contents").json()
    published = {(row["family"], row["id"]): row["name"] for row in contents["units"]}
    events = [event for event in back["plan"]["substitutions"] if event["family"] == "node"]
    assert len(events) == 2
    for event in events:
        assert event["from_name"] == published[("node", event["from"])]
        assert event["continues"] is True
    assert {(event["from_name"], event["to_name"]) for event in events} == {
        ("X", next(name for name in labels(ada) if name != "X")),
        (next(name for name in labels(bob) if name != "X"), "X"),
    }


def test_a_held_unit_is_named_as_the_workspace_holds_it_and_its_new_label_said(tmp_path: Path) -> None:
    """Ada's Z comes back from Bob under the label his Pull gave it: her unit is
    named Z, and the choice and the summary say it becomes Bob's label."""
    ada = workspace(tmp_path / "ada")
    origin_id = create_origin(ada, tmp_path / "group")
    g = goal(ada, "G")
    node(ada, "W", "w", g)
    first = push(ada, origin_id, "Ada")
    bob = workspace(tmp_path / "bob")
    attach(bob, tmp_path / "group")
    apply(bob, origin_id, pull_preview(bob, origin_id, first))
    node(ada, "Z", "z by ada", g)
    second = push(ada, origin_id, "Ada", label="Ada Z")
    node(bob, "Z", "z by bob", g)
    apply(bob, origin_id, pull_preview(bob, origin_id, second))
    merged = push(bob, origin_id, "Bob", label="Merged Z")
    z = uid(ada, "Z")
    renamed = next(name for name in labels(bob) if name.startswith("Z_"))

    back = pull_preview(ada, origin_id, merged)

    relabel = choice(back, f"field:node:{z}:label")
    assert relabel["unit"] == {"family": "node", "id": z, "name": "Z", "becomes": renamed}
    assert back["plan"]["names"][f"node:{z}"] == "Z"
    assert back["plan"]["renames"] == [
        {"family": "node", "id": z, "from": "Z", "to": renamed, "held": True, "holder": None},
    ]
    kept = resolve(ada, origin_id, back, {f"field:node:{z}:label": "workspace"})
    assert "becomes" not in choice(kept, f"field:node:{z}:label")["unit"]
    assert [rename for rename in kept["plan"]["renames"] if rename["held"]] == []


def test_a_directory_read_carries_each_members_object(tmp_path: Path) -> None:
    """A member rewritten to the same size is told apart by its object, in the
    workspace's read and a checkpoint's alike."""
    ada = workspace(tmp_path / "ada")
    origin_id = create_origin(ada, tmp_path / "group")
    node(ada, "W", "w", goal(ada, "G"))
    reference = record_directory(ada, "r1", {"out.txt": "base\n"})
    first = push(ada, origin_id, "Ada")
    bob = workspace(tmp_path / "bob")
    attach(bob, tmp_path / "group")
    apply(bob, origin_id, pull_preview(bob, origin_id, first))
    (ada.backend.paths.root / reference / "out.txt").write_text("base\nada\n")
    second = push(ada, origin_id, "Ada")
    (bob.backend.paths.root / reference / "out.txt").write_text("base\nbob\n")
    params = {"family": "record_directory", "id": reference}

    here = bob.client.get("/sharing/workspace/unit", params=params).json()["content"]
    there = bob.client.get(
        f"/sharing/origins/{origin_id}/checkpoints/{second}/unit", params=params
    ).json()["content"]

    def digest(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    assert here["members"] == [{"path": "out.txt", "size": 9, "object": digest("base\nbob\n")}]
    assert there["members"] == [{"path": "out.txt", "size": 9, "object": digest("base\nada\n")}]

    member = bob.client.get("/sharing/workspace/unit", params={**params, "member": "out.txt"})
    assert member.status_code == 200, member.text
    assert member.json()["content"] == {
        "path": "out.txt", "size": 9, "object": digest("base\nbob\n"),
        "data": "base\nbob\n", "encoding": "utf-8",
    }
    missing = bob.client.get("/sharing/workspace/unit", params={**params, "member": "../out.txt"})
    assert missing.status_code == 400, missing.text
    assert missing.json()["detail"] == f"The directory {reference!r} has no member '../out.txt'."


#: The files the audit hook records as opened, while a test listens.
_OPENED: list[str] | None = None
_HOOKED = False


def _audit(event: str, args: tuple[Any, ...]) -> None:
    """Each file opened as a file object: `open` with a mode, whatever opener it
    opens through."""
    if (
        event == "open" and _OPENED is not None and len(args) > 1 and args[1] is not None
        and isinstance(args[0], (str, bytes, os.PathLike))
    ):
        _OPENED.append(os.fsdecode(args[0]))


@pytest.fixture()
def opened() -> Callable[[], AbstractContextManager[list[str]]]:
    """Listening for the files a block opens. An audit hook cannot be removed,
    so it is installed the first time a test asks, and records only inside the
    block."""
    global _HOOKED
    if not _HOOKED:
        sys.addaudithook(_audit)
        _HOOKED = True

    @contextmanager
    def listening() -> Iterator[list[str]]:
        global _OPENED
        _OPENED = []
        try:
            yield _OPENED
        finally:
            _OPENED = None

    return listening


def test_a_workspace_file_is_read_once_for_its_object_and_its_bytes(
    pair: Pair, opened: Callable[[], AbstractContextManager[list[str]]]
) -> None:
    """The hash and the bytes come from one unfollowed pass over the file."""
    notes = str(pair.ours.backend.paths.root / "write-up" / "notes.tex")
    listen = opened

    with listen() as opened_files:
        read = pair.ours.client.get("/sharing/workspace/unit", params={"family": "research_file", "id": NOTES})
    assert read.json()["content"]["data"] == "base\nour line\n"
    assert opened_files.count(notes) == 1
    with listen() as opened_files:
        held = pair.ours.client.get(f"/sharing/origins/{pair.origin_id}/pull/choice", params={
            "preview_id": pair.preview["preview_id"], "choice_id": f"unit:research_file:{NOTES}",
        }).json()
    assert next(side for side in held["sides"] if side["side"] == "workspace")["content"]["size"] == 14
    assert opened_files.count(notes) == 1


def test_a_papers_note_is_among_its_references_as_its_note_file() -> None:
    """A literature entry's `notes[].name` names the note file beside the paper:
    `research_file` for an open paper, `restricted_literature_file` for a
    restricted one, under the paper's `paper_dir` anchor."""
    held = {("goal", "target-1"): {"label": "Null congruence"}}

    def read(family: str, unit_id: str) -> dict[str, Any] | None:
        return held.get((family, unit_id))

    paper = {
        "identity": "texkey:Ada:2025",
        "identifiers": {"inspire_texkey": "Ada:2025"},
        "notes": [{"name": "reading.md", "target": "target-1"}, {"name": "", "target": None}],
    }
    anchor = FileAnchor(kind="paper_dir", paper="texkey:Ada:2025")
    note = file_unit_id(anchor, "reading.md")
    assert unit_references("literature_entry", paper, read) == (
        ("notes[].target", "goal", "target-1"), ("notes[].name", "research_file", note),
    )
    assert unit_references("restricted_literature_entry", paper, read)[1] == (
        "notes[].name", "restricted_literature_file", note,
    )
    assert display_name("research_file", note, lambda family, unit_id: paper if family == "literature_entry" else None) == (
        "reading.md beside Ada:2025"
    )


def test_a_paper_is_referred_to_under_the_family_its_build_policy_gives_it() -> None:
    """A change record names its paper under the literature family the paper's
    `build_policy` gives it in the state read, `literature_entry` for a paper
    the state does not hold; a paper's payload names its note in the note-file
    family of its own policy, whichever family it was read under, and the
    family it was read under where it carries no policy."""
    restricted = {
        "identity": "texkey:Ada:2025", "identifiers": {"inspire_texkey": "Ada:2025"},
        "build_policy": "do_not_build", "notes": [{"name": "reading.md", "target": None}],
    }
    buildable = {**restricted, "identity": "texkey:Bob:2025", "build_policy": "buildable"}
    held = {("literature_entry", "texkey:Ada:2025"): restricted, ("literature_entry", "texkey:Bob:2025"): buildable}

    def read(family: str, unit_id: str) -> dict[str, Any] | None:
        return held.get((family, unit_id))

    def about(paper: str) -> tuple[tuple[str, str, str], ...]:
        return unit_references("change_event", {"target_kind": "paper", "target": paper}, read)

    assert about("texkey:Ada:2025") == (("target", "restricted_literature_entry", "texkey:Ada:2025"),)
    assert about("texkey:Bob:2025") == (("target", "literature_entry", "texkey:Bob:2025"),)
    assert about("texkey:Gone:2025") == (("target", "literature_entry", "texkey:Gone:2025"),)
    note = file_unit_id(FileAnchor(kind="paper_dir", paper="texkey:Ada:2025"), "reading.md")
    for family in ("literature_entry", "restricted_literature_entry"):
        assert unit_references(family, restricted, read) == (
            ("notes[].name", "restricted_literature_file", note),
        ), family
        assert unit_references(family, {**restricted, "build_policy": "buildable"}, read) == (
            ("notes[].name", "research_file", note),
        ), family
    unpoliced = {key: value for key, value in restricted.items() if key != "build_policy"}
    assert unit_references("literature_entry", unpoliced, read) == (("notes[].name", "research_file", note),)
    assert unit_references("restricted_literature_entry", unpoliced, read) == (
        ("notes[].name", "restricted_literature_file", note),
    )


def test_every_live_reference_a_family_declares_is_listed() -> None:
    """`unit_references` lists the live rows each family declares in its own
    `references`; a draft's record names an origin and checkpoints, and the
    units of its dispositions the draft read names, so it lists none."""
    from openphysics.sharing.families import FAMILY_REGISTRY
    from openphysics.sharing.families._names import _REFERENCES

    listed = {family: {field for field, _ in rows} for family, rows in _REFERENCES.items()}
    for name, family in FAMILY_REGISTRY.items():
        live = {field for field, kind in (getattr(family, "references", None) or {}).items() if kind == "live"}
        if name == "workspace_bookkeeping":
            assert name not in listed
            continue
        assert listed.get(name, set()) == live, name


def test_a_held_cluster_the_result_relabels_is_named_as_held_and_said_to_become_the_new_label(
    tmp_path: Path,
) -> None:
    """A cluster is named by its label: one the workspace holds and the
    collaborator's checkpoint relabels is named by the label it carries, and
    the summary says the label it takes."""
    ada = workspace(tmp_path / "ada")
    origin_id = create_origin(ada, tmp_path / "group")
    node(ada, "W", "w", goal(ada, "G"))
    ada.store.store_cluster_node(cluster_id="cluster:horizon", member_ids=["W"])
    first = push(ada, origin_id, "Ada")
    bob = workspace(tmp_path / "bob")
    attach(bob, tmp_path / "group")
    apply(bob, origin_id, pull_preview(bob, origin_id, first))
    # The panel names no write path for a cluster's label; Ada's checkpoint
    # carries the relabel as her database holds it.
    with ada.store._write_transaction() as connection:
        connection.execute(
            "UPDATE cluster_nodes SET label = ?, updated_at = ? WHERE cluster_id = ?",
            ("Horizon and caustic terms", "2026-10-05T09:00:00Z", "cluster:horizon"),
        )
    second = push(ada, origin_id, "Ada", label="Relabelled")
    with bob.store.read_transaction() as connection:
        cluster = str(connection.execute("SELECT uid FROM cluster_nodes").fetchone()["uid"])

    back = pull_preview(bob, origin_id, second)

    assert back["plan"]["names"][f"cluster_node:{cluster}"] == "horizon"
    assert back["plan"]["renames"] == [{
        "family": "cluster_node", "id": cluster, "from": "horizon", "to": "Horizon and caustic terms",
        "held": True, "holder": None,
    }]
    apply(bob, origin_id, back)
    with bob.store.read_transaction() as connection:
        assert connection.execute("SELECT label FROM cluster_nodes").fetchone()["label"] == (
            "Horizon and caustic terms"
        )


@pytest.mark.parametrize(
    ("stored_policy", "asked", "scope", "found"),
    [
        ("buildable", "restricted_literature_entry", (), "buildable"),
        ("do_not_build", "literature_entry", (), None),
        ("do_not_build", "restricted_literature_entry", (), None),
        ("do_not_build", "literature_entry", ("restricted_literature",), "do_not_build"),
    ],
)
def test_context_paper_names_use_the_unit_reads_pair_and_scope(
    tmp_path, stored_policy, asked, scope, found
) -> None:
    from openphysics.sharing.families import CaptureContext
    from openphysics.sharing_surface import _context_read

    ws = workspace(tmp_path / "workspace")
    restricted_note(ws, "note", policy=stored_policy)
    with ws.store.read_transaction() as connection:
        context = CaptureContext(store=ws.store, paths=ws.store.paths, scope=scope, connection=connection)
        paper = _context_read(context)(asked, "texkey:Ada:2025")

    assert (paper and paper["build_policy"]) == found
