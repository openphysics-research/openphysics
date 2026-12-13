"""A Stage, the verdicts on its products and a paper through a Push and a Pull,
and the routes no command reaches, read through the daemon.

Theirs and Ours share one origin. Over a base both hold, both edit a node X and
`write-up/intro.tex`; Theirs then gives X a dependency on a new node N, resolves
one Stage into two nodes and leaves another open, closes a round, casts a
Critic's verdict on each kind of product, files a paper with a note, and writes
a file under each anchor, one that is not UTF-8 and one over 1 MiB, and a
one-file import. Ours pulls the checkpoint, resolving its choices through
`pull/resolve`, and reads it unit by unit through the checkpoint's and the
workspace's routes. A second case stops a Push after its checkpoint is written,
moves the origin's folder, and rebinds it.

`daemon-api-contract.md` § Sharing (the contents, the unit reads, the choice's
read, the resolve, the Push attempts, the rebind); `sharing.md` § Display names,
§ Reconciliation (§ Choices, § Keep-both, removals and support), § Bulk helpers
and their order, § Publishing Push; `data-model.md` § Published Unit Families
(`stage`, `product_judgment`, `literature_entry`, `research_file`).
"""

from __future__ import annotations

import base64
import json
from collections import Counter
from pathlib import Path
from typing import Any

from openphysics.sharing import bookkeeping
from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.families import family_for
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.types import CaptureContext, FileAnchor

from share_e2e import Scenario, Workspace

#: The keys of a contents listing and of each of its rows.
CONTENTS_KEYS = {"origin_id", "checkpoint_id", "units", "database_modified", "database_warning"}
ROW_KEYS = {"family", "id", "shape", "name", "related"}
#: The keys of the workspace's unit read; the checkpoint's adds the origin and
#: the checkpoint it read.
WORKSPACE_KEYS = {
    "family", "id", "shape", "content", "references", "database_modified", "database_warning",
}
UNIT_KEYS = WORKSPACE_KEYS | {"origin_id", "checkpoint_id"}
#: The keys of a choice's read and of each of its sides.
CHOICE_KEYS = {"preview_id", "checkpoint_id", "sides"}
SIDE_KEYS = {"side", "role", "family", "id", "shape", "content", "references"}
#: The keys of a held preview, as a resolve answers it beside `ok`.
PREVIEW_KEYS = {
    "preview_id", "answers", "operation", "origin_id", "checkpoint_id", "base", "scope",
    "revisit", "trust_policy", "prefer_source", "notice", "running_agents",
    "database_modified", "database_warning", "modified_checkpoints", "comparison", "carried",
    "sides", "plan", "choices", "unresolved",
}
#: The keys of an attached origin, as a rebind answers it.
ORIGIN_KEYS = {
    "origin_id", "label", "audience", "format_version", "scope_ceiling", "folder", "available",
    "attached_at", "last_seen_at",
}
#: The tables a Stage, a verdict and a paper are installed into, each with its
#: natural key and the columns that are this workspace's own: a paper's row id
#: and its tier.
TABLES: dict[str, tuple[tuple[str, ...], frozenset[str]]] = {
    "draft_handles": (("draft_handle",), frozenset()),
    "draft_resolution_targets": (("draft_handle", "resolved_node_uid"), frozenset()),
    "product_judgments": (("judgment_id",), frozenset()),
    "papers": (("inspire_texkey",), frozenset({"paper_id", "tier"})),
    "paper_authors": (("position",), frozenset()),
    "paper_tags": (("tag",), frozenset()),
    "paper_notes": (("note_id",), frozenset()),
}
#: The integer row ids a table's rows carry, each compared through the identity
#: of the row it points at.
_NODE = "SELECT uid FROM nodes WHERE node_id = ?"
_PAPER = "SELECT inspire_texkey FROM papers WHERE paper_id = ?"
LINKS: dict[str, dict[str, str]] = {
    "draft_handles": {"origin_node_id": _NODE},
    "draft_resolution_targets": {"resolved_node_id": _NODE},
    "product_judgments": {"node_id": _NODE},
    "paper_authors": {"paper_id": _PAPER},
    "paper_tags": {"paper_id": _PAPER},
    "paper_notes": {"paper_id": _PAPER},
}


def _project(path: str) -> str:
    return file_unit_id(FileAnchor(kind="project"), path)


def _choice(preview: dict[str, Any], choice_id: str) -> dict[str, Any]:
    (choice,) = [c for c in preview["choices"] if c["choice_id"] == choice_id]
    return choice


def _refs(answer: dict[str, Any]) -> set[tuple[str, str]]:
    """A read's references by identity."""
    return {(ref["family"], ref["id"]) for ref in answer["references"]}


def _whole(answer: dict[str, Any]) -> set[tuple[str, str, str, str]]:
    """A read's references whole: each one's field, family, identity and name."""
    return {(ref["field"], ref["family"], ref["id"], ref["name"]) for ref in answer["references"]}


def _related(answer: dict[str, Any]) -> list[dict[str, str]]:
    """A read's references as a contents row's `related` lists them: each unit
    as `{family, id}`, once, in the order it is first named."""
    named = dict.fromkeys((ref["family"], ref["id"]) for ref in answer["references"])
    return [{"family": family, "id": unit_id} for family, unit_id in named]


def _units(*refs: tuple[str, str]) -> list[dict[str, str]]:
    return [{"family": family, "id": unit_id} for family, unit_id in refs]


def _change_rows(workspace: Workspace) -> int:
    with workspace.store.read_transaction() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0])


def _table(workspace: Workspace, table: str) -> list[dict[str, Any]]:
    """``table``'s rows by natural key, each row id read as the identity of the
    row it points at, and without the columns that are this workspace's own."""
    key, dropped = TABLES[table]
    links = LINKS.get(table, {})
    with workspace.store.read_transaction() as conn:
        rows = [dict(row) for row in conn.execute(f"SELECT * FROM {table}").fetchall()]
        for row in rows:
            for column, sql in links.items():
                found = None if row[column] is None else conn.execute(sql, (row[column],)).fetchone()
                row[column] = None if found is None else found[0]
    return sorted(
        ({column: value for column, value in row.items() if column not in dropped} for row in rows),
        key=lambda row: tuple(str(row[column]) for column in key),
    )


def _serialized(workspace: Workspace, family: str, unit_id: str) -> dict[str, Any]:
    """The unit as its family serializes it from ``workspace``'s store."""
    with workspace.store.read_transaction() as conn:
        context = CaptureContext(
            store=workspace.store, paths=workspace.store.paths,
            scope=bookkeeping.SCOPE_KEYS, connection=conn,
        )
        return dict(family_for(family).serialize(context, unit_id))


def _stamped(root: Path, kind: str, goal: str) -> list[Path]:
    """The working directories under ``kind`` whose stamp names ``goal``."""
    found = []
    for stamp in sorted((root / kind).glob("*/.openphysics-target")):
        if json.loads(stamp.read_text(encoding="utf-8"))["target_id"] == goal:
            found.append(stamp.parent)
    return found


def test_a_stage_verdicts_and_a_paper_travel_and_every_unit_reads_through_the_daemon(
    scenario: Scenario,
) -> None:
    theirs, ours = scenario.workspaces_for("Theirs", "Ours")
    folder = scenario.folder("group")
    origin = theirs.create_origin(folder, label="Group", audience="collaborators")
    ours.attach(folder)

    # 1. A base both hold, which both then edit.
    g = theirs.goal("G")
    x = theirs.node("X", "x0", g)
    theirs.write("write-up/intro.tex", "intro, first draft\n")
    base = theirs.push(origin)
    ours.pull(origin, base)
    ours.node("X", "x, ours", g, update=True)
    ours.write("write-up/intro.tex", "intro, ours\n")
    # Ours' own working directory for the Goal, under a name of its own: the
    # Pull's files of the Goal land in it, found by its stamp.
    mine = ours.working_dir("code", "mine", g, {"own.py": "print('mine')\n"})

    # 2. The checkpoint. The resolved Stage's first product is edited after
    # the resolution, which marks its link; the open Stage declares a
    # dependency on that product.
    n = theirs.node("N", "a new support", g)
    theirs.node("X", "x, theirs", g, dependencies=["N"], update=True)
    theirs.write("write-up/intro.tex", "intro, theirs\n")
    resolved, resolved_uid = theirs.stage(
        "resolved", g, products=("P1", "P2"), note="resolved into two results"
    )
    p1, p2 = theirs.uid("P1"), theirs.uid("P2")
    theirs.node("P1", "P1, revised after the resolution", g, update=True)
    opened, opened_uid = theirs.stage("open", g, dependencies=["P1"])
    resolved_prenode, opened_prenode = theirs.uid(resolved), theirs.uid(opened)
    record = theirs.record_directory(
        "r.1_R1", {"run.log": "step 1\n", "sub/deep.txt": "deep\n"}, closed=False
    )
    report = theirs.report(record, summary="round one")
    theirs.working_dir("calculations", "work", g, {"derive.m": "(* a derivation *)\n"})
    code = theirs.working_dir(
        "code", "solver", g, {"solve.py": "print('solved')\n", "lib/util.py": "pass\n"}
    )
    paper = theirs.paper("2401.00001", note="notes.md", target=g)
    texkey = str(paper["inspire_texkey"])
    identity = f"texkey:{texkey}"
    note_path = f"literature/{paper['folder']}/notes.md"
    theirs.write("requirements.txt", "numpy\n")
    theirs.write(".openphysics/preamble.tex", "\\newcommand{\\half}{\\frac12}\n")
    binary = b"\xff\xfe\x00 not text \x80"
    theirs.write("write-up/figure.bin", binary)
    limit = 1024 * 1024
    theirs.write("write-up/exact.dat", b"E" * limit)
    large = limit + 1
    theirs.write("write-up/large.dat", b"L" * large)
    theirs.file_import("imp-00000000000000aa", "openphysics-imports/handout.pdf", b"%PDF handout")
    verdicts = {
        "prenode": theirs.verdict("prenode", opened, g, report=report),
        "file": theirs.verdict("file", "write-up/intro.tex", g, report=report),
        "note": theirs.verdict("file", note_path, g),
        "directory": theirs.verdict("directory", code, g),
        "completion": theirs.verdict("target_completion", g, g),
    }
    revision = int(theirs.store.target_get(g)["revision"])
    brief = theirs.briefs[(g, revision)]

    # The Push confirms the attempt its preview recorded.
    previewed = theirs.push_preview(origin)
    counts = previewed["counts"]
    confirmed = theirs.share("push", origin, previewed["attempt_id"])
    assert confirmed["ok"] is True and confirmed["state"] == "recorded", confirmed
    ck = confirmed["checkpoint_id"]
    assert ck == previewed["checkpoint_id"]
    side = f"{origin}:{ck}"

    def working(kind: str, path: str) -> str:
        return file_unit_id(
            FileAnchor(kind="working_dir", target=g, revision=revision, dir=kind), path
        )

    note = file_unit_id(FileAnchor(kind="paper_dir", paper=identity), "notes.md")
    intro = _project("write-up/intro.tex")
    # Every unit the scenario made, by the name § Display names gives it.
    made = {
        ("goal", g): "G",
        ("node", x): "X",
        ("node", n): "N",
        ("node", p1): "P1",
        ("node", p2): "P2",
        ("node", resolved_prenode): resolved,
        ("node", opened_prenode): opened,
        ("stage", resolved_uid): resolved,
        ("stage", opened_uid): opened,
        ("communication", report): "report",
        ("communication", brief): "brief on G",
        ("record_directory", record): record,
        ("imported_material", "imp-00000000000000aa"): "openphysics-imports/handout.pdf",
        ("literature_entry", identity): texkey,
        ("research_file", note): f"notes.md beside {texkey}",
        ("research_file", working("calculations", "derive.m")): "derive.m in calculations of G",
        ("research_file", working("code", "solve.py")): "solve.py in code of G",
        ("research_file", working("code", "lib/util.py")): "lib/util.py in code of G",
        ("product_judgment", verdicts["prenode"]): f"verdict on {opened}",
        ("product_judgment", verdicts["file"]): "verdict on write-up/intro.tex",
        ("product_judgment", verdicts["note"]): f"verdict on {note_path}",
        ("product_judgment", verdicts["directory"]): f"verdict on {code}",
        ("product_judgment", verdicts["completion"]): "verdict on G",
        **{
            ("research_file", _project(path)): path
            for path in (
                "write-up/intro.tex", "write-up/figure.bin", "write-up/exact.dat",
                "write-up/large.dat",
                "requirements.txt", ".openphysics/preamble.tex",
            )
        },
    }

    # 3. The listing and a Diff: what the checkpoint adds to Ours names a file
    # under each anchor and the record directory.
    assert ours.checkpoints(origin)[ck]["arrival"] == "complete"
    diff = ours.share("diff", "workspace", side)
    added_files = {
        (entry["anchor"]["kind"], entry["path"])
        for entry in diff["families"]["research_file"]["added"]
    }
    assert {
        ("project", "requirements.txt"), ("working_dir", "solve.py"), ("paper_dir", "notes.md"),
    } <= added_files
    assert [entry["id"] for entry in diff["families"]["record_directory"]["added"]] == [record]

    # 4. The Pull. The first preview leaves the node's and the file's choices
    # open and settles the rest by default: the additions, and X's
    # dependencies as a relationship from the incoming side.
    preview = ours.pull_preview(origin, ck)
    node_choice = f"unit:node:{x}"
    file_choice = f"unit:research_file:{intro}"
    assert set(preview["unresolved"]) == {node_choice, file_choice}
    settled = [c for c in preview["choices"] if c["choice_id"] not in preview["unresolved"]]
    assert all(c["selected"] == side for c in settled), settled
    assert {c["choice_id"] for c in settled if c["kind"] != "addition"} == {
        f"relationship:node:{x}:dependencies"
    }
    additions = {(c["unit"]["family"], c["unit"]["id"]) for c in settled if c["kind"] == "addition"}
    assert {
        ("node", n), ("node", p1), ("node", p2), ("stage", resolved_uid), ("stage", opened_uid),
        ("literature_entry", identity), ("record_directory", record),
        ("communication", report), ("communication", brief),
        ("imported_material", "imp-00000000000000aa"),
        ("product_judgment", verdicts["file"]), ("product_judgment", verdicts["completion"]),
    } <= additions

    def choice_read(preview_id: str, choice_id: str) -> tuple[int, Any]:
        status, answer = ours.daemon.call(
            "GET", f"/sharing/origins/{origin}/pull/choice",
            query={"preview_id": preview_id, "choice_id": choice_id},
        )
        if status == 200:
            assert set(answer) == CHOICE_KEYS, answer
            assert (answer["preview_id"], answer["checkpoint_id"]) == (preview_id, ck), answer
            assert all(set(row) == SIDE_KEYS for row in answer["sides"]), answer
        return status, answer

    status, read = choice_read(preview["preview_id"], node_choice)
    assert status == 200, read
    sides = {row["side"]: row for row in read["sides"]}
    assert set(sides) == {"workspace", side}
    assert {row["role"] for row in sides.values()} == {"Selected record"}
    assert sides["workspace"]["content"]["content"] == "x, ours"
    assert sides[side]["content"]["content"] == "x, theirs"
    assert _whole(sides["workspace"]) == {("target", "goal", g, "G")}
    assert _whole(sides[side]) == {("dependencies", "node", n, "N"), ("target", "goal", g, "G")}
    status, read = choice_read(preview["preview_id"], file_choice)
    assert status == 200, read
    sides = {row["side"]: row for row in read["sides"]}
    assert set(sides) == {"workspace", side}
    assert {row["role"] for row in sides.values()} == {"Selected record"}
    assert sides["workspace"]["content"]["data"] == "intro, ours\n"
    assert sides[side]["content"]["data"] == "intro, theirs\n"
    assert sides["workspace"]["references"] == [] and sides[side]["references"] == []

    def resolve(preview_id: str, choices: dict[str, str]) -> dict[str, Any]:
        status, answer = ours.daemon.call(
            "POST", f"/sharing/origins/{origin}/pull/resolve",
            body={"preview_id": preview_id, "choices": choices},
        )
        assert status == 200 and answer["ok"] is True, answer
        assert set(answer) == {"ok", *PREVIEW_KEYS}, answer
        assert answer["preview_id"] != preview_id
        assert (answer["origin_id"], answer["checkpoint_id"]) == (origin, ck), answer
        assert answer["answers"] == choices, answer
        return answer

    # Keeping both of X and declining N leaves two support choices open, each
    # naming N: Ours' own X's and the kept copy's. The copy's label choice is
    # settled by its suffix.
    answers = {node_choice: "keep_both", file_choice: "workspace", f"unit:node:{n}": "workspace"}
    answered = resolve(preview["preview_id"], answers)
    own, copy = f"support:node:{x}:node:{n}", f"support:node:{x}@{side}:node:{n}"
    assert set(answered["unresolved"]) == {own, copy}
    for choice_id in (own, copy):
        assert _choice(answered, choice_id)["related"]["id"] == n
    assert _choice(answered, f"label:node:{x}@{side}")["selected"] == "suffix"
    # The answered preview's choices read through the same route: the kept
    # copy under the fresh identity the plan gives it, N as the support each
    # copy requires.
    ((fresh_copy,),) = [[copy_ref["id"] for copy_ref in _choice(answered, node_choice)["copies"]]]
    supports = {("workspace", "Required support", n), (side, "Required support", n)}
    for choice_id, held_sides in (
        (own, {("workspace", "Selected record", x), (side, "Selected record", x), *supports}),
        (copy, {("workspace", "Selected record", fresh_copy), (side, "Selected record", x), *supports}),
        (f"label:node:{x}@{side}", {
            ("workspace", "Selected record", fresh_copy), (side, "Selected record", x),
        }),
    ):
        status, read = choice_read(answered["preview_id"], choice_id)
        assert status == 200, read
        assert {(row["side"], row["role"], row["id"]) for row in read["sides"]} == held_sides, read
        for row in read["sides"]:
            if row["id"] == fresh_copy or (row["side"], row["id"]) == ("workspace", n):
                assert row["content"] is None and row["references"] == [], row
            elif row["id"] == x:
                assert row["content"]["content"] == ("x, ours" if row["side"] == "workspace" else "x, theirs")
            else:
                assert _whole(row) == {("target", "goal", g, "G")}, row
    status, unknown = choice_read(answered["preview_id"], f"unit:node:node-{'0' * 32}")
    assert status == 400, unknown

    # One `include`, with every answer so far, settles both.
    last = resolve(answered["preview_id"], {**answers, copy: "include"})
    assert last["unresolved"] == []
    applied = ours.apply(origin, last)
    assert applied["ok"] is True and applied["applied"] is True and applied["warnings"] == [], applied
    status, refused = choice_read(preview["preview_id"], node_choice)
    assert status == 400 and preview["preview_id"] in refused["detail"], refused

    # 5. The checkpoint, read.
    draft, changes = ours.draft(origin), _change_rows(ours)
    contents = ours.daemon.get(f"/sharing/origins/{origin}/checkpoints/{ck}/contents")
    assert set(contents) == CONTENTS_KEYS, contents.keys()
    assert (contents["origin_id"], contents["checkpoint_id"]) == (origin, ck)
    assert (contents["database_modified"], contents["database_warning"]) == (False, None)
    rows = {(row["family"], row["id"]): row for row in contents["units"]}
    assert len(rows) == len(contents["units"])
    assert all(set(row) == ROW_KEYS for row in rows.values())
    assert Counter(row["shape"] for row in rows.values()) == {
        "unit": counts["units"], "file": counts["files"], "directory": counts["directories"],
    }
    assert {key: rows[key]["name"] for key in made if key in rows} == made
    for choice in preview["choices"]:
        unit = choice["unit"]
        assert unit["name"] == rows[(unit["family"], unit["id"])]["name"], choice

    def unit_read(family: str, unit_id: str, **query: str) -> tuple[int, Any]:
        return ours.daemon.call(
            "GET", f"/sharing/origins/{origin}/checkpoints/{ck}/unit",
            query={"family": family, "id": unit_id, **query},
        )

    units: dict[tuple[str, str], dict[str, Any]] = {}
    for key in rows:
        status, answer = unit_read(*key)
        assert status == 200, (key, answer)
        assert set(answer) == UNIT_KEYS, answer
        assert (answer["origin_id"], answer["checkpoint_id"]) == (origin, ck), answer
        assert (answer["family"], answer["id"], answer["shape"]) == (*key, rows[key]["shape"])
        units[key] = answer
    # Every reference names a unit the checkpoint lists, by the name its row
    # gives it.
    for answer in units.values():
        for ref in answer["references"]:
            assert ref["name"] == rows[(ref["family"], ref["id"])]["name"], (answer["id"], ref)
    # Every row lists as `related` the units its unit read names, each once in
    # the order first named: none for a file or a directory.
    for key, row in rows.items():
        assert row["related"] == _related(units[key]), (key, row["related"])
        if row["shape"] != "unit":
            assert row["related"] == [], key
    assert rows[("stage", resolved_uid)]["related"] == _units(
        ("node", resolved_prenode), ("goal", g), ("node", p1), ("node", p2),
    )
    assert rows[("stage", opened_uid)]["related"] == _units(("node", opened_prenode), ("goal", g))
    assert rows[("product_judgment", verdicts["prenode"])]["related"] == _units(
        ("node", opened_prenode), ("goal", g), ("communication", brief),
        ("communication", report), ("stage", opened_uid),
    )
    assert rows[("product_judgment", verdicts["file"])]["related"] == _units(
        ("goal", g), ("communication", brief), ("communication", report),
    )
    # The completion verdict names its Goal twice, by `target` and by
    # `product_ref`: the row lists it once.
    for kind in ("note", "directory", "completion"):
        assert rows[("product_judgment", verdicts[kind])]["related"] == _units(
            ("goal", g), ("communication", brief),
        ), kind
    paper_changes = [
        key for key, answer in units.items()
        if key[0] == "change_event" and answer["content"].get("target_kind") == "paper"
    ]
    assert paper_changes
    for key in paper_changes:
        assert rows[key]["related"] == _units(("literature_entry", identity)), key
    assert _whole(units[("stage", resolved_uid)]) == {
        ("prenode", "node", resolved_prenode, resolved), ("target", "goal", g, "G"),
        ("products[].node", "node", p1, "P1"), ("products[].node", "node", p2, "P2"),
    }
    assert [product["node"] for product in units[("stage", resolved_uid)]["content"]["products"]] == [
        p1, p2,
    ]
    assert _whole(units[("product_judgment", verdicts["prenode"])]) == {
        ("node", "node", opened_prenode, opened), ("target", "goal", g, "G"),
        ("product_ref", "stage", opened_uid, opened),
        ("report", "communication", report, "report"), ("brief", "communication", brief, "brief on G"),
    }
    assert _whole(units[("communication", report)]) == {
        ("payload.artifacts[].ref", "record_directory", record, record),
    }
    assert _whole(units[("literature_entry", identity)]) == {
        ("notes[].target", "goal", g, "G"),
        ("notes[].name", "research_file", note, f"notes.md beside {texkey}"),
    }
    assert _refs(units[("stage", resolved_uid)]) == {
        ("node", resolved_prenode), ("goal", g), ("node", p1), ("node", p2),
    }
    assert _refs(units[("stage", opened_uid)]) == {("node", opened_prenode), ("goal", g)}
    assert _refs(units[("node", x)]) == {("node", n), ("goal", g)}
    assert _refs(units[("product_judgment", verdicts["prenode"])]) == {
        ("node", opened_prenode), ("goal", g), ("stage", opened_uid),
        ("communication", report), ("communication", brief),
    }
    assert _refs(units[("product_judgment", verdicts["file"])]) == {
        ("goal", g), ("communication", report), ("communication", brief),
    }
    for kind in ("note", "directory", "completion"):
        assert _refs(units[("product_judgment", verdicts[kind])]) == {
            ("goal", g), ("communication", brief),
        }
    assert _refs(units[("literature_entry", identity)]) == {("research_file", note), ("goal", g)}
    text = units[("research_file", intro)]["content"]
    assert (text["encoding"], text["data"]) == ("utf-8", "intro, theirs\n")
    figure = units[("research_file", _project("write-up/figure.bin"))]["content"]
    assert (figure["encoding"], figure["data"]) == ("base64", base64.b64encode(binary).decode())
    exact = units[("research_file", _project("write-up/exact.dat"))]["content"]
    assert (exact["size"], exact["encoding"], exact["data"]) == (limit, "utf-8", "E" * limit)
    sized = units[("research_file", _project("write-up/large.dat"))]["content"]
    assert sized["size"] == large and "data" not in sized and "encoding" not in sized
    directory = units[("record_directory", record)]["content"]
    assert [member["path"] for member in directory["members"]] == ["run.log", "sub/deep.txt"]
    status, member = unit_read("record_directory", record, member="sub/deep.txt")
    assert status == 200 and member["content"]["data"] == "deep\n", member
    status, unknown = unit_read("node", "node-00000000000000000000000000000000")
    assert status == 400, unknown
    status, unknown = unit_read("record_directory", record, member="sub/absent.txt")
    assert status == 400, unknown

    # 6. The workspace, read: what Ours holds of each unit is what the
    # checkpoint holds, but for Ours' own X and its assessment, the file Ours
    # kept, and Theirs' two updates of X since the base, which the keep-both
    # binds to the kept copy.
    updates = {
        key for key, answer in units.items()
        if key[0] == "change_event" and answer["content"].get("node") == x
        and answer["content"].get("operation") != "create"
    }
    assert len(updates) == 2, updates
    assert all(_refs(units[key]) == {("node", x)} for key in updates), updates
    differing = set()
    helds: dict[tuple[str, str], dict[str, Any]] = {}
    for key, answer in units.items():
        status, held = ours.daemon.call(
            "GET", "/sharing/workspace/unit", query={"family": key[0], "id": key[1]}
        )
        assert status == 200 and set(held) == WORKSPACE_KEYS, (key, held)
        expected ={k: v for k, v in answer.items() if k not in ("origin_id", "checkpoint_id")}
        helds[key] = held
        if held != expected:
            differing.add(key)
    assert differing == {("node", x), ("node_assessment", x), ("research_file", intro), *updates}
    kept = next(
        row["uid"] for row in ours.nodes().values()
        if row["content"] == "x, theirs" and row["uid"] != x
    )
    assert kept == fresh_copy
    status, held = ours.daemon.call("GET", "/sharing/workspace/unit", query={"family": "node", "id": kept})
    assert status == 200 and held["content"]["content"] == "x, theirs", held
    # What Ours holds of the five: its own X, under the direct concern the
    # keep-both gives it; the file it kept; Theirs' updates of X bound to the
    # kept copy. The checkpoint's listing names them as the checkpoint does.
    assert helds[("node", x)]["content"]["content"] == "x, ours"
    assert "concern" not in units[("node_assessment", x)]["content"]
    # Both copies kept take the one concern a keep-both raises.
    status, copied = ours.daemon.call(
        "GET", "/sharing/workspace/unit", query={"family": "node_assessment", "id": kept}
    )
    assert status == 200 and copied["content"]["concern"]["reason"], copied
    assert helds[("node_assessment", x)]["content"]["concern"] == copied["content"]["concern"]
    assert helds[("research_file", intro)]["content"]["data"] == "intro, ours\n"
    held_exact = helds[("research_file", _project("write-up/exact.dat"))]["content"]
    assert (held_exact["size"], held_exact["data"]) == (limit, "E" * limit)
    held_large = helds[("research_file", _project("write-up/large.dat"))]["content"]
    assert held_large["size"] == large and "data" not in held_large
    for key in updates:
        assert (helds[key]["content"]["node"], helds[key]["content"]["target"]) == (kept, kept), key
    assert rows[("node_assessment", x)]["name"] == "assessment of X"
    assert {rows[key]["name"] for key in updates} == {
        "update of content on X", "update of dependencies on X",
    }
    assert ours.draft(origin) == draft and _change_rows(ours) == changes

    # 7. The stores: the tables a Stage, a verdict and a paper are installed
    # into, each holding rows on both sides; and every unit of the checkpoint
    # but the five that differ, as its family serializes it.
    for table in TABLES:
        held = _table(ours, table)
        assert held and held == _table(theirs, table), table
    with ours.store.read_transaction() as conn:
        ((tier,),) = conn.execute("SELECT tier FROM papers").fetchall()
    assert (paper["tier"], tier) == (2, 1)
    for key, row in rows.items():
        if row["shape"] == "unit" and key not in differing:
            assert _serialized(ours, *key) == _serialized(theirs, *key), key

    # 8. The disk and the draft.
    assert (ours.root / note_path).read_text(encoding="utf-8") == "Notes on 2401.00001.\n"
    (calculations,) = _stamped(ours.root, "calculations", g)
    assert (calculations / "derive.m").is_file()
    (solver,) = _stamped(ours.root, "code", g)
    assert solver == ours.root / mine and (solver / "own.py").is_file()
    assert (solver / "solve.py").is_file() and (solver / "lib/util.py").is_file()
    staging = ours.root / ".openphysics/sharing/staging"
    assert not staging.exists() or list(staging.iterdir()) == []

    # 9. Objects that are gone: a file's and a record directory member's. A
    # read of either is refused naming the object.
    def remove(object_hash: str) -> str:
        (folder / "objects" / object_hash[:2] / object_hash).unlink()
        return object_hash

    gone_file = remove(units[("research_file", _project("requirements.txt"))]["content"]["object"])
    members = {member["path"]: member["object"] for member in directory["members"]}
    gone_member = remove(members["sub/deep.txt"])
    for (status, answer), gone in (
        (unit_read("research_file", _project("requirements.txt")), gone_file),
        (unit_read("record_directory", record, member="sub/deep.txt"), gone_member),
        (unit_read("record_directory", record), gone_member),
    ):
        assert status == 400 and gone in answer["detail"], answer
    status, member = unit_read("record_directory", record, member="run.log")
    assert status == 200 and member["content"]["data"] == "step 1\n", member
    again = ours.daemon.get(f"/sharing/origins/{origin}/checkpoints/{ck}/contents")
    assert {(row["family"], row["id"]) for row in again["units"]} == set(rows)


def test_a_stopped_push_is_listed_until_retried_and_a_moved_folder_is_rebound(
    scenario: Scenario,
) -> None:
    """Step 5 of the second Push fails in a daemon that keeps running."""
    (solo,) = scenario.workspaces_for("Solo", faults={"Solo": {"record_fails_on": [2]}})
    vault = scenario.folder("vault")
    origin = solo.create_origin(vault, label="Vault", audience="personal")
    g = solo.goal("G")
    solo.node("N", "n0", g)

    def attempts() -> Any:
        return solo.daemon.get(f"/sharing/origins/{origin}/push-attempts")

    solo.push(origin)
    assert attempts() == []
    solo.node("N", "n1", g, update=True)
    second = solo.push_preview(origin)
    assert attempts() == []
    refused = solo.refused("push", origin, second["attempt_id"]).answer
    attempt = refused["attempt"]
    assert attempt["state"] == "published", refused
    (listed,) = attempts()
    assert set(listed) == {"attempt_id", "checkpoint_id", "state", "detail"}
    assert listed == attempt
    assert "injected: the draft could not be written" in listed["detail"]

    # The folder moves while the daemon runs: the origin reads unavailable
    # until it is rebound, and the rebinding keeps the draft and the attempt.
    draft = solo.draft(origin)
    moved = vault.with_name("vault-moved")
    vault.rename(moved)
    (row,) = solo.share("origins")
    assert row["available"] is False
    status, rebound = solo.daemon.call(
        "POST", f"/sharing/origins/{origin}/rebind", body={"folder": str(moved)}
    )
    assert status == 200 and rebound["ok"] is True, rebound
    assert set(rebound) == {"ok", "origin", "draft"} and set(rebound["origin"]) == ORIGIN_KEYS, rebound
    assert rebound["origin"]["origin_id"] == origin
    assert (rebound["origin"]["label"], rebound["origin"]["audience"]) == ("Vault", "personal")
    assert (rebound["origin"]["folder"], rebound["origin"]["available"]) == (str(moved), True)
    assert rebound["draft"] == draft
    assert attempts() == [attempt]

    # The retry records the attempt; the next Push publishes into the folder's
    # new place.
    retried = solo.share("push", origin, second["attempt_id"])
    assert retried["state"] == "recorded" and retried["checkpoint_id"] == second["checkpoint_id"]
    assert attempts() == []
    solo.node("N", "n2", g, update=True)
    third = solo.push(origin)
    assert (moved / "checkpoints" / third / "checkpoint.json").is_file()

    # A folder holding another origin is refused, the binding and the draft as
    # they were.
    other = OriginStore.create(scenario.folder("other"), label="Other", audience="personal")
    draft = solo.draft(origin)
    status, refusal = solo.daemon.call(
        "POST", f"/sharing/origins/{origin}/rebind", body={"folder": str(scenario.folder("other"))}
    )
    assert status == 200 and refusal["ok"] is False, refusal
    assert other.identity().origin_id in refusal["errors"][0]["message"]
    (row,) = solo.share("origins")
    assert (row["folder"], row["available"]) == (str(moved), True)
    assert solo.draft(origin) == draft
