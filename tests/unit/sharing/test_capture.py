"""Capture: the workspace read into a checkpoint's database, its files staged
as objects, and the manifest naming both."""

from __future__ import annotations

import json
import lzma
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import CaptureUnstableError, ValidationError
from openphysics.sharing import SHARING_FORMAT_VERSION
from openphysics.sharing.canonical import canonical_json, object_hash
from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.capture import (
    build_manifest,
    capture,
    SIGNATURE_REVISION_KEYS,
    input_signature,
)
from openphysics.sharing.types import (
    CapturedSnapshot,
    CaptureContext,
    FileAnchor,
    FileEntry,
    FilePlan,
)
from openphysics.store import OpenPhysicsStore
from openphysics.version import backend_version

from fake_families import FakeDirectoryFamily, FakeFileFamily, FakeUnitFamily


def a_context(store: OpenPhysicsStore, *scope: str) -> CaptureContext:
    return CaptureContext(store=store, paths=store.paths, scope=tuple(scope))


def built(snapshot: CapturedSnapshot, sql: str) -> list[tuple[Any, ...]]:
    """What ``sql`` reads from the database a capture built."""
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "checkpoint.db"
        path.write_bytes(lzma.decompress(Path(snapshot.database_path).read_bytes()))
        conn = sqlite3.connect(path)
        try:
            return [tuple(row) for row in conn.execute(sql)]
        finally:
            conn.close()


FILE_ROWS = "SELECT family, anchor, path, object_hash FROM checkpoint_files ORDER BY family, anchor, path"
MEMBER_ROWS = (
    "SELECT family, unit_id, path, object_hash FROM checkpoint_directory_members "
    "ORDER BY family, unit_id, path"
)


def test_a_unit_familys_units_are_written_through_its_install_helper(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    applied_rows: list[list[dict[str, Any]]],
) -> None:
    """A unit is a row of the checkpoint's database, written by the helper an
    install writes it with, and no object (sharing.md § `capture.py`)."""
    payload = {"uid": "node-a", "label": "Γ", "kind": "stable"}
    register_families(FakeUnitFamily(units={"node-a": payload}, APPLY="apply_shared_nodes"))

    snapshot = capture(a_context(workspace), tmp_path / "staging")

    assert applied_rows == [[payload]]
    assert snapshot.objects == {}
    assert Path(snapshot.database_path) == tmp_path / "staging" / "database.db.xz"
    assert not (tmp_path / "staging" / "build").exists()


def test_the_database_is_created_from_the_schema_alone(
    workspace: OpenPhysicsStore, tmp_path: Path, register_families: Any
) -> None:
    """No initialization row a project seeds, and nothing in any local table:
    the database holds what the families wrote and SQLite's own bookkeeping."""
    from openphysics.store.migration import SCHEMA_VERSION

    register_families(FakeUnitFamily(units={"node-a": {"uid": "node-a"}}))
    snapshot = capture(a_context(workspace), tmp_path / "staging")

    assert snapshot.database.schema_version == SCHEMA_VERSION
    assert built(snapshot, "PRAGMA user_version") == [(SCHEMA_VERSION,)]
    tables = [
        name
        for (name,) in built(
            snapshot, "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        )
    ]
    held = [
        name
        for name in tables
        if built(snapshot, f'SELECT COUNT(*) FROM "{name}"') != [(0,)]
    ]
    assert held == []
    assert built(snapshot, "PRAGMA journal_mode") == [("delete",)]


def test_the_build_applies_each_family_in_the_bulk_helper_order(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sender's build writes through the install helpers in `APPLY_ORDER`,
    whatever order the registry lists the families in."""
    order: list[str] = []

    def record(name: str) -> Any:
        def helper(self: OpenPhysicsStore, rows: Any) -> None:
            order.append(name)

        return helper

    for family_name, helper_name in (
        ("node", "apply_shared_nodes"),
        ("goal", "apply_shared_goals"),
        ("stage", "apply_shared_stages"),
    ):
        monkeypatch.setattr(OpenPhysicsStore, helper_name, record(family_name), raising=False)

    register_families(
        FakeUnitFamily(units={"node-a": {"uid": "node-a"}}, APPLY="apply_shared_nodes"),
        FakeUnitFamily(
            units={"stage-a": {"uid": "stage-a"}}, name="stage", APPLY="apply_shared_stages"
        ),
        FakeUnitFamily(
            units={"target-a": {"id": "target-a"}}, name="goal", APPLY="apply_shared_goals"
        ),
    )

    capture(a_context(workspace), tmp_path / "staging")
    assert order == ["goal", "node", "stage"]


def test_a_settings_familys_unit_travels_in_the_manifest_and_writes_no_row(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    applied_rows: list[list[dict[str, Any]]],
) -> None:
    register_families(
        FakeUnitFamily(
            units={"project": {"research_question": "why"}},
            name="research_context",
            APPLY=None,
        )
    )

    snapshot = capture(a_context(workspace), tmp_path / "staging")

    assert snapshot.settings == {"research_context": {"research_question": "why"}}
    assert applied_rows == []


def test_a_directory_family_with_a_store_helper_writes_its_own_fields(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    record_directory: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its unit's fields are rows through its helper, and its members are
    member rows beside them."""
    from openphysics.sharing.types import DirectoryPlan

    applied: list[list[dict[str, Any]]] = []

    def apply_shared_imports(self: OpenPhysicsStore, rows: Any) -> None:
        applied.append([dict(row) for row in rows])

    monkeypatch.setattr(
        OpenPhysicsStore, "apply_shared_imports", apply_shared_imports, raising=False
    )
    plan = record_directory("openphysics-imports/notes", {"a.md": "one\n"})
    register_families(
        FakeDirectoryFamily(
            directory_plans=(
                DirectoryPlan(
                    family="imported_material",
                    unit_id="imp-0123456789abcdef",
                    path=plan.path,
                    source=plan.source,
                    fields={"import_id": "imp-0123456789abcdef", "source": "copy"},
                ),
            ),
            name="imported_material",
            APPLY="apply_shared_imports",
        )
    )

    snapshot = capture(a_context(workspace), tmp_path / "staging")

    assert len(applied) == 1
    assert applied[0][0]["import_id"] == "imp-0123456789abcdef"
    assert applied[0][0]["source"] == "copy"
    assert built(snapshot, MEMBER_ROWS) == [
        ("imported_material", "imp-0123456789abcdef", "", None),
        ("imported_material", "imp-0123456789abcdef", "a.md", object_hash(b"one\n")),
    ]


def test_a_file_familys_object_is_the_files_raw_bytes(
    workspace: OpenPhysicsStore, tmp_path: Path, register_families: Any, project_file: Any
) -> None:
    plan = project_file("write-up/intro.tex", "\\section{One}\n")
    register_families(FakeFileFamily(file_plans=(plan,)))

    snapshot = capture(a_context(workspace), tmp_path / "staging")

    expected = object_hash(b"\\section{One}\n")
    assert built(snapshot, FILE_ROWS) == [
        ("research_file", '{"kind":"project"}', "write-up/intro.tex", expected)
    ]
    staged = Path(snapshot.objects[expected])
    assert staged == tmp_path / "staging" / "objects" / expected[:2] / expected
    assert staged.read_bytes() == b"\\section{One}\n"


def test_a_directory_is_its_root_row_and_a_row_per_member(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    record_directory: Any,
) -> None:
    plan = record_directory(
        ".openphysics/record/code/77ab.2_R1",
        {"solver.py": "print(1)\n", "notes/why.md": "because\n"},
    )
    register_families(FakeDirectoryFamily(directory_plans=(plan,)))

    snapshot = capture(a_context(workspace), tmp_path / "staging")

    unit = ".openphysics/record/code/77ab.2_R1"
    assert built(snapshot, MEMBER_ROWS) == [
        ("record_directory", unit, "", None),
        ("record_directory", unit, "notes/why.md", object_hash(b"because\n")),
        ("record_directory", unit, "solver.py", object_hash(b"print(1)\n")),
    ]
    assert set(snapshot.objects) == {object_hash(b"because\n"), object_hash(b"print(1)\n")}


def test_identical_bytes_are_one_object(
    workspace: OpenPhysicsStore, tmp_path: Path, register_families: Any, project_file: Any
) -> None:
    first = project_file("write-up/a.tex", "same\n")
    second = project_file("write-up/b.tex", "same\n")
    register_families(FakeFileFamily(file_plans=(first, second)))

    snapshot = capture(a_context(workspace), tmp_path / "staging")

    assert len({row[3] for row in built(snapshot, FILE_ROWS)}) == 1
    assert len(built(snapshot, FILE_ROWS)) == 2
    assert len(snapshot.objects) == 1


def test_an_optional_family_travels_only_under_its_scope_key(
    workspace: OpenPhysicsStore, tmp_path: Path, register_families: Any, project_file: Any
) -> None:
    plan = project_file("user-notes/today.md", "notes\n")
    register_families(
        FakeFileFamily(
            file_plans=(plan,),
            name="user_note_file",
            category="optional",
        )
    )

    assert built(capture(a_context(workspace), tmp_path / "out"), FILE_ROWS) == []
    assert [
        row[2] for row in built(capture(a_context(workspace, "user_notes"), tmp_path / "in"), FILE_ROWS)
    ] == ["user-notes/today.md"]


def test_a_file_whose_bytes_keep_moving_refuses_the_capture(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    project_file: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = project_file("write-up/live.tex", "one\n")
    register_families(FakeFileFamily(file_plans=(plan,)))
    path = workspace.paths.root / "write-up/live.tex"
    from openphysics.sharing import capture as capture_module

    real_signature = capture_module._file_signature
    writes = {"count": 0}

    def moving_signature(target: Path) -> tuple[int, int]:
        writes["count"] += 1
        if writes["count"] % 2 == 0:
            path.write_text("x" * writes["count"], encoding="utf-8")
        return real_signature(target)

    monkeypatch.setattr(capture_module, "_file_signature", moving_signature)

    with pytest.raises(CaptureUnstableError) as raised:
        capture(a_context(workspace), tmp_path / "staging")
    assert "live.tex" in str(raised.value)


def test_a_file_that_settles_on_the_third_copy_is_captured(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    project_file: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = project_file("write-up/settling.tex", "final\n")
    register_families(FakeFileFamily(file_plans=(plan,)))
    from openphysics.sharing import capture as capture_module

    real_signature = capture_module._file_signature
    reads = {"count": 0}

    def settling_signature(target: Path) -> tuple[int, int]:
        reads["count"] += 1
        # The first two copies each straddle a write; the third does not.
        if reads["count"] in {2, 4}:
            return (0, 0)
        return real_signature(target)

    monkeypatch.setattr(capture_module, "_file_signature", settling_signature)

    snapshot = capture(a_context(workspace), tmp_path / "staging")
    assert built(snapshot, FILE_ROWS)[0][3] == object_hash(b"final\n")
    assert not list((tmp_path / "staging" / "objects").glob("*.tmp"))


def test_a_planned_file_gone_before_its_copy_refuses_the_capture(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    project_file: Any,
) -> None:
    """A file removed between the read of the plans and the copy is refused as
    one that keeps moving, naming the path (`sharing.md` §"Capture", step 2)."""
    plan = project_file("write-up/scratch.tex", "scratch\n")
    register_families(FakeFileFamily(file_plans=(plan,)))
    (workspace.paths.root / "write-up/scratch.tex").unlink()

    with pytest.raises(CaptureUnstableError, match="scratch.tex was planned"):
        capture(a_context(workspace), tmp_path / "staging")
    assert not list((tmp_path / "staging" / "objects").glob("*.tmp"))


def test_a_file_gone_for_one_copy_and_back_is_captured(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    project_file: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pass that finds the file gone counts as one that saw it move, so a later
    pass that finds it whole takes it."""
    plan = project_file("write-up/saved.tex", "saved\n")
    register_families(FakeFileFamily(file_plans=(plan,)))
    from openphysics.sharing import capture as capture_module

    real_signature = capture_module._file_signature
    reads = {"count": 0}

    def briefly_gone(target: Path) -> tuple[int, int]:
        reads["count"] += 1
        if reads["count"] == 1:
            raise FileNotFoundError(target)
        return real_signature(target)

    monkeypatch.setattr(capture_module, "_file_signature", briefly_gone)

    snapshot = capture(a_context(workspace), tmp_path / "staging")
    assert built(snapshot, FILE_ROWS)[0][3] == object_hash(b"saved\n")


def test_a_member_gone_after_the_listing_refuses_the_capture(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    record_directory: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = record_directory("dir", {"a.py": "pass\n", "b.py": "pass\n"})
    register_families(FakeDirectoryFamily(directory_plans=(plan,)))
    from openphysics.sharing import capture as capture_module

    real_walk = capture_module.walk_files

    def listing_then_removal(root: Path, **options: Any) -> list[str]:
        listed = real_walk(root, **options)
        (root / "b.py").unlink()
        return listed

    monkeypatch.setattr(capture_module, "walk_files", listing_then_removal)

    with pytest.raises(CaptureUnstableError, match="b.py was planned"):
        capture(a_context(workspace), tmp_path / "staging")


def test_a_planned_file_whose_name_is_not_utf8_refuses_the_capture_naming_it(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    project_file: Any,
) -> None:
    """A checkpoint stores a path as UTF-8 text: a planned file whose name is
    not refuses the capture, named as the file system holds it, before a byte
    is copied or a row written (library-021)."""
    try:
        plan = project_file("write-up/bad\udcff.tex", "bad\n")
    except OSError:
        pytest.skip("this file system refuses a name that is not UTF-8")
    register_families(FakeFileFamily(file_plans=(plan,)))

    with pytest.raises(ValidationError) as refused:
        capture(a_context(workspace), tmp_path / "staging")

    assert str(refused.value) == (
        "A Push cannot carry write-up/bad\\xff.tex: a checkpoint stores a path as "
        "UTF-8 text, and this name is not UTF-8 (each byte that is not is shown as "
        "\\xNN). Rename it and preview the Push again."
    )
    assert not list((tmp_path / "staging").rglob("*"))


def test_a_diff_reads_a_file_under_the_capture_stability_rule(
    workspace: OpenPhysicsStore,
    register_families: Any,
    project_file: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Diff hashes a side's files through capture's `file_object_hash`, so a
    hash is never taken across a writer's change (`sharing.md` §"`diff.py`")."""
    from openphysics.sharing import capture as capture_module
    from openphysics.sharing.diff import comparable_workspace, state_payloads

    plan = project_file("write-up/live.tex", "one\n")
    register_families(FakeFileFamily(file_plans=(plan,)))
    path = workspace.paths.root / "write-up/live.tex"
    real_signature = capture_module._file_signature
    reads = {"count": 0}

    def moving_signature(target: Path) -> tuple[int, int]:
        reads["count"] += 1
        if reads["count"] % 2 == 0:
            path.write_text("x" * reads["count"], encoding="utf-8")
        return real_signature(target)

    monkeypatch.setattr(capture_module, "_file_signature", moving_signature)

    with pytest.raises(CaptureUnstableError, match="live.tex"):
        state_payloads(comparable_workspace(workspace, workspace.paths, ()))


def test_a_push_preview_whose_planned_file_is_gone_answers_a_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal is a domain error, so the route answers `{ok: false}` rather
    than a server error."""
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app
    from openphysics.service import BackendService
    from openphysics.sharing import capture as capture_module
    from openphysics.store import ensure_project

    root = tmp_path / "workspace"
    root.mkdir()
    (root / ".git").mkdir()
    ensure_project(root)
    backend = BackendService(root, process="daemon")
    client = TestClient(create_app(service=backend), raise_server_exceptions=False)
    created = client.post(
        "/sharing/origins/create",
        json={"folder": str(tmp_path / "origin"), "label": "G", "audience": "collaborators"},
    )
    origin_id = created.json()["origin"]["origin_id"]
    victim = root / "write-up" / "scratch.tex"
    victim.parent.mkdir(exist_ok=True)
    victim.write_text("scratch\n", encoding="utf-8")
    copy_planned = capture_module._copy_planned

    def removed_before_the_copy(*args: Any) -> Any:
        victim.unlink(missing_ok=True)
        return copy_planned(*args)

    monkeypatch.setattr(capture_module, "_copy_planned", removed_before_the_copy)

    answer = client.post(
        f"/sharing/origins/{origin_id}/push/preview", json={"collaborator_name": "Ada"}
    )

    assert answer.status_code == 200
    body = answer.json()
    assert body["ok"] is False
    assert "scratch.tex was planned" in body["errors"][0]["message"]


def test_build_manifest_names_the_database_and_returns_the_published_shape(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    project_file: Any,
    record_directory: Any,
) -> None:
    register_families(
        FakeUnitFamily(units={"node-b": {"uid": "node-b"}, "node-a": {"uid": "node-a"}}),
        FakeFileFamily(file_plans=(project_file("write-up/intro.tex", "one\n"),)),
        FakeDirectoryFamily(
            directory_plans=(record_directory("dir", {"a.py": "pass\n"}),)
        ),
    )
    snapshot = capture(a_context(workspace, "user_notes"), tmp_path / "staging")
    compressed = Path(snapshot.database_path).read_bytes()

    manifest = build_manifest(
        snapshot,
        origin_id="origin-3f9c1a7b04e2d856",
        collaborator_name="Ada",
        created_at="2026-09-27T10:11:12Z",
        scope=("user_notes", "user_notes"),
        provenance=(),
    )

    assert manifest.format_version == SHARING_FORMAT_VERSION
    assert manifest.scope == ("user_notes",)
    assert manifest.database == snapshot.database
    assert manifest.database.hash == object_hash(compressed)
    assert manifest.database.size == len(compressed)
    assert manifest.created_with.backend == backend_version()
    assert manifest.settings == {
        "research_context": {"research_question": "", "conventions": []}
    }


def test_build_manifest_refuses_an_unknown_scope_key(
    workspace: OpenPhysicsStore, tmp_path: Path, register_families: Any
) -> None:
    register_families(FakeUnitFamily())
    snapshot = capture(a_context(workspace), tmp_path / "staging")
    with pytest.raises(ValidationError):
        build_manifest(
            snapshot,
            origin_id="origin-3f9c1a7b04e2d856",
            collaborator_name="Ada",
            created_at="2026-09-27T10:11:12Z",
            scope=("telemetry",),  # type: ignore[arg-type]
            provenance=(),
        )


def test_a_plans_source_resolves_against_the_project_root(
    workspace: OpenPhysicsStore, tmp_path: Path, register_families: Any
) -> None:
    absolute = tmp_path / "elsewhere.txt"
    absolute.write_text("outside\n", encoding="utf-8")
    register_families(
        FakeFileFamily(
            file_plans=(
                FilePlan(
                    family="research_file",
                    anchor=FileAnchor(kind="project"),
                    path="write-up/imported.txt",
                    source=str(absolute),
                ),
            )
        )
    )
    snapshot = capture(a_context(workspace), tmp_path / "staging")
    assert built(snapshot, FILE_ROWS)[0][3] == object_hash(b"outside\n")


def test_the_database_is_read_before_any_file(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    project_file: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    unit_family = FakeUnitFamily(units={"node-a": {"uid": "node-a"}})
    original_serialize = unit_family.serialize

    def serialize(context: CaptureContext, unit_id: str) -> dict[str, Any]:
        order.append("unit")
        return original_serialize(context, unit_id)

    monkeypatch.setattr(unit_family, "serialize", serialize)
    register_families(
        FakeFileFamily(file_plans=(project_file("write-up/intro.tex", "one\n"),)),
        unit_family,
    )
    from openphysics.sharing import capture as capture_module

    real_absorb = capture_module._absorb_file

    def absorb(objects_root: Any, source: Path, objects: Any) -> str:
        order.append("file")
        return real_absorb(objects_root, source, objects)

    monkeypatch.setattr(capture_module, "_absorb_file", absorb)

    capture(a_context(workspace), tmp_path / "staging")
    assert order == ["unit", "file"]


def test_a_serializer_is_handed_the_operations_own_read_connection(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Push opens the read transaction itself, and capture reads through it."""
    family = FakeUnitFamily(units={"node-a": {"uid": "node-a"}})
    register_families(family)
    opened: list[str] = []
    monkeypatch.setattr(
        OpenPhysicsStore,
        "read_transaction",
        lambda self: opened.append("opened"),  # type: ignore[misc]
    )
    sentinel = object()
    context = CaptureContext(
        store=workspace,
        paths=workspace.paths,
        scope=(),
        connection=sentinel,  # type: ignore[arg-type]
    )

    capture(context, tmp_path / "staging")

    assert [seen.connection for seen in family.contexts] == [sentinel]
    assert opened == []


def test_capture_opens_one_read_transaction_when_the_caller_did_not(
    workspace: OpenPhysicsStore, tmp_path: Path, register_families: Any
) -> None:
    family = FakeUnitFamily(units={"node-a": {"uid": "node-a"}, "node-b": {"uid": "b"}})
    register_families(family)

    capture(a_context(workspace), tmp_path / "staging")

    connections = {id(seen.connection) for seen in family.contexts}
    assert len(family.contexts) == 2
    assert len(connections) == 1
    assert all(seen.connection is not None for seen in family.contexts)


def test_a_planned_directory_that_is_gone_refuses_the_capture(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    record_directory: Any,
) -> None:
    plan = record_directory("dir", {"a.py": "pass\n"})
    register_families(FakeDirectoryFamily(directory_plans=(plan,)))
    shutil.rmtree(workspace.paths.root / "dir")

    with pytest.raises(CaptureUnstableError, match="was gone when it was read"):
        capture(a_context(workspace), tmp_path / "staging")


def test_one_path_under_two_anchors_is_two_file_rows(
    workspace: OpenPhysicsStore, tmp_path: Path, register_families: Any
) -> None:
    """A file row is keyed by its family, its anchor and its path."""
    source = workspace.paths.root / "notes.md"
    source.write_text("one\n", encoding="utf-8")
    register_families(
        FakeFileFamily(
            file_plans=(
                FilePlan(
                    family="research_file",
                    anchor=FileAnchor(kind="project"),
                    path="notes.md",
                    source="notes.md",
                ),
                FilePlan(
                    family="research_file",
                    anchor=FileAnchor(
                        kind="working_dir",
                        target="target-77ab",
                        revision=2,
                        dir="code",
                    ),
                    path="notes.md",
                    source="notes.md",
                ),
            ),
            anchors=("project", "working_dir"),
        )
    )
    snapshot = capture(a_context(workspace), tmp_path / "staging")

    rows = built(snapshot, FILE_ROWS)
    assert [json.loads(row[1])["kind"] for row in rows] == ["working_dir", "project"]
    assert {row[2] for row in rows} == {"notes.md"}
    assert len({row[3] for row in rows}) == 1


def test_the_read_transaction_capture_opened_is_closed_before_the_first_file(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    project_file: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The copy phase is the longer half, and it does not hold a read snapshot."""
    family = FakeUnitFamily(units={"node-a": {"uid": "node-a"}})
    register_families(
        family, FakeFileFamily(file_plans=(project_file("write-up/intro.tex", "one\n"),))
    )
    from openphysics.sharing import capture as capture_module

    real_absorb = capture_module._absorb_file
    usable: list[bool] = []

    def absorb(objects_root: Any, source: Path, objects: Any) -> str:
        connection = family.contexts[-1].connection
        try:
            connection.execute("SELECT 1")
        except sqlite3.ProgrammingError:
            usable.append(False)
        else:
            usable.append(True)
        return real_absorb(objects_root, source, objects)

    monkeypatch.setattr(capture_module, "_absorb_file", absorb)

    capture(a_context(workspace), tmp_path / "staging")
    assert usable == [False]


def test_the_input_signature_is_the_revisions_and_one_triple_per_file(
    workspace: OpenPhysicsStore,
) -> None:
    """sharing.md §"Preview validity": the revisions `SIGNATURE_REVISION_KEYS`
    names, and one `[file unit id, size, mtime_ns]` per file entry, sorted by
    unit id; a file no longer where its family plans it reads with nulls."""
    root = workspace.paths.root
    (root / "write-up").mkdir(parents=True, exist_ok=True)
    (root / "write-up" / "intro.tex").write_text("I", encoding="utf-8")
    (root / "write-up" / "appendix.tex").write_text("A", encoding="utf-8")
    anchor = FileAnchor(kind="project")
    files = [
        FileEntry("research_file", anchor, "write-up/intro.tex", "0" * 64),
        FileEntry("research_file", anchor, "write-up/appendix.tex", "0" * 64),
        FileEntry("research_file", anchor, "write-up/gone.tex", "0" * 64),
    ]

    signature = input_signature(workspace, workspace.paths, files)

    parsed = json.loads(signature)
    assert set(parsed) == {"revisions", "files", "directories"}
    assert parsed["directories"] == []
    assert parsed["revisions"] == {
        key: value
        for key, value in workspace.get_project_state_revision_snapshot().items()
        if key in SIGNATURE_REVISION_KEYS
    }

    def _triple(path: str) -> list:
        stat = (root / path).stat()
        return [file_unit_id(anchor, path), stat.st_size, stat.st_mtime_ns]

    assert parsed["files"] == sorted(
        [
            _triple("write-up/intro.tex"),
            _triple("write-up/appendix.tex"),
            [file_unit_id(anchor, "write-up/gone.tex"), None, None],
        ],
        key=lambda triple: triple[0],
    )
    assert signature.encode("utf-8") == canonical_json(parsed)


def test_the_signature_reads_only_the_revisions_a_captured_family_observes(
    workspace: OpenPhysicsStore,
) -> None:
    """Ruling R15: an activity key moves nothing a family is read through, so it
    leaves the signature as it was; a family's own revision moves it."""
    from openphysics.sharing import capture as capture_module
    from openphysics.sharing.families import FAMILY_NAMES

    observed = capture_module.OBSERVED_REVISIONS
    assert {name for names in observed.values() for name in names} <= set(FAMILY_NAMES)
    assert not {"liveness", "changes", "attention_ack", "adapter_bundle",
                "sharing_origins", "sharing_checkpoints"} & set(SIGNATURE_REVISION_KEYS)

    before = input_signature(workspace, workspace.paths, ())
    workspace.bump_revisions(["liveness", "changes", "attention_ack", "adapter_bundle"])
    assert input_signature(workspace, workspace.paths, ()) == before
    workspace.bump_revisions(["graph"])
    assert input_signature(workspace, workspace.paths, ()) != before


def test_the_observed_revisions_registry_is_read_only() -> None:
    from openphysics.sharing.capture import OBSERVED_REVISIONS

    with pytest.raises(TypeError):
        OBSERVED_REVISIONS["graph"] = OBSERVED_REVISIONS["graph"]


def test_capture_allows_unrelated_liveness_and_attention_writes(
    workspace: OpenPhysicsStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    register_families: Any, project_file: Any,
) -> None:
    from openphysics.sharing import capture as capture_module

    plan = project_file("write-up/intro.tex", "stable file")
    register_families(FakeFileFamily(file_plans=(plan,)))
    real_copy = capture_module._copy_planned

    def copy(context, *args):
        workspace.bump_revisions(["liveness", "attention_ack"])
        return real_copy(context, *args)

    monkeypatch.setattr(capture_module, "_copy_planned", copy)
    snapshot = capture(a_context(workspace), tmp_path / "staging")
    assert built(snapshot, FILE_ROWS) == [
        ("research_file", '{"kind":"project"}', "write-up/intro.tex", object_hash(b"stable file")),
    ]


def test_a_capture_begun_while_an_install_commits_waits_for_it(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    register_families: Any,
    project_file: Any,
) -> None:
    """A capture that begins while another store holds the install marker in
    `committing` waits as a Diff's read does: it returns once the install
    clears inside the wait, and refuses as an install in progress where it
    does not (sharing.md § Capture)."""
    import threading
    import time

    from openphysics.errors import InstallInProgressError
    from openphysics.store import _internal

    register_families(FakeFileFamily(file_plans=(project_file("write-up/intro.tex", "stable"),)))
    monkeypatch.setattr(_internal, "_INSTALL_POLL_SECONDS", 0.05)
    installer = OpenPhysicsStore(workspace.paths.root)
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

    monkeypatch.setattr(_internal, "_INSTALL_WAIT_SECONDS", 0.5)
    started = time.monotonic()
    with pytest.raises(InstallInProgressError):
        capture(a_context(workspace), tmp_path / "refused")
    assert time.monotonic() - started >= 0.5

    monkeypatch.setattr(_internal, "_INSTALL_WAIT_SECONDS", 20.0)
    clearing = threading.Timer(
        0.3, lambda: installer.clear_sharing_install(holder_token="tok-installer")
    )
    clearing.start()
    started = time.monotonic()
    try:
        snapshot = capture(a_context(workspace), tmp_path / "staging")
    finally:
        clearing.join(timeout=20)
    assert time.monotonic() - started >= 0.25
    assert built(snapshot, FILE_ROWS) == [
        ("research_file", '{"kind":"project"}', "write-up/intro.tex", object_hash(b"stable")),
    ]


def test_planned_files_are_the_files_the_scope_admits_with_no_byte_read(
    workspace: OpenPhysicsStore,
) -> None:
    from openphysics.sharing.capture import planned_files

    root = workspace.paths.root
    (root / "write-up").mkdir(parents=True, exist_ok=True)
    (root / "write-up" / "intro.tex").write_text("I", encoding="utf-8")
    (root / "user-notes").mkdir(parents=True, exist_ok=True)
    (root / "user-notes" / "idea.md").write_text("an idea", encoding="utf-8")

    research_only = {(plan.family, plan.path) for plan in planned_files(a_context(workspace))}
    with_notes = {(plan.family, plan.path) for plan in planned_files(a_context(workspace, "user_notes"))}

    assert ("research_file", "write-up/intro.tex") in research_only
    assert not any(family == "user_note_file" for family, _ in research_only)
    assert ("user_note_file", "user-notes/idea.md") in with_notes


def test_a_preview_signs_only_the_keys_its_comparison_covers() -> None:
    """`staffing` only with `preferences`; `sharing_draft` never, since no
    comparison covers `bookkeeping`."""
    from openphysics.sharing.capture import _signed_keys

    research = _signed_keys(())
    assert "graph" in research and "settings" in research
    assert "staffing" not in research and "sharing_draft" not in research
    assert "staffing" in _signed_keys(("preferences",))
    assert "sharing_draft" in _signed_keys(("bookkeeping",))


def test_planned_files_sign_each_member_of_a_planned_directory(
    workspace: OpenPhysicsStore,
) -> None:
    from openphysics.sharing.capture import planned_files

    root = workspace.paths.root / "openphysics-imports" / "notes"
    (root / "deep").mkdir(parents=True)
    (root / "a.md").write_text("a", encoding="utf-8")
    (root / "deep" / "b.md").write_text("b", encoding="utf-8")
    workspace.set_onboarded_files([
        {"import_id": "imp-1111111111111111", "path": "openphysics-imports/notes",
         "build_policy": "buildable"}
    ])

    members = {
        (plan.family, plan.anchor.kind, plan.path)
        for plan in planned_files(a_context(workspace))
        if plan.family == "imported_material"
    }

    assert members == {
        ("imported_material", "project", "openphysics-imports/notes/a.md"),
        ("imported_material", "project", "openphysics-imports/notes/deep/b.md"),
    }


# --- a Push never publishes an object its family refuses --------------------


def _share_import(store: OpenPhysicsStore, turn_count: Any) -> None:
    """A share import whose `import.json` holds ``turn_count`` as written."""
    directory = store.paths.root / "openphysics-imports" / "transcripts" / "chat"
    directory.mkdir(parents=True)
    (directory / "transcript.md").write_text("# chat\n", encoding="utf-8")
    (directory / "import.json").write_text(
        json.dumps(
            {
                "share_url": "https://example.org/share/1",
                "source": "claude",
                "title": "Chat",
                "fetched_at": "2026-01-01T00:00:00Z",
                "raw_sha256": "0" * 64,
                "turn_count": turn_count,
                "omitted_count": 0,
            }
        ),
        encoding="utf-8",
    )
    store.set_onboarded_transcripts(
        [
            {
                "import_id": "imp-2222222222222222",
                "share_url": "https://example.org/share/1",
                "source": "claude",
                "status": "imported",
                "build_policy": "do_not_build",
                "dir": "openphysics-imports/transcripts/chat",
            }
        ]
    )


def _hand_edited(store: OpenPhysicsStore, key: str, value: Any) -> None:
    """A settings leaf written into the project's settings file by hand."""
    path = store.paths.config_path
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data[key] = value
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize(
    "turn_count,published",
    [(12, 12), ("12", None), (12.0, None)],
    ids=["an-integer", "a-string", "a-float"],
)
def test_share_metadata_is_published_in_its_type_or_not_at_all(
    tmp_path: Path, turn_count: Any, published: Any
) -> None:
    """`import.json` is a file no write path checks; its keys are published where
    they hold their field's type, and the checkpoint is its publisher's to read."""
    from install_lab import Share
    from openphysics.sharing.diff import comparable_checkpoint, state_payloads
    from openphysics.sharing.materialize import materialize

    share = Share(tmp_path, audience="personal")
    store = share.workspace("a")
    _share_import(store, turn_count)

    checkpoint_id = share.push(store, ())

    materialization = materialize(share.origin, checkpoint_id, store.paths)
    [unit] = state_payloads(comparable_checkpoint(materialization, ()))[
        "imported_material"
    ].values()
    assert unit.get("turn_count") == published
    assert ("turn_count" in unit) is (published is not None)


@pytest.mark.parametrize(
    "family,key,value,scope",
    [
        ("research_context", "research_question", None, ()),
        ("research_context", "conventions", "c = 1", ()),
        ("operational_preferences", "summaries", None, ("preferences",)),
    ],
)
def test_a_setting_its_family_refuses_refuses_the_push_naming_it(
    tmp_path: Path, family: str, key: str, value: Any, scope: tuple[str, ...]
) -> None:
    """A hand-edited settings leaf of another type than its default's would make
    the checkpoint invalid for every reader, its publisher included, so the
    capture refuses it, naming the setting and the file that holds it."""
    from install_lab import Share

    share = Share(tmp_path, audience="personal")
    store = share.workspace("a")
    _hand_edited(store, key, value)

    with pytest.raises(ValidationError) as refused:
        share.push(store, scope)

    message = str(refused.value)
    assert f"The {family} unit 'project' cannot be pushed as it stands" in message
    assert f"'{key}'" in message
    assert str(store.paths.config_path) in message
    assert share.origin.list_checkpoint_ids() == ()


def test_an_object_its_family_refuses_refuses_the_capture(
    workspace: OpenPhysicsStore, tmp_path: Path, register_families: Any
) -> None:
    """Whatever the object's source, the reading side's check runs before it is
    staged."""

    class Refusing(FakeUnitFamily):
        def deserialize(self, payload: dict[str, Any]) -> dict[str, Any]:
            raise ValidationError("node: 'label' is absent.")

    register_families(Refusing(units={"node-a": {"uid": "node-a"}}))

    with pytest.raises(
        ValidationError, match="The node unit 'node-a' cannot be pushed as it stands"
    ):
        capture(a_context(workspace), tmp_path / "staging")
    assert not list((tmp_path / "staging").rglob("*"))


# --- a file or directory the capture cannot read ----------------------------


def test_a_directory_a_family_plan_cannot_list_refuses_the_capture(
    workspace: OpenPhysicsStore, tmp_path: Path, unreadable: Any
) -> None:
    """A permission error in a family's walk is a named refusal, not a raw
    `PermissionError` and not an empty directory (`sharing.md` §"Capture")."""
    locked = workspace.paths.root / "write-up" / "private"
    locked.mkdir(parents=True)
    (locked / "draft.tex").write_text("draft\n", encoding="utf-8")
    unreadable(locked)

    with pytest.raises(CaptureUnstableError, match="private could not be listed"):
        capture(a_context(workspace), tmp_path / "staging")


def test_a_directory_inside_a_root_the_copy_cannot_list_refuses_the_capture(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    record_directory: Any,
    unreadable: Any,
) -> None:
    plan = record_directory("dir", {"a.py": "pass\n", "inner/b.py": "pass\n"})
    register_families(FakeDirectoryFamily(directory_plans=(plan,)))
    unreadable(workspace.paths.root / "dir" / "inner")

    with pytest.raises(CaptureUnstableError, match="inner could not be listed"):
        capture(a_context(workspace), tmp_path / "staging")


def test_a_file_the_copy_cannot_open_refuses_the_capture(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    project_file: Any,
    unreadable: Any,
) -> None:
    plan = project_file("write-up/sealed.tex", "sealed\n")
    register_families(FakeFileFamily(file_plans=(plan,)))
    unreadable(workspace.paths.root / "write-up" / "sealed.tex")

    with pytest.raises(CaptureUnstableError, match="sealed.tex could not be read"):
        capture(a_context(workspace), tmp_path / "staging")
    assert not list((tmp_path / "staging" / "objects").glob("*.tmp"))


def test_a_read_that_fails_after_the_open_refuses_the_capture(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    project_file: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An I/O error while the copy reads an opened file — a synced placeholder
    that fails to hydrate — is named, as one at the open is."""
    import errno
    import io

    from openphysics.sharing import capture as capture_module

    plan = project_file("write-up/placeholder.tex", "remote\n")
    register_families(FakeFileFamily(file_plans=(plan,)))
    source = workspace.paths.root / "write-up" / "placeholder.tex"

    class FailingReader(io.BytesIO):
        def read(self, *args: Any) -> bytes:
            raise OSError(errno.EIO, "Input/output error")

    real_open = open

    def opening(path: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if Path(path) == source and "r" in mode:
            return FailingReader()
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(capture_module, "open", opening, raising=False)

    with pytest.raises(CaptureUnstableError, match="placeholder.tex could not be read: Input/output error"):
        capture(a_context(workspace), tmp_path / "staging")
    assert not list((tmp_path / "staging" / "objects").glob("*.tmp"))


# --- the three answers --------------------------------------------------------


def _stamped(directory: Path) -> Path:
    directory.mkdir(parents=True)
    (directory / ".openphysics-target").write_text(
        json.dumps({"target_id": "target-abc", "revision": 2}), encoding="utf-8"
    )
    return directory


def _file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("body\n", encoding="utf-8")
    return path


def _directory(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "member.txt").write_text("m\n", encoding="utf-8")
    return path


#: Each helper, what it is asked of, and what it answers where that is there.
_HELPERS = {
    "path_kind": ("path_kind", _file, lambda answer, path: answer == "file"),
    "file_signature": (
        "file_signature",
        _file,
        lambda answer, path: answer == (path.stat().st_size, path.stat().st_mtime_ns),
    ),
    "listed": ("listed", _directory, lambda answer, path: answer == [path / "member.txt"]),
    "read_file": ("read_file", _file, lambda answer, path: answer == b"body\n"),
    "captured_stamp": (
        "captured_stamp",
        _stamped,
        lambda answer, path: answer == ("target-abc", 2),
    ),
    "followed_kind": ("followed_kind", _directory, lambda answer, path: answer == "directory"),
}


@pytest.mark.parametrize("answer", ["there", "not there", "cannot tell"])
@pytest.mark.parametrize("helper", sorted(_HELPERS))
def test_each_disk_helper_answers_three_ways(
    tmp_path: Path, request: pytest.FixtureRequest, helper: str, answer: str
) -> None:
    """There, not there, or a refusal naming the path where a permission error
    leaves it unknown (`sharing.md` §"Capture")."""
    from openphysics.sharing.families import research_file

    name, make, holds = _HELPERS[helper]
    ask = getattr(research_file, name)
    if answer == "there":
        path = make(tmp_path / "here" / "subject")
        assert holds(ask(path), path)
    elif answer == "not there":
        assert ask(tmp_path / "nowhere" / "subject") is None
    else:
        unreadable = request.getfixturevalue("unreadable")
        parent = tmp_path / "locked"
        path = make(parent / "subject")
        unreadable(parent)
        with pytest.raises(CaptureUnstableError, match=f"{parent}/subject"):
            ask(path)


def test_a_base_helper_follows_a_link_and_refuses_a_broken_one(tmp_path: Path) -> None:
    """A base reached through a link is what the link names; a link that is
    broken or loops cannot be told (`sharing.md` §"Capture")."""
    from openphysics.sharing.families.research_file import base_kind, followed_kind

    real = _directory(tmp_path / "real")
    (tmp_path / "linked").symlink_to(real, target_is_directory=True)
    (tmp_path / "broken").symlink_to(tmp_path / "missing", target_is_directory=True)
    (tmp_path / "loop").symlink_to(tmp_path / "loop")

    assert followed_kind(tmp_path / "linked") == "directory"
    assert base_kind(tmp_path, "linked") == "directory"
    assert base_kind(tmp_path, "linked/member.txt") == "file"
    assert base_kind(tmp_path, "absent/below") is None
    assert base_kind(tmp_path, "real/member.txt/below") is None
    for name in ("broken", "loop"):
        with pytest.raises(CaptureUnstableError, match=f"{name} is a symbolic link that could not be followed"):
            followed_kind(tmp_path / name)
        with pytest.raises(CaptureUnstableError, match=f"{name} is a symbolic link that could not be followed"):
            base_kind(tmp_path, f"{name}/below")


def test_a_planned_file_swapped_for_a_link_refuses_the_capture(
    workspace: OpenPhysicsStore,
    tmp_path: Path,
    register_families: Any,
    project_file: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The copy reads the file it planned, never through a link swapped in after
    the plan, so the bytes behind a link do not travel."""
    from openphysics.sharing import capture as capture_module

    plan = project_file("write-up/b.tex", "planned\n")
    register_families(FakeFileFamily(file_plans=(plan,)))
    outside = tmp_path / "outside.tex"
    outside.write_text("SECRET outside\n", encoding="utf-8")
    planned = workspace.paths.root / "write-up" / "b.tex"
    copy_planned = capture_module._copy_planned

    def swapped(*args: Any) -> Any:
        planned.unlink()
        planned.symlink_to(outside)
        return copy_planned(*args)

    monkeypatch.setattr(capture_module, "_copy_planned", swapped)

    with pytest.raises(CaptureUnstableError, match="b.tex was planned as a file and is a symbolic link"):
        capture(a_context(workspace), tmp_path / "staging")
    assert object_hash(b"SECRET outside\n") not in {
        path.name for path in (tmp_path / "staging").rglob("*")
    }


def test_a_preview_signature_refuses_a_path_it_cannot_read(
    workspace: OpenPhysicsStore, unreadable: Any
) -> None:
    """A Pull or Move Base preview signs the workspace through `planned_files`,
    which touches its paths as a capture does and refuses one it cannot tell."""
    from openphysics.sharing.capture import workspace_signature

    locked = workspace.paths.root / "write-up" / "private"
    locked.mkdir(parents=True)
    (locked / "draft.tex").write_text("draft\n", encoding="utf-8")
    unreadable(locked)

    with pytest.raises(CaptureUnstableError, match="private could not be listed"):
        workspace_signature(workspace, workspace.paths, ())
