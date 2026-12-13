"""A checkpoint's contents listing and the two unit reads over the routes, per
daemon-api-contract.md §Sharing: each row `{family, id, shape, name, related}`,
`related` the units the row's unit read lists as its references, as
`{family, id}` pairs, each pair once in the order it is first named, and empty
for a file and a directory.

A paper is named under the literature family its `build_policy` gives it, and
its note in that family's note-file family, by the listing, the checkpoint's
unit read and the workspace's unit read alike (`sharing.md` § Display names). A
`do_not_build` paper travels to a personal origin, whose scope carries
`restricted_literature`.

A unit read of a paper under either literature family, or of a paper's note
file under either note-file family, answers from the family that holds it in
the state read, and names that family; one neither family holds is refused in
the sentence the family asked gives. A checkpoint asks the restricted member
of a pair only where its scope carries `restricted_literature`: a hand-made
checkpoint stands for one whose database holds what its scope does not carry.
"""

from __future__ import annotations

import dataclasses
import json
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from openphysics.sharing.canonical import anchor_to_json, canonical_json, file_unit_id
from openphysics.sharing.families import research_file
from openphysics.sharing.types import FileAnchor

from sharing_fixtures import (
    Workspace,
    a_database,
    a_manifest,
    create_origin,
    handle,
    push,
    put_checkpoint,
    workspace,
)


ROW_KEYS = {"family", "id", "shape", "name", "related"}

#: The `do_not_build` paper: its identifiers and its citation identity.
PAPER = {"inspire_texkey": "Ada:2025", "arxiv_id": "2501.00001"}
IDENTITY = "texkey:Ada:2025"
NOTE = file_unit_id(FileAnchor(kind="paper_dir", paper=IDENTITY), "read.md")

#: The `buildable` paper and its note.
PLAIN_IDENTITY = "texkey:Bob:2025"
PLAIN_NOTE = file_unit_id(FileAnchor(kind="paper_dir", paper=PLAIN_IDENTITY), "read.md")

#: A write-up file, under a `project` anchor.
INTRO = file_unit_id(FileAnchor(kind="project"), "write-up/intro.tex")

#: The other family of each pair a paper and its note are named in.
OTHER = {
    "literature_entry": "restricted_literature_entry",
    "restricted_literature_entry": "literature_entry",
    "research_file": "restricted_literature_file",
    "restricted_literature_file": "research_file",
}


def goal(ws: Workspace, label: str) -> str:
    return ws.store.target_create(label=label, deliverables=["a result"], actor="human")["id"]


def node(ws: Workspace, label: str, target: str, dependencies: tuple[str, ...] = ()) -> str:
    ws.store.store_node(
        label=label,
        content=f"{label} holds",
        target=target,
        dependencies=list(dependencies),
        description="a statement",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="human",
    )
    with ws.store.read_transaction() as connection:
        return str(connection.execute("SELECT uid FROM nodes WHERE label = ?", (label,)).fetchone()["uid"])


def write(ws: Workspace, relative: str, body: str) -> None:
    path = ws.backend.paths.root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def record_directory(ws: Workspace, name: str) -> str:
    """A closed round's record directory: one file, and the report citing it."""
    reference = f".openphysics/record/code/{name}"
    write(ws, f"{reference}/run.log", "step 1\n")
    ws.store.upsert_communication(
        kind="report",
        role_set="calculator",
        payload={"summary": name, "artifacts": [{"kind": "record_dir", "ref": reference}]},
    )
    return reference


def restricted_paper(ws: Workspace) -> list[str]:
    """A `do_not_build` paper with one note file beside it; the change records
    about it."""
    row = ws.store.upsert_paper_metadata(
        {
            **PAPER,
            "title": "A paper",
            "authors": ["Ada"],
            "abstract": "An abstract.",
            "publication_year": 2025,
            "bibtex": "@article{x,}",
            "build_policy": "do_not_build",
        },
        actor="human",
    )
    relative = f"literature/{row['folder']}/read.md"
    write(ws, relative, "Notes.\n")
    ws.store.insert_paper_note(paper_id=int(row["paper_id"]), author_role="digester", file_path=relative)
    with ws.store.read_transaction() as connection:
        return [
            str(found["uid"])
            for found in connection.execute(
                "SELECT uid FROM change_log WHERE target_kind = 'paper' ORDER BY id"
            )
        ]


def listed(ws: Workspace, origin_id: str, checkpoint: str) -> dict[tuple[str, str], dict[str, Any]]:
    response = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints/{checkpoint}/contents")
    assert response.status_code == 200, response.text
    rows = {(row["family"], row["id"]): row for row in response.json()["units"]}
    assert len(rows) == len(response.json()["units"])
    return rows


def checkpoint_read(ws: Workspace, origin_id: str, checkpoint: str, family: str, unit_id: str) -> dict[str, Any]:
    response = ws.client.get(
        f"/sharing/origins/{origin_id}/checkpoints/{checkpoint}/unit",
        params={"family": family, "id": unit_id},
    )
    assert response.status_code == 200, response.text
    return response.json()


def workspace_read(ws: Workspace, family: str, unit_id: str) -> dict[str, Any]:
    response = ws.client.get("/sharing/workspace/unit", params={"family": family, "id": unit_id})
    assert response.status_code == 200, response.text
    return response.json()


def pairs(read: dict[str, Any]) -> list[dict[str, str]]:
    """A read's references as a row's `related` holds them."""
    found: dict[tuple[str, str], None] = {}
    for ref in read["references"]:
        found[(ref["family"], ref["id"])] = None
    return [{"family": family, "id": unit_id} for family, unit_id in found]


def plain_paper(ws: Workspace) -> None:
    """A `buildable` paper with one note file beside it."""
    row = ws.store.upsert_paper_metadata(
        {"inspire_texkey": "Bob:2025", "title": "Another paper", "authors": ["Bob"],
         "abstract": "Another abstract.", "publication_year": 2025, "bibtex": "@article{y,}",
         "build_policy": "buildable"},
        actor="human",
    )
    relative = f"literature/{row['folder']}/read.md"
    write(ws, relative, "Plain notes.\n")
    ws.store.insert_paper_note(paper_id=int(row["paper_id"]), author_role="digester", file_path=relative)


@dataclass
class Papers:
    ws: Workspace
    origin_id: str
    checkpoint: str
    node: str
    #: A file of a Goal's working directory, under a `working_dir` anchor.
    calculation: str


def personal_papers(tmp_path: Path) -> Papers:
    """A restricted paper and a plain one, each with its note, a write-up file,
    a node and a working directory's file, pushed to a personal origin."""
    ada = workspace(tmp_path / "ada")
    origin_id = create_origin(ada, tmp_path / "mine", audience="personal")
    restricted_paper(ada)
    plain_paper(ada)
    write(ada, "write-up/intro.tex", "intro\n")
    g = goal(ada, "G")
    a = node(ada, "A", g)
    write(ada, f"calculations/{g}.1/{research_file.TARGET_STAMP_NAME}",
          json.dumps({"target_id": g, "revision": 1}))
    write(ada, f"calculations/{g}.1/calc.py", "x = 1\n")
    calculation = file_unit_id(
        FileAnchor(kind="working_dir", target=g, revision=1, dir="calculations"), "calc.py"
    )
    return Papers(ada, origin_id, push(ada, origin_id), a, calculation)


@pytest.fixture(scope="module")
def papers(tmp_path_factory: pytest.TempPathFactory) -> Papers:
    """`personal_papers`, shared by the tests that only read it."""
    return personal_papers(tmp_path_factory.mktemp("papers"))


def checkpoint_get(ws: Workspace, origin_id: str, checkpoint: str, family: str, unit_id: str) -> Any:
    return ws.client.get(
        f"/sharing/origins/{origin_id}/checkpoints/{checkpoint}/unit",
        params={"family": family, "id": unit_id},
    )


def workspace_get(ws: Workspace, family: str, unit_id: str) -> Any:
    return ws.client.get("/sharing/workspace/unit", params={"family": family, "id": unit_id})


def refused(response: Any) -> str:
    """The sentence of a read the route refused."""
    assert response.status_code == 400, response.text
    return str(response.json()["detail"])


def paper_dir(identity: str) -> str:
    """A `paper_dir` anchor as the checkpoint database's `anchor` column holds it."""
    return canonical_json(anchor_to_json(FileAnchor(kind="paper_dir", paper=identity))).decode("utf-8")


def note_of(identity: str) -> str:
    return file_unit_id(FileAnchor(kind="paper_dir", paper=identity), "read.md")


def a_paper_row(conn: Any, texkey: str, policy: str) -> None:
    conn.execute(
        "INSERT INTO papers (inspire_texkey, folder, title, authors_json, build_policy, added_at, "
        "updated_at) VALUES (?, ?, ?, '[]', ?, '2026-09-27T09:00:00Z', '2026-09-27T09:00:00Z')",
        (texkey, texkey.replace(":", "_"), texkey, policy),
    )


def test_a_row_lists_the_units_its_unit_read_names_and_a_file_or_a_directory_none(tmp_path: Path) -> None:
    ada = workspace(tmp_path / "ada")
    origin_id = create_origin(ada, tmp_path / "group")
    g = goal(ada, "G")
    a, b = node(ada, "A", g), node(ada, "B", g)
    c = node(ada, "C", g, dependencies=("A", "B"))
    write(ada, "write-up/notes.tex", "notes\n")
    record = record_directory(ada, "r1")
    checkpoint = push(ada, origin_id)

    rows = listed(ada, origin_id, checkpoint)

    assert all(set(row) == ROW_KEYS for row in rows.values()), rows
    # A node's dependencies are published sorted by identity, then its Goal.
    assert rows[("node", c)]["related"] == [
        *({"family": "node", "id": dependency} for dependency in sorted((a, b))),
        {"family": "goal", "id": g},
    ]
    assert rows[("node", c)]["related"] == pairs(checkpoint_read(ada, origin_id, checkpoint, "node", c))
    notes = file_unit_id(FileAnchor(kind="project"), "write-up/notes.tex")
    assert (rows[("research_file", notes)]["shape"], rows[("research_file", notes)]["related"]) == ("file", [])
    assert (rows[("record_directory", record)]["shape"], rows[("record_directory", record)]["related"]) == (
        "directory", [],
    )


def test_a_unit_two_fields_name_is_listed_once_though_the_unit_read_names_it_twice(tmp_path: Path) -> None:
    """A node's change record names the node by `node` and by `target`."""
    ada = workspace(tmp_path / "ada")
    origin_id = create_origin(ada, tmp_path / "group")
    a = node(ada, "A", goal(ada, "G"))
    checkpoint = push(ada, origin_id)

    rows = listed(ada, origin_id, checkpoint)

    (change,) = [
        key for key in rows
        if key[0] == "change_event"
        and checkpoint_read(ada, origin_id, checkpoint, *key)["content"].get("node") == a
    ]
    references = checkpoint_read(ada, origin_id, checkpoint, *change)["references"]
    assert [(ref["field"], ref["family"], ref["id"]) for ref in references] == [
        ("node", "node", a), ("target", "node", a),
    ]
    assert rows[change]["related"] == [{"family": "node", "id": a}]


def test_a_clusters_row_lists_its_graph_and_tells_its_member_cluster_from_its_member_node(
    tmp_path: Path,
) -> None:
    """A cluster holding a cluster and a node: its row names the graph, the
    member cluster as a `cluster_node` and the member node as a `node`, as
    both unit reads do."""
    ada = workspace(tmp_path / "ada")
    origin_id = create_origin(ada, tmp_path / "group")
    g = goal(ada, "G")
    node(ada, "A", g)
    b = node(ada, "B", g)
    ada.store.store_cluster_node(cluster_id="cluster:left", member_ids=["A"])
    ada.store.store_cluster_node(cluster_id="cluster:top", member_ids=["cluster:left", "B"])
    with ada.store.read_transaction() as connection:
        clusters = {
            str(row["cluster_id"]): str(row["uid"])
            for row in connection.execute("SELECT cluster_id, uid FROM cluster_nodes")
        }
        (graph,) = [str(row["uid"]) for row in connection.execute("SELECT uid FROM cluster_graphs")]
    checkpoint = push(ada, origin_id)

    rows = listed(ada, origin_id, checkpoint)

    top = ("cluster_node", clusters["cluster:top"])
    assert rows[top]["related"] == [
        {"family": "cluster_graph", "id": graph},
        {"family": "cluster_node", "id": clusters["cluster:left"]},
        {"family": "node", "id": b},
    ]
    for read in (checkpoint_read(ada, origin_id, checkpoint, *top), workspace_read(ada, *top)):
        assert pairs(read) == rows[top]["related"], read


def test_a_restricted_papers_change_record_and_note_are_named_in_its_family_by_every_read(
    tmp_path: Path,
) -> None:
    """The listing, the checkpoint's unit read and the workspace's unit read
    name a `do_not_build` paper as a `restricted_literature_entry` and its note
    as a `restricted_literature_file`."""
    ada = workspace(tmp_path / "ada")
    origin_id = create_origin(ada, tmp_path / "mine", audience="personal")
    changes = restricted_paper(ada)
    assert changes
    checkpoint = push(ada, origin_id)

    rows = listed(ada, origin_id, checkpoint)

    paper = ("restricted_literature_entry", IDENTITY)
    assert ("restricted_literature_file", NOTE) in rows
    assert rows[paper]["related"] == [{"family": "restricted_literature_file", "id": NOTE}]
    for read in (
        checkpoint_read(ada, origin_id, checkpoint, *paper), workspace_read(ada, *paper),
    ):
        assert pairs(read) == rows[paper]["related"], read
    # The note file reads back under the family its paper's row names it by.
    for read in (
        checkpoint_read(ada, origin_id, checkpoint, "restricted_literature_file", NOTE),
        workspace_read(ada, "restricted_literature_file", NOTE),
    ):
        assert (read["family"], read["id"], read["content"]["data"]) == (
            "restricted_literature_file", NOTE, "Notes.\n",
        ), read
    for change in changes:
        row = rows[("change_event", change)]
        assert row["related"] == [{"family": "restricted_literature_entry", "id": IDENTITY}], row
        for read in (
            checkpoint_read(ada, origin_id, checkpoint, "change_event", change),
            workspace_read(ada, "change_event", change),
        ):
            assert pairs(read) == row["related"], read
            assert next(ref for ref in read["references"] if ref["field"] == "target") == {
                "field": "target", "family": "restricted_literature_entry", "id": IDENTITY,
                "name": "Ada:2025",
            }, read


# --- a paper and its note under either of their families ------------------------


def test_every_paper_and_note_the_listing_holds_reads_under_either_name_as_the_family_holding_it(
    papers: Papers,
) -> None:
    """A restricted and a plain paper, a note each: the read under the other
    name of a pair is the read under the row's own family, in the checkpoint
    and in the workspace."""
    ada, origin_id, checkpoint = papers.ws, papers.origin_id, papers.checkpoint

    rows = listed(ada, origin_id, checkpoint)

    paired = [
        (family, unit_id) for family, unit_id in rows
        if family in OTHER and unit_id not in (INTRO, papers.calculation)
    ]
    assert sorted(paired) == sorted([
        ("restricted_literature_entry", IDENTITY), ("literature_entry", PLAIN_IDENTITY),
        ("restricted_literature_file", NOTE), ("research_file", PLAIN_NOTE),
    ])
    for family, unit_id in paired:
        for read in (
            lambda asked: checkpoint_read(ada, origin_id, checkpoint, asked, unit_id),
            lambda asked: workspace_read(ada, asked, unit_id),
        ):
            own = read(family)
            assert (own["family"], own["id"]) == (family, unit_id), own
            assert read(OTHER[family]) == own, (family, unit_id)


def test_after_the_workspace_changes_a_papers_policy_each_side_answers_under_the_family_it_holds_it_in(
    tmp_path: Path,
) -> None:
    papers = personal_papers(tmp_path)
    ada, origin_id, checkpoint = papers.ws, papers.origin_id, papers.checkpoint
    ada.store.update_paper({"inspire_texkey": "Ada:2025"}, set_build_policy="buildable", actor="human")

    for family in ("literature_entry", "restricted_literature_entry"):
        there = checkpoint_read(ada, origin_id, checkpoint, family, IDENTITY)
        here = workspace_read(ada, family, IDENTITY)
        assert (there["family"], there["content"]["build_policy"]) == (
            "restricted_literature_entry", "do_not_build",
        ), family
        assert (here["family"], here["content"]["build_policy"]) == ("literature_entry", "buildable"), family
    for family in ("research_file", "restricted_literature_file"):
        there = checkpoint_read(ada, origin_id, checkpoint, family, NOTE)
        here = workspace_read(ada, family, NOTE)
        assert (there["family"], there["content"]["data"]) == ("restricted_literature_file", "Notes.\n"), family
        assert (here["family"], here["content"]["data"]) == ("research_file", "Notes.\n"), family


def test_a_unit_neither_family_holds_is_refused_in_the_sentence_of_the_family_asked(
    papers: Papers,
) -> None:
    """A paper and a note nothing holds, a node's uid under a literature name,
    and a write-up file and a working directory's file both states hold under
    `research_file` asked under `restricted_literature_file`, which carries
    only a paper's notes."""
    ada, origin_id, checkpoint = papers.ws, papers.origin_id, papers.checkpoint
    nobody = "texkey:Nobody:2025"
    for unit_id, text in ((INTRO, "intro\n"), (papers.calculation, "x = 1\n")):
        for read in (checkpoint_read(ada, origin_id, checkpoint, "research_file", unit_id),
                     workspace_read(ada, "research_file", unit_id)):
            assert (read["family"], read["content"]["data"]) == ("research_file", text)

    for family, unit_id, shape in (
        ("literature_entry", nobody, "unit"),
        ("restricted_literature_entry", nobody, "unit"),
        ("research_file", note_of(nobody), "file"),
        ("restricted_literature_file", note_of(nobody), "file"),
        ("literature_entry", papers.node, "unit"),
        ("restricted_literature_entry", papers.node, "unit"),
        ("restricted_literature_file", INTRO, "file"),
        ("restricted_literature_file", papers.calculation, "file"),
    ):
        assert refused(checkpoint_get(ada, origin_id, checkpoint, family, unit_id)) == (
            f"The checkpoint carries no {family} {shape} {unit_id!r}."
        )
        assert refused(workspace_get(ada, family, unit_id)) == f"The workspace has no {family} unit {unit_id!r}."


#: The listings of the checkpoint's papers and file rows one `unit()` read
#: made before the stage that taught the reads the pair, for the family that
#: holds the unit (`8859d329a`, measured on this scenario): a plain paper, a
#: restricted paper and a restricted note, each under its own family, as
#: `(list_papers, list_checkpoint_files)`. A paper's references name its note,
#: whose display name reads the paper again, under `literature_entry` first.
HOLDER_LISTINGS = {
    ("literature_entry", PLAIN_IDENTITY): (2, 0),
    ("restricted_literature_entry", IDENTITY): (3, 0),
    ("restricted_literature_file", NOTE): (0, 1),
}


def test_a_held_unit_read_lists_what_it_listed_before_and_one_under_the_other_name_lists_once_more(
    papers: Papers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Counted in one `unit()` call: the store's `list_papers` and
    `list_checkpoint_files`, on every store a read opens."""
    from openphysics.store import OpenPhysicsStore

    surface = papers.ws.backend.sharing
    checkpoint_read(papers.ws, papers.origin_id, papers.checkpoint, "literature_entry", PLAIN_IDENTITY)
    counts: Counter[str] = Counter()
    for name in ("list_papers", "list_checkpoint_files"):
        real = getattr(OpenPhysicsStore, name)

        def counted(self: Any, *args: Any, _real: Any = real, _name: str = name, **kwargs: Any) -> Any:
            counts[_name] += 1
            return _real(self, *args, **kwargs)

        monkeypatch.setattr(OpenPhysicsStore, name, counted)

    def listings(family: str, unit_id: str) -> tuple[int, int]:
        counts.clear()
        surface.unit(papers.origin_id, papers.checkpoint, family=family, unit_id=unit_id)
        return counts["list_papers"], counts["list_checkpoint_files"]

    for (family, unit_id), before in HOLDER_LISTINGS.items():
        assert listings(family, unit_id) == before, family
    for asked, held in (("literature_entry", "restricted_literature_entry"), ("research_file", "restricted_literature_file")):
        unit_id = IDENTITY if held.endswith("_entry") else NOTE
        own = sum(HOLDER_LISTINGS[(held, unit_id)])
        assert sum(listings(asked, unit_id)) <= own + 1, asked


# --- hand-made checkpoints --------------------------------------------------------


@dataclass
class Handmade:
    ws: Workspace
    #: A collaborators origin and its checkpoint, whose scope lacks
    #: `restricted_literature` and whose database holds a `do_not_build`
    #: paper and its note beside a plain paper and its note.
    group: str
    lacking: str
    #: A personal origin and its checkpoint, whose scope carries the key and
    #: whose database holds one note under both note-file families.
    mine: str
    both: str


HIDDEN, PLAIN, BOTH = "texkey:Hid:2025", "texkey:Plain:2025", "texkey:Both:2025"


@pytest.fixture(scope="module")
def handmade(tmp_path_factory: pytest.TempPathFactory) -> Handmade:
    root = tmp_path_factory.mktemp("handmade")
    ada = workspace(root / "ada")
    group_id = create_origin(ada, root / "group")
    mine_id = create_origin(ada, root / "mine", audience="personal")
    group, mine = handle(root / "group"), handle(root / "mine")
    hidden_note = group.write_object(b"Hidden notes.\n")
    plain_note = group.write_object(b"Plain notes.\n")
    plain_bytes = mine.write_object(b"Read as a plain note.\n")
    restricted_bytes = mine.write_object(b"Read as a restricted note.\n")
    note_rows = (
        "INSERT INTO checkpoint_files (family, anchor, path, object_hash) VALUES (?, ?, 'read.md', ?)"
    )

    def lacking_rows(conn: Any) -> None:
        a_paper_row(conn, "Hid:2025", "do_not_build")
        a_paper_row(conn, "Plain:2025", "buildable")
        conn.executemany(note_rows, [("restricted_literature_file", paper_dir(HIDDEN), hidden_note),
                                     ("research_file", paper_dir(PLAIN), plain_note)])

    def both_rows(conn: Any) -> None:
        a_paper_row(conn, "Both:2025", "buildable")
        conn.executemany(note_rows, [("research_file", paper_dir(BOTH), plain_bytes),
                                     ("restricted_literature_file", paper_dir(BOTH), restricted_bytes)])

    database = a_database(lacking_rows)
    manifest = a_manifest(group, database, name="Bob", created_at="2026-09-27T09:00:00Z")
    assert "restricted_literature" not in manifest.scope
    lacking = put_checkpoint(group, manifest, database)
    database = a_database(both_rows)
    both = put_checkpoint(mine, dataclasses.replace(
        a_manifest(mine, database, name="Bob", created_at="2026-09-27T09:00:00Z"),
        scope=("restricted_literature",),
    ), database)
    for origin_id, checkpoint in ((group_id, lacking), (mine_id, both)):
        row = ada.client.get(f"/sharing/origins/{origin_id}/checkpoints/{checkpoint}").json()
        assert row["arrival"] == "complete", row
    return Handmade(ada, group_id, lacking, mine_id, both)


def test_a_checkpoint_whose_scope_lacks_restricted_literature_asks_no_restricted_family(
    handmade: Handmade,
) -> None:
    """The hidden paper and note are found under neither name, the restricted
    family asked is refused in the scope's sentence before the id is parsed,
    and the plain paper and note read under the restricted names as their
    own. A member read of a paper is refused as the family asked refuses it."""
    ada, origin_id, checkpoint = handmade.ws, handmade.group, handmade.lacking

    def detail(family: str, unit_id: str, **extra: str) -> str:
        return refused(ada.client.get(
            f"/sharing/origins/{origin_id}/checkpoints/{checkpoint}/unit",
            params={"family": family, "id": unit_id, **extra},
        ))

    assert detail("literature_entry", HIDDEN) == f"The checkpoint carries no literature_entry unit {HIDDEN!r}."
    assert detail("restricted_literature_entry", HIDDEN) == (
        f"The checkpoint carries no restricted_literature_entry unit {HIDDEN!r}."
    )
    assert detail("research_file", note_of(HIDDEN)) == (
        f"The checkpoint carries no research_file file {note_of(HIDDEN)!r}."
    )
    assert detail("restricted_literature_file", note_of(HIDDEN)) == (
        f"The checkpoint carries no restricted_literature_file unit {note_of(HIDDEN)!r}."
    )
    assert detail("restricted_literature_file", "not json") == (
        "The checkpoint carries no restricted_literature_file unit 'not json'."
    )
    assert detail("restricted_literature_entry", PLAIN, member="a.txt") == (
        f"The checkpoint carries no restricted_literature_entry unit {PLAIN!r}."
    )
    assert detail("literature_entry", PLAIN, member="a.txt") == "Only a directory unit has members."
    entry = checkpoint_read(ada, origin_id, checkpoint, "restricted_literature_entry", PLAIN)
    assert entry == checkpoint_read(ada, origin_id, checkpoint, "literature_entry", PLAIN)
    assert entry["family"] == "literature_entry"
    note = checkpoint_read(ada, origin_id, checkpoint, "restricted_literature_file", note_of(PLAIN))
    assert (note["family"], note["content"]["data"]) == ("research_file", "Plain notes.\n")


def test_a_note_both_note_families_hold_is_read_under_each_name_as_its_own(handmade: Handmade) -> None:
    """A checkpoint whose scope carries `restricted_literature` holding one
    note under both note-file families: the family asked answers."""
    ada, origin_id, checkpoint = handmade.ws, handmade.mine, handmade.both
    assert {key for key in listed(ada, origin_id, checkpoint) if key[1] == note_of(BOTH)} == {
        ("research_file", note_of(BOTH)), ("restricted_literature_file", note_of(BOTH)),
    }

    for family, text in (
        ("research_file", "Read as a plain note.\n"),
        ("restricted_literature_file", "Read as a restricted note.\n"),
    ):
        read = checkpoint_read(ada, origin_id, checkpoint, family, note_of(BOTH))
        assert (read["family"], read["content"]["data"]) == (family, text)


# --- the workspace's read under the other name: one snapshot, one fence -----------


def a_restricted_workspace(tmp_path: Path) -> Workspace:
    ada = workspace(tmp_path / "ada")
    restricted_paper(ada)
    return ada


def test_the_workspace_reads_under_the_other_name_in_one_read_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restricted note asked under `research_file` and a restricted paper
    under `literature_entry` each open one read transaction; and a policy
    changed between the two families' asks does not reach the read."""
    ada = a_restricted_workspace(tmp_path)
    surface = ada.backend.sharing
    store = surface._store
    opened: list[None] = []
    transaction = store.read_transaction

    @contextmanager
    def counted() -> Iterator[Any]:
        opened.append(None)
        with transaction() as connection:
            yield connection

    monkeypatch.setattr(store, "read_transaction", counted)
    for family, unit_id in (("research_file", NOTE), ("literature_entry", IDENTITY)):
        opened.clear()
        read = surface.workspace_unit(family=family, unit_id=unit_id)
        assert read["family"] == OTHER[family]
        assert len(opened) == 1, (family, len(opened))

    plans = research_file.FAMILY.plans
    flipped: list[None] = []

    def flipping(context: Any) -> Any:
        found = plans(context)
        if not flipped:
            flipped.append(None)
            ada.store.update_paper({"inspire_texkey": "Ada:2025"}, set_build_policy="buildable", actor="human")
        return found

    monkeypatch.setattr(research_file.FAMILY, "plans", flipping)
    read = surface.workspace_unit(family="research_file", unit_id=NOTE)
    assert flipped
    assert (read["family"], read["content"]["data"]) == ("restricted_literature_file", "Notes.\n")
    assert surface.workspace_unit(family="research_file", unit_id=NOTE)["family"] == "research_file"


def test_a_paper_read_under_the_other_name_reads_the_snapshot_its_first_ask_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The restricted paper made `buildable` once `literature_entry`'s unit ids
    have answered: asked under `literature_entry`, the workspace answers it as
    the `restricted_literature_entry` it held when the read began."""
    from openphysics.sharing.families import literature_entry

    ada = a_restricted_workspace(tmp_path)
    unit_ids = literature_entry.FAMILY.unit_ids
    flipped: list[None] = []

    def flipping(context: Any) -> Any:
        found = unit_ids(context)
        if not flipped:
            flipped.append(None)
            ada.store.update_paper({"inspire_texkey": "Ada:2025"}, set_build_policy="buildable", actor="human")
        return found

    monkeypatch.setattr(literature_entry.FAMILY, "unit_ids", flipping)
    read = workspace_read(ada, "literature_entry", IDENTITY)

    assert flipped
    assert (read["family"], read["content"]["build_policy"]) == ("restricted_literature_entry", "do_not_build")


def test_a_note_read_under_the_other_name_is_refused_where_a_change_of_the_draft_crossed_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The `sharing_draft` revision moves before the restricted note's file is
    read under `research_file`: the read answers the fence's sentence."""
    from openphysics import sharing_surface

    ada = a_restricted_workspace(tmp_path)
    real = sharing_surface.file_object_read

    def moved(*args: Any, **kwargs: Any) -> Any:
        ada.store.bump_revisions(["sharing_draft"])
        return real(*args, **kwargs)

    monkeypatch.setattr(sharing_surface, "file_object_read", moved)
    assert refused(workspace_get(ada, "research_file", NOTE)) == (
        "The origin draft changed while the workspace was being read; try again."
    )
