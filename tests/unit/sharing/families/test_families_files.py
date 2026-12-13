"""The file and directory families: exactly the coverage table's path classes.

Per `data-model.md` §"Published Unit Families" (the File classes table) and
`sharing.md` §"File anchors". A file family's whole contract is which paths it
claims and under which anchor, so each test states the expected set and asserts
equality: a path class the table assigns to `local` or `projection` appearing in a
plan is the failure these tests exist to catch.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import get_args

import pytest

from openphysics.errors import (
    CaptureUnstableError,
    CheckpointInvalidError,
    ConflictError,
    ValidationError,
)
from openphysics.sharing.canonical import canonical_json, object_hash
from openphysics.sharing.capture import capture, planned_files
from openphysics.sharing.diff import comparable_workspace, state_payloads
from openphysics.sharing.families import (
    SHAPE_BY_FAMILY,
    communication,
    main_agent_file,
    record_directory,
    research_file,
    restricted_literature_file,
    user_note_file,
)
from openphysics.sharing.materialize import materialize
from openphysics.sharing.types import AnchorKind, FileAnchor

import checkpoint_lab


def _entries(plans) -> set[tuple[FileAnchor, str]]:
    return {(plan.anchor, plan.path) for plan in plans}


def test_research_file_plans_are_the_coverage_table_rows(fixture_project) -> None:
    project = FileAnchor(kind="project")
    calculations = FileAnchor(
        kind="working_dir",
        target=fixture_project.target_id,
        revision=0,
        dir="calculations",
    )
    code = FileAnchor(
        kind="working_dir", target=fixture_project.target_id, revision=1, dir="code"
    )
    paper = FileAnchor(kind="paper_dir", paper=fixture_project.buildable_identity)

    plans = research_file.FAMILY.plans(fixture_project.context)
    assert _entries(plans) == {
        (project, "write-up/intro.tex"),
        (project, "write-up/sections/bound.tex"),
        (project, "requirements.txt"),
        (project, ".openphysics/preamble.tex"),
        (calculations, "run.py"),
        (code, "run.py"),
        (paper, "initial-read.md"),
    }
    assert all(plan.family == "research_file" for plan in plans)
    assert all(Path(plan.source).is_file() for plan in plans)


def test_research_file_plans_exclude_every_local_class(fixture_project) -> None:
    """The `local` rows of the coverage table, and the stamp that never travels."""
    plans = research_file.FAMILY.plans(fixture_project.context)
    paths = {plan.path for plan in plans}
    # Each source's path below the fixture's root, which is what the classes
    # name.
    sources = {
        Path(plan.source).relative_to(fixture_project.root).as_posix() for plan in plans
    }
    for excluded in ("__pycache__", ".venv", ".openphysics-target"):
        assert not any(excluded in path for path in paths)
        assert not any(excluded in source for source in sources)
    # An unstamped directory under `code/` has no anchor, so nothing in it travels.
    assert not any("stray" in source for source in sources)
    # A paper's retrieved projection is reconstructed, not published.
    assert not any(source.endswith("cite.bib") for source in sources)
    # The personal folders belong to their own optional families.
    assert not any("user-notes" in source for source in sources)
    assert not any("main_agent" in source for source in sources)


def test_research_file_declares_the_anchors_its_plans_carry(fixture_project) -> None:
    family = research_file.FAMILY
    assert family.anchors == ("project", "working_dir", "paper_dir")
    assert {plan.anchor.kind for plan in family.plans(fixture_project.context)} == set(
        family.anchors
    )


def test_every_file_family_declares_the_anchors_it_plans_under(
    fixture_project,
) -> None:
    """`FileFamily.anchors` is every anchor kind a family's plans carry, beside
    the contribution `anchor` (program ruling R12)."""
    for module in (
        research_file,
        user_note_file,
        main_agent_file,
        restricted_literature_file,
    ):
        family = module.FAMILY
        assert family.anchor in family.anchors
        planned = {plan.anchor.kind for plan in family.plans(fixture_project.context)}
        assert planned <= set(family.anchors), family.name


def test_a_nested_working_directory_stamp_does_not_travel(fixture_project) -> None:
    """`.openphysics-target` is a path class, not a top-level name."""
    working = fixture_project.root / "calculations" / "horizon-thermodynamics.0"
    nested = working / "sub"
    nested.mkdir(parents=True, exist_ok=True)
    (nested / ".openphysics-target").write_text("{}", encoding="utf-8")
    (nested / "kept.py").write_text("x = 1\n", encoding="utf-8")

    paths = {
        plan.path
        for plan in research_file.FAMILY.plans(fixture_project.context)
        if plan.anchor.kind == "working_dir"
    }
    assert "sub/kept.py" in paths
    assert not any(path.endswith(".openphysics-target") for path in paths)


_FILE_FAMILIES = (research_file, user_note_file, main_agent_file, restricted_literature_file)

#: Under each family's base and inside a working directory: nested
#: directories, files named as a directory a walk skips, names with spaces,
#: with characters outside ASCII and with a backslash, names that are almost a
#: directory a walk skips (a backslash in place of the separator, another case,
#: a hidden directory, a trailing dot or space), and directories a walk skips,
#: each holding a file.
_EVERY_CLASS = (
    "deep/er/nested.tex",
    "files/build",
    "files/.venv",
    "a name with spaces.md",
    "zoë ∂ notes.md",
    "back\\slash.md",
    "build\\x.tex",
    "a\\build\\b.tex",
    "Build/x.py",
    ".hidden/x.tex",
    "build./x.tex",
    "dist /x.tex",
    "build/out.py",
    "__pycache__/cached.pyc",
)


def _a_file_of_every_class(fixture_project) -> None:
    """The fixture project with a file of every class beside its own."""
    root = fixture_project.root
    working = root / "calculations" / "horizon-thermodynamics.0"
    for base in (
        root / "write-up",
        root / "user-notes",
        root / ".openphysics" / "main_agent",
        working,
    ):
        for relative in _EVERY_CLASS:
            path = base / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{relative}\n", encoding="utf-8")
    for stamp in ("write-up/.openphysics-target", "write-up/sub/.openphysics-target"):
        (root / stamp).parent.mkdir(parents=True, exist_ok=True)
        (root / stamp).write_text("{}", encoding="utf-8")
    (working / "sub").mkdir(exist_ok=True)
    (working / "sub" / ".openphysics-target").write_text("{}", encoding="utf-8")
    for folder in (fixture_project.buildable_folder, fixture_project.restricted_folder):
        directory = fixture_project.paths.literature_dir / folder
        for name in (".md", "paper.pdf", ".eqmap.json", "source/main.tex", "source/readme.md"):
            (directory / name).parent.mkdir(parents=True, exist_ok=True)
            (directory / name).write_text(f"{name}\n", encoding="utf-8")


def _uncarried(fixture_project) -> list[tuple[object, FileAnchor, str]]:
    """Rows no family's plans claim: each family, its anchor, and the path."""
    project = FileAnchor(kind="project")
    working = FileAnchor(
        kind="working_dir", target=fixture_project.target_id, revision=0, dir="calculations"
    )
    paper = FileAnchor(kind="paper_dir", paper=fixture_project.buildable_identity)
    return [
        (research_file, project, ".openphysics/config.json"),
        (research_file, project, ".claude/settings.local.json"),
        (research_file, project, "openphysics-imports/stray.txt"),
        (research_file, project, "user-notes/x.md"),
        (research_file, project, "write-up/__pycache__/x.pyc"),
        (research_file, working, ".openphysics-target"),
        (research_file, working, "sub/.openphysics-target"),
        (research_file, working, "build/x.py"),
        (research_file, working, "sub/__pycache__/x.pyc"),
        (research_file, paper, "source/main.tex"),
        (research_file, paper, "source/readme.md"),
        (research_file, paper, "cite.bib"),
        (user_note_file, project, "notes.md"),
        (user_note_file, project, "user-notes-old/x.md"),
        (user_note_file, working, "x.md"),
        (main_agent_file, project, ".openphysics/main_agent_old/x.md"),
        # Almost one of the names a plan claims exactly, or almost a note.
        (research_file, project, "requirements_ab12cd34.txt"),
        (research_file, project, "requirements.txt.bak"),
        (research_file, project, "Manifest.toml/x"),
        (research_file, project, ".openphysics/preamble_ab12cd34.tex"),
        (research_file, project, ".openphysics/preamble.tex/x"),
        (research_file, paper, "x.MD"),
    ]


#: Under each anchor kind, a path in each file family's path class there.
_IN_CLASS = {
    "research_file": {"project": "write-up/x.tex", "working_dir": "x.tex", "paper_dir": "x.md"},
    "user_note_file": dict.fromkeys(get_args(AnchorKind), "user-notes/x.md"),
    "main_agent_file": dict.fromkeys(get_args(AnchorKind), ".openphysics/main_agent/x.md"),
    "restricted_literature_file": dict.fromkeys(get_args(AnchorKind), "x.md"),
}


def _an_anchor(fixture_project, kind: str) -> FileAnchor:
    """An anchor of ``kind``: the project, a working directory, a paper's folder."""
    if kind == "working_dir":
        return FileAnchor(
            kind="working_dir", target=fixture_project.target_id, revision=0, dir="calculations"
        )
    if kind == "paper_dir":
        return FileAnchor(kind="paper_dir", paper=fixture_project.restricted_identity)
    return FileAnchor(kind=kind)


def test_a_file_family_carries_exactly_what_its_plans_claim(fixture_project, tmp_path) -> None:
    """`carries` is a function of the anchor and the path alone, read from the
    constants the plans read: true of every plan a family makes over a
    workspace holding a file of every class, false of every path no plan
    claims, and every file row a capture of that workspace writes is one the
    database's reader takes."""
    from openphysics.sharing import database

    _a_file_of_every_class(fixture_project)
    project = FileAnchor(kind="project")

    claimed: set[str] = set()
    for module in _FILE_FAMILIES:
        family = module.FAMILY
        plans = family.plans(fixture_project.context)
        assert plans, family.name
        for plan in plans:
            assert family.carries(plan.anchor, plan.path), (family.name, plan.anchor, plan.path)
            if plan.anchor == project:
                claimed.add(plan.path)
    walked = [
        relative
        for relative in _EVERY_CLASS
        if relative.split("/")[0] not in ("build", "__pycache__")
    ]
    for base in ("write-up", "user-notes", ".openphysics/main_agent"):
        for relative in walked:
            assert f"{base}/{relative}" in claimed, (base, relative)
    assert {"write-up/.openphysics-target", "write-up/sub/.openphysics-target"} <= claimed
    working = {
        plan.path
        for plan in research_file.FAMILY.plans(fixture_project.context)
        if plan.anchor.kind == "working_dir" and plan.anchor.dir == "calculations"
    }
    assert set(walked) <= working
    notes = {
        plan.path
        for module in (research_file, restricted_literature_file)
        for plan in module.FAMILY.plans(fixture_project.context)
        if plan.anchor.kind == "paper_dir"
    }
    assert ".md" in notes

    for module, anchor, path in _uncarried(fixture_project):
        assert not module.FAMILY.carries(anchor, path), (module.FAMILY.name, anchor, path)

    for module in _FILE_FAMILIES:
        family = module.FAMILY
        for kind, path in _IN_CLASS[family.name].items():
            carried = family.carries(_an_anchor(fixture_project, kind), path)
            assert carried is (kind in family.anchors), (family.name, kind, path)

    root = fixture_project.root
    unclaimed = [
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink()
    ]
    unclaimed = [path for path in unclaimed if path not in claimed]
    for base in ("write-up", "user-notes", ".openphysics/main_agent"):
        assert f"{base}/build/out.py" in unclaimed
        assert f"{base}/__pycache__/cached.pyc" in unclaimed
    for path in unclaimed:
        for module in _FILE_FAMILIES:
            assert not module.FAMILY.carries(project, path), (module.FAMILY.name, path)

    snapshot = capture(_context(fixture_project), tmp_path / "staging")
    rows = checkpoint_lab.snapshot_rows(
        snapshot, "SELECT family, anchor, path, object_hash FROM checkpoint_files"
    )
    assert len(rows) >= len(claimed)
    for family, anchor, path, object_hash_ in rows:
        database.file_row(
            {"family": family, "anchor": anchor, "path": path, "object_hash": object_hash_}
        )


def test_user_note_file_plans(fixture_project) -> None:
    assert _entries(user_note_file.FAMILY.plans(fixture_project.context)) == {
        (FileAnchor(kind="project"), "user-notes/reading-list.md")
    }


def test_main_agent_file_plans(fixture_project) -> None:
    assert _entries(main_agent_file.FAMILY.plans(fixture_project.context)) == {
        (FileAnchor(kind="project"), ".openphysics/main_agent/roadmap.md")
    }


def test_restricted_literature_file_plans(fixture_project) -> None:
    """The notes beside a `do_not_build` paper, and only those."""
    assert _entries(
        restricted_literature_file.FAMILY.plans(fixture_project.context)
    ) == {
        (
            FileAnchor(kind="paper_dir", paper=fixture_project.restricted_identity),
            "sceptical-read.md",
        )
    }


def test_a_sessions_transcript_travels_in_no_family(fixture_project) -> None:
    """No family carries an agent's transcript: neither the file a session's
    `transcript_path` names nor a file anywhere under `.openphysics/sharing/`,
    here one in a directory named for the session's provider and id, is
    planned under every scope key (`data-model.md` § Coverage)."""
    root = fixture_project.root
    sharing = root / ".openphysics" / "sharing"
    kept = root / ".openphysics/sharing/transcripts/claude_code/sess-1/older.jsonl"
    kept.parent.mkdir(parents=True)
    shutil.copyfile(fixture_project.transcript_path, kept)

    sources = {
        (root / plan.source).resolve() for plan in planned_files(fixture_project.context)
    }
    assert fixture_project.transcript_path.resolve() not in sources
    assert not any(source.is_relative_to(sharing.resolve()) for source in sources)


def test_record_directory_plans_only_the_rounds_a_report_cited(
    fixture_project,
) -> None:
    plans = record_directory.FAMILY.plans(fixture_project.context)
    assert [plan.unit_id for plan in plans] == [fixture_project.record_dir]
    plan = plans[0]
    assert plan.path == fixture_project.record_dir
    assert plan.fields == {"path": fixture_project.record_dir}
    assert Path(plan.source) == fixture_project.root / fixture_project.record_dir
    # The directory an open round is still writing into has no report citing it.
    assert not any("unfinished" in plan.unit_id for plan in plans)


def test_a_kept_both_record_directory_stays_in_the_capture(
    fixture_project, register_families, tmp_path
) -> None:
    """A Pull that keeps both of a record directory installs the incoming one
    under its deterministic rename, `<name>_<c8>` with `_<n>` from 2, and the
    report of its round still cites `<name>`: the rename is the directory that
    report closed, so it is planned, and the next capture carries it."""
    c8 = "9b2f41c0"
    renamed = (f"{fixture_project.record_dir}_{c8}", f"{fixture_project.record_dir}_{c8}_2")
    for directory in renamed:
        member = fixture_project.root / directory / "derivation.md"
        member.parent.mkdir(parents=True)
        member.write_text(f"# From {directory}\n", encoding="utf-8")
    # The rename of a directory no report cites is as open as that directory.
    uncited = fixture_project.root / f".openphysics/record/code/unfinished.0_R1_{c8}"
    uncited.mkdir(parents=True)
    (uncited / "scratch.md").write_text("# Scratch\n", encoding="utf-8")

    plans = record_directory.FAMILY.plans(fixture_project.context)

    expected = sorted([fixture_project.record_dir, *renamed])
    assert sorted(plan.unit_id for plan in plans) == expected
    for plan in plans:
        assert plan.path == plan.unit_id
        assert plan.fields == {"path": plan.unit_id}
        assert Path(plan.source) == fixture_project.root / plan.unit_id

    register_families(record_directory.FAMILY)
    captured = capture(fixture_project.context, tmp_path / "staging")
    assert sorted(checkpoint_lab.snapshot_payloads(captured)["record_directory"]) == expected


_CITED = ".openphysics/record/code/77ab.2_R1"


@pytest.mark.parametrize(
    "reference,closed",
    [
        (_CITED, True),
        (f"{_CITED}_9b2f41c0", True),
        (f"{_CITED}_9b2f41c0_2", True),
        (f"{_CITED}_9b2f41c0_12", True),
        # A republished rename, renamed again by another keep-both.
        (f"{_CITED}_9b2f41c0_5e11aa07", True),
        # Not the rename form: the counter starts at 2, and `<c8>` is lowercase
        # hex of eight digits.
        (f"{_CITED}_9b2f41c0_1", False),
        (f"{_CITED}_9B2F41C0", False),
        (f"{_CITED}_9b2f41c", False),
        (".openphysics/record/code/77ab.2_R2", False),
        (".openphysics/record/code/77ab.2_R2_9b2f41c0", False),
    ],
)
def test_a_record_directory_is_closed_by_its_own_citation_or_its_originals(
    reference: str, closed: bool
) -> None:
    assert record_directory.is_closed(reference, {_CITED}) is closed


def test_a_symlinked_record_directory_is_not_planned(fixture_project) -> None:
    """A link under a record root, even one named as the rename of a cited
    directory, would carry whatever it points at: it is not a record directory."""
    elsewhere = fixture_project.root.parent / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "secret.md").write_text("# Not a record\n", encoding="utf-8")
    link = fixture_project.root / f"{fixture_project.record_dir}_9b2f41c0"
    link.symlink_to(elsewhere, target_is_directory=True)

    plans = record_directory.FAMILY.plans(fixture_project.context)

    assert [plan.unit_id for plan in plans] == [fixture_project.record_dir]


def test_a_record_directory_that_becomes_a_file_before_its_copy_refuses_the_capture(
    fixture_project, register_families, monkeypatch, tmp_path
) -> None:
    """The copy follows the plan's shape: a planned directory replaced by a file
    stops the capture rather than publishing a one-entry record directory."""
    register_families(record_directory.FAMILY)
    root = fixture_project.root / fixture_project.record_dir
    planned = record_directory.FAMILY.plans

    def plan_then_replace(context):
        plans = planned(context)
        shutil.rmtree(root)
        root.write_text("# Now a file\n", encoding="utf-8")
        return plans

    monkeypatch.setattr(record_directory.FAMILY, "plans", plan_then_replace)

    with pytest.raises(CaptureUnstableError, match="planned as a directory"):
        capture(fixture_project.context, tmp_path / "staging")


def test_every_file_family_carries_no_apply() -> None:
    """A file family's object is its raw bytes, so no store method takes rows."""
    for module in (
        research_file,
        user_note_file,
        main_agent_file,
        restricted_literature_file,
        record_directory,
    ):
        assert module.APPLY is None


# --- plans read on the capture's snapshot ------------------------------------


def _pin(conn) -> None:
    """Take the read transaction's snapshot now, as a capture's first read does."""
    conn.execute("SELECT count(*) FROM sqlite_master").fetchone()


def test_record_directory_plans_on_the_captures_snapshot(fixture_project) -> None:
    """A report landing after the capture's snapshot, citing a directory already
    on disk, reaches neither the capture's `communication` units nor its record
    directories: the checkpoint never carries a directory without the report that
    closes its round."""
    store = fixture_project.store
    later = fixture_project.record_dir.replace("_R1", "_R2")
    reports = communication.FAMILY.unit_ids(fixture_project.context)
    with store.read_transaction() as conn:
        _pin(conn)
        member = fixture_project.root / later / "derivation.md"
        member.parent.mkdir(parents=True)
        member.write_text("# Round two\n", encoding="utf-8")
        store.upsert_communication(
            kind="report",
            role_set="calculator",
            target_id=fixture_project.target_id,
            revision=0,
            round=2,
            payload={
                "summary": "Another round.",
                "artifacts": [{"kind": "record_dir", "ref": later, "file_count": 1}],
            },
        )
        pinned = replace(fixture_project.context, connection=conn)

        assert communication.FAMILY.unit_ids(pinned) == reports
        assert [plan.unit_id for plan in record_directory.FAMILY.plans(pinned)] == [
            fixture_project.record_dir
        ]

    assert [
        plan.unit_id for plan in record_directory.FAMILY.plans(fixture_project.context)
    ] == sorted([fixture_project.record_dir, later])


# --- a record directory's shape ---------------------------------------------


def test_a_record_directory_admits_no_root_kind() -> None:
    """Its field list is `path` and `entries`: a record directory is always a
    directory, so a unit claiming a root kind is refused, whatever the kind."""
    assert record_directory.FAMILY.root_is_file({"path": "x"}) is False
    assert record_directory.FAMILY.file_root_object({"path": "x", "entries": []}) is None
    for kind in ("file", "directory"):
        with pytest.raises(ValidationError, match="root_kind"):
            record_directory.FAMILY.root_is_file({"path": "x", "root_kind": kind})
        with pytest.raises(ValidationError, match="root_kind"):
            record_directory.FAMILY.file_root_object(
                {"path": "x", "root_kind": kind, "entries": []}
            )


def test_a_published_record_directory_claiming_a_file_root_is_invalid(
    empty_project, register_families, origin_store
) -> None:
    """A root row naming an object claims a root that is one file, which a record
    directory never is."""
    register_families(record_directory.FAMILY)
    path = ".openphysics/record/code/abcd.0_R1"
    member = origin_store.write_object(b"# Derivation\n")

    def mutate(conn) -> None:
        conn.execute(
            "INSERT INTO checkpoint_directory_members (family, unit_id, path, object_hash) "
            "VALUES ('record_directory', ?, '', ?)",
            (path, member),
        )

    checkpoint_id = checkpoint_lab.put_database(
        origin_store, mutate, origin=origin_store.identity().origin_id
    )

    with pytest.raises(CheckpointInvalidError, match="root_kind"):
        materialize(origin_store, checkpoint_id, empty_project.paths)


# --- symbolic links inside a directory root ---------------------------------


@pytest.fixture()
def linked_members(fixture_project):
    """A linked file and a linked directory inside the record directory and the
    share import root, each pointing outside the project."""
    outside = fixture_project.root.parent / "outside"
    (outside / "subdir").mkdir(parents=True)
    (outside / "secret.txt").write_text("machine-local bytes\n", encoding="utf-8")
    (outside / "subdir" / "deep.txt").write_text("deeper\n", encoding="utf-8")
    roots = (fixture_project.record_dir, "openphysics-imports/transcripts/a-conversation")
    for root in roots:
        directory = fixture_project.root / root
        (directory / "leak.txt").symlink_to(outside / "secret.txt")
        (directory / "linkdir").symlink_to(outside / "subdir", target_is_directory=True)
    return roots


def _listed(names) -> list[str]:
    return sorted(name for name in names if "leak" in name or "linkdir" in name)


def _context(fixture_project):
    """The fixture's context under every scope key a capture with no origin takes."""
    scope = tuple(key for key in fixture_project.context.scope if key != "bookkeeping")
    return replace(fixture_project.context, scope=scope)


_DIRECTORY_FAMILIES = ("record_directory", "imported_material")


def _listings(snapshot, scope) -> dict[str, list[list[str]]]:
    """Each directory unit a capture carries, its member listing by its root."""
    payloads = checkpoint_lab.snapshot_payloads(snapshot, scope)
    return {
        payload.get("path") or payload["root"]: payload["entries"]
        for family in _DIRECTORY_FAMILIES
        for payload in payloads.get(family, {}).values()
    }


def test_a_linked_member_is_not_captured(fixture_project, linked_members, tmp_path) -> None:
    """A link never travels, inside a directory root as anywhere: its target is a
    fact about one machine (`sharing.md` §"Capture")."""
    context = _context(fixture_project)
    snapshot = capture(context, tmp_path / "staging")

    listings = _listings(snapshot, context.scope)
    assert set(linked_members) <= set(listings)
    for root in linked_members:
        assert _listed(member for member, _ in listings[root]) == [], root
    secret = hashlib.sha256(b"machine-local bytes\n").hexdigest()
    assert secret not in snapshot.objects


def test_a_linked_member_is_not_planned_or_signed(fixture_project, linked_members) -> None:
    assert _listed(plan.path for plan in planned_files(_context(fixture_project))) == []


def test_a_diff_lists_a_root_as_the_capture_does(
    fixture_project, linked_members, tmp_path
) -> None:
    """The Diff reads a root's listing through capture's, so the two agree."""
    context = _context(fixture_project)
    payloads = state_payloads(
        comparable_workspace(fixture_project.store, fixture_project.paths, context.scope)
    )
    captured = checkpoint_lab.snapshot_payloads(
        capture(context, tmp_path / "staging"), context.scope
    )

    assert any(captured.get(family) for family in _DIRECTORY_FAMILIES)
    for family in _DIRECTORY_FAMILIES:
        assert payloads[family] == captured[family]
        for payload in payloads[family].values():
            assert _listed(member for member, _ in payload["entries"]) == []


# --- one stamp, two directories ---------------------------------------------


_WORKING = "calculations/horizon-thermodynamics.0"
_COPY = "calculations/horizon-thermodynamics.0-backup"


def _copy_working_directory(fixture_project, members: dict[str, str]) -> None:
    """A second directory carrying the working directory's stamp."""
    source = fixture_project.root / _WORKING
    copy = fixture_project.root / _COPY
    copy.mkdir()
    shutil.copy2(source / ".openphysics-target", copy / ".openphysics-target")
    for name, body in members.items():
        (copy / name).write_text(body, encoding="utf-8")


@pytest.mark.parametrize(
    "members",
    [
        {"run.py": "print('changed')\n"},
        {"run.py": "print('hi')\n"},
        {"old.py": "print('earlier')\n"},
        {},
    ],
    ids=["same-name-other-bytes", "exact-copy", "other-names", "stamp-only"],
)
def test_two_directories_with_one_stamp_refuse_the_capture_naming_both(
    fixture_project, tmp_path, members
) -> None:
    """A stamp names one directory (`sharing.md` §"File anchors", ruling R48)."""
    _copy_working_directory(fixture_project, members)

    with pytest.raises(ConflictError) as refused:
        capture(_context(fixture_project), tmp_path / "staging")
    assert _WORKING in str(refused.value) and _COPY in str(refused.value)


def test_a_stamp_plans_the_first_directory_carrying_it(fixture_project) -> None:
    """Where two directories carry one stamp, the anchor resolves to the first in
    sorted order, as the install and the backend resolve it, and the other's
    files are never merged in under the same anchor."""
    _copy_working_directory(fixture_project, {"old.py": "print('earlier')\n"})

    planned = [
        plan.source
        for plan in research_file.FAMILY.plans(fixture_project.context)
        if plan.anchor.kind == "working_dir" and plan.anchor.dir == "calculations"
    ]

    assert planned == [str(fixture_project.root / _WORKING / "run.py")]


@pytest.mark.parametrize("name", ["0-link", "latest"])
@pytest.mark.parametrize("points_outside", [False, True])
def test_a_linked_directory_carrying_the_stamp_is_not_a_stamped_directory(
    fixture_project, tmp_path, name: str, points_outside: bool
) -> None:
    """A symbolic link is never a stamped working directory, whether it sorts
    before the real one or after it and whatever it points at (`sharing.md`
    §"File anchors"): it refuses nothing and the anchor resolves to the real
    directory."""
    real = fixture_project.root / _WORKING
    target = real
    if points_outside:
        target = fixture_project.root.parent / "outside-working"
        target.mkdir()
        shutil.copy2(real / ".openphysics-target", target / ".openphysics-target")
        (target / "stale.py").write_text("print('elsewhere')\n", encoding="utf-8")
    (fixture_project.root / "calculations" / name).symlink_to(
        target, target_is_directory=True
    )

    snapshot = capture(_context(fixture_project), tmp_path / "staging")
    planned = [
        plan.source
        for plan in research_file.FAMILY.plans(fixture_project.context)
        if plan.anchor.kind == "working_dir" and plan.anchor.dir == "calculations"
    ]

    anchors = checkpoint_lab.snapshot_rows(snapshot, "SELECT anchor FROM checkpoint_files")
    assert any(json.loads(anchor)["kind"] == "working_dir" for (anchor,) in anchors)
    assert planned == [str(real / "run.py")]


# --- local directory names inside a directory root -------------------------


@pytest.fixture()
def local_members(fixture_project):
    """A `__pycache__/` and a `.venv/` inside the record directory and the share
    import root."""
    roots = (fixture_project.record_dir, "openphysics-imports/transcripts/a-conversation")
    for root in roots:
        directory = fixture_project.root / root
        (directory / "__pycache__").mkdir()
        (directory / "__pycache__" / "run.cpython-312.pyc").write_bytes(b"cache")
        (directory / ".venv").mkdir()
        (directory / ".venv" / "pyvenv.cfg").write_text("home = /usr\n", encoding="utf-8")
    return roots


def _local(names) -> list[str]:
    return sorted(name for name in names if "__pycache__" in name or ".venv" in name)


def test_a_local_directory_inside_a_root_is_not_captured(
    fixture_project, local_members, tmp_path
) -> None:
    """The coverage table's local directory names never travel, inside a record
    directory or an import root as anywhere (`data-model.md`, Coverage)."""
    context = _context(fixture_project)
    snapshot = capture(context, tmp_path / "staging")

    listings = _listings(snapshot, context.scope)
    for root in local_members:
        assert listings[root], root
        assert _local(member for member, _ in listings[root]) == [], root
    assert hashlib.sha256(b"cache").hexdigest() not in snapshot.objects


def test_a_local_directory_inside_a_root_is_not_planned_or_listed_by_a_diff(
    fixture_project, local_members
) -> None:
    context = _context(fixture_project)
    assert _local(plan.path for plan in planned_files(context)) == []
    payloads = state_payloads(
        comparable_workspace(fixture_project.store, fixture_project.paths, context.scope)
    )
    for family in ("record_directory", "imported_material"):
        for payload in payloads[family].values():
            assert _local(member for member, _ in payload["entries"]) == []


# --- a path a capture cannot read --------------------------------------------


def _shared_fixture(tmp_path: Path, project):
    """The fixture project attached to an origin, with one checkpoint published."""
    from install_lab import Share

    from openphysics.sharing import bookkeeping

    share = Share(tmp_path / "share")
    bookkeeping.attach_origin(project.store, share.origin.identity(), share.origin.root)
    first = share.push(project.store)
    return share, project.store, first


def _file_rows(share, checkpoint_id: str) -> list[tuple[dict, str]]:
    """Each file row of the checkpoint's database: its anchor and its path."""
    return [
        (json.loads(anchor), path)
        for anchor, path in checkpoint_lab.rows(
            share.origin, checkpoint_id, "SELECT anchor, path FROM checkpoint_files"
        )
    ]


def _paper_notes(share, checkpoint_id: str) -> list[str]:
    return sorted(
        path for anchor, path in _file_rows(share, checkpoint_id) if anchor["kind"] == "paper_dir"
    )


def _working_files(share, checkpoint_id: str) -> list[str]:
    return sorted(
        f"{anchor['dir']}/{path}"
        for anchor, path in _file_rows(share, checkpoint_id)
        if anchor["kind"] == "working_dir"
    )


def test_a_paper_folder_the_plans_cannot_list_refuses_the_push(
    tmp_path: Path, fixture_project, unreadable
) -> None:
    """An unreadable paper folder is not an empty one: the Push is refused naming
    it, and the checkpoint that stood before still carries the notes."""
    project = fixture_project
    share, store, first = _shared_fixture(tmp_path, project)
    notes = _paper_notes(share, first)
    assert notes
    folder = project.paths.literature_dir / project.buildable_folder
    unreadable(folder)

    with pytest.raises(CaptureUnstableError, match=f"{folder} could not be listed"):
        share.push(store)

    assert share.origin.list_checkpoint_ids() == (first,)
    assert _paper_notes(share, first) == notes


@pytest.mark.parametrize("what", ["stamp", "directory"])
def test_a_stamp_the_capture_cannot_read_refuses_the_push(
    tmp_path: Path, fixture_project, unreadable, what: str
) -> None:
    """An unreadable stamp, or a stamped directory that cannot be searched for
    it, is not an unstamped directory: the Push is refused naming it, and
    nothing is published as removed (`sharing.md` §"File anchors")."""
    project = fixture_project
    share, store, first = _shared_fixture(tmp_path, project)
    working = _working_files(share, first)
    assert "calculations/run.py" in working
    directory = project.root / _WORKING
    unreadable(directory / ".openphysics-target" if what == "stamp" else directory)

    with pytest.raises(CaptureUnstableError, match=f"{directory}/.openphysics-target"):
        share.push(store)

    assert share.origin.list_checkpoint_ids() == (first,)
    assert _working_files(share, first) == working


@pytest.mark.parametrize(
    "relative,mode",
    [
        ("openphysics-imports", 0),
        ("openphysics-imports/transcripts/a-conversation", 0),
        (".openphysics/record/calculations", 0),
        (".openphysics/record/calculations", 0o400),
        ("calculations", 0o400),
        ("write-up", 0),
    ],
)
def test_the_push_preview_route_refuses_a_path_it_cannot_read(
    fixture_project, unreadable, relative: str, mode: int
) -> None:
    """Through the daemon: a refusal naming the path, `{ok: false}` with HTTP 200,
    never a server error."""
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app
    from openphysics.service import BackendService

    backend = BackendService(fixture_project.root, process="daemon")
    client = TestClient(create_app(service=backend), raise_server_exceptions=False)
    created = client.post(
        "/sharing/origins/create",
        json={
            "folder": str(fixture_project.root.parent / "origin"),
            "label": "G",
            "audience": "collaborators",
        },
    )
    origin_id = created.json()["origin"]["origin_id"]
    path = unreadable(fixture_project.root / relative, mode)

    answer = client.post(
        f"/sharing/origins/{origin_id}/push/preview", json={"collaborator_name": "Ada"}
    )

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["ok"] is False
    assert str(path) in body["errors"][0]["message"]


# --- a family's base that is a link ------------------------------------------


def _published_entries(share, checkpoint_id: str, paths) -> set[tuple[str, ...]]:
    """Every file and directory unit a checkpoint carries, by identity and
    published object: a file by its anchor and path, a directory by its root."""
    payloads = checkpoint_lab.published(share.origin, checkpoint_id, paths)
    entries: set[tuple[str, ...]] = set()
    for family, units in payloads.items():
        shape = SHAPE_BY_FAMILY[family]
        for unit_id, payload in units.items():
            if shape == "file":
                anchor = canonical_json(payload["anchor"]).decode("utf-8")
                entries.add((family, anchor, payload["path"], payload["object"]))
            elif shape == "directory":
                root = payload.get("path") or payload["root"]
                entries.add((family, unit_id, root, object_hash(canonical_json(payload))))
    return entries


#: Each family base, and how an entry published from behind it is recognized.
_BEHIND = {
    "calculations": lambda entry: '"dir":"calculations"' in entry[1],
    "code": lambda entry: '"dir":"code"' in entry[1],
    "write-up": lambda entry: entry[2].startswith("write-up/"),
    "literature": lambda entry: '"kind":"paper_dir"' in entry[1],
    "openphysics-imports": lambda entry: entry[2].startswith("openphysics-imports/"),
    ".openphysics/record/calculations": lambda entry: entry[2].startswith(
        ".openphysics/record/calculations/"
    ),
}
_BASES = sorted(_BEHIND)


@pytest.mark.parametrize("base", _BASES)
def test_a_base_that_is_a_link_is_followed_and_publishes_no_removal(
    tmp_path: Path, fixture_project, base: str
) -> None:
    """A family's base moved to another disk and linked back is followed, as the
    install and the backend follow it: the Push carries what is behind it, and a
    Push after nothing changed publishes nothing as removed (`sharing.md`
    §"Capture")."""
    share, store, first = _shared_fixture(tmp_path, fixture_project)
    before = _published_entries(share, first, store.paths)
    assert any(_BEHIND[base](entry) for entry in before), base
    real = fixture_project.root / base
    moved = tmp_path / "elsewhere" / base.replace("/", "_")
    moved.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(real), str(moved))
    real.symlink_to(moved, target_is_directory=True)

    second = share.push(store)
    third = share.push(store)

    assert _published_entries(share, second, store.paths) == before
    assert _published_entries(share, third, store.paths) == before


@pytest.mark.parametrize("base", _BASES)
def test_a_base_whose_link_is_broken_refuses_the_capture(
    tmp_path: Path, fixture_project, base: str
) -> None:
    """A broken link is not an absent base: publishing it as one would publish the
    removal of everything behind it."""
    real = fixture_project.root / base
    shutil.rmtree(real)
    real.symlink_to(tmp_path / "missing", target_is_directory=True)

    with pytest.raises(
        CaptureUnstableError, match=f"{real} is a symbolic link that could not be followed"
    ):
        capture(_context(fixture_project), tmp_path / "staging")


def test_a_stamp_that_is_a_link_is_followed(fixture_project) -> None:
    """The capture reads a linked stamp as the install and the backend read it."""
    directory = fixture_project.root / _WORKING
    stamp = directory / ".openphysics-target"
    kept = fixture_project.root.parent / "kept-stamp"
    shutil.move(str(stamp), str(kept))
    stamp.symlink_to(kept)

    planned = [
        plan.source
        for plan in research_file.FAMILY.plans(fixture_project.context)
        if plan.anchor.kind == "working_dir" and plan.anchor.dir == "calculations"
    ]

    assert planned == [str(directory / "run.py")]
    assert research_file.captured_stamp(directory) == research_file.read_target_stamp(
        directory
    )


def test_an_unreadable_settings_file_refuses_the_push(
    tmp_path: Path, fixture_project, unreadable
) -> None:
    """A settings file that is there and cannot be read would publish the research
    context cleared, so the capture refuses it, naming it."""
    share, store, first = _shared_fixture(tmp_path, fixture_project)
    config = fixture_project.paths.config_path
    assert config.is_file()
    unreadable(config)

    with pytest.raises(CaptureUnstableError, match=f"{config} could not be read"):
        share.push(store)

    assert share.origin.list_checkpoint_ids() == (first,)
