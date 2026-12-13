"""The `imported_material` family: one import root, carried whole.

Per `data-model.md` §"Published Unit Families". The identity is the manifest
row's `import_id` (ruling R9) rather than anything about the copy on disk, so the
round trip runs the manifest side through the owner's bulk helper and re-reads the
family in a destination whose import roots the file phase would have staged.
"""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import (
    CaptureUnstableError,
    CheckpointInvalidError,
    ValidationError,
)
from openphysics.sharing.canonical import canonical_json
from openphysics.sharing.capture import capture
from openphysics.sharing.diff import comparable_workspace, state_payloads
from openphysics.sharing.discovery import classify_checkpoint
from openphysics.sharing.families import imported_material
from openphysics.sharing.materialize import materialize

import checkpoint_lab


def _plans_by_id(context) -> dict[str, object]:
    return {
        plan.unit_id: plan for plan in imported_material.FAMILY.plans(context)
    }


def _stage_roots(source_root: Path, destination_root: Path, plans) -> None:
    """Copy each plan's import root into the destination, as the install stages it."""
    for plan in plans:
        relative = Path(plan.path)
        target = destination_root / relative
        origin = source_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if origin.is_dir():
            shutil.copytree(origin, target, dirs_exist_ok=True)
        else:
            shutil.copy2(origin, target)


def test_both_manifests_supply_units(fixture_project) -> None:
    plans = _plans_by_id(fixture_project.context)
    assert set(plans) == {
        fixture_project.file_import_id,
        fixture_project.share_import_id,
    }


def test_a_copy_unit_carries_its_root_and_stance(fixture_project) -> None:
    plan = _plans_by_id(fixture_project.context)[fixture_project.file_import_id]
    assert plan.path == "openphysics-imports/handout.md"
    assert plan.fields == {
        "import_id": fixture_project.file_import_id,
        "source": "copy",
        "build_policy": "buildable",
        "root": "openphysics-imports/handout.md",
        "root_kind": "file",
    }
    # The host path the file was copied from is machine-local and does not travel.
    assert "origin" not in plan.fields
    assert Path(plan.source).is_file()


def test_a_share_unit_carries_the_conversation_metadata(fixture_project) -> None:
    plan = _plans_by_id(fixture_project.context)[fixture_project.share_import_id]
    assert plan.fields == {
        "import_id": fixture_project.share_import_id,
        "source": "share",
        "build_policy": "do_not_build",
        "root": "openphysics-imports/transcripts/a-conversation",
        "share_url": "https://example.test/share/a",
        "share_source": "claude",
        "title": "A conversation",
        "fetched_at": "2026-01-04T05:06:07Z",
        "raw_sha256": "0" * 64,
        "turn_count": 12,
        "omitted_count": 1,
    }
    # The as-typed URL, the status and the derived file paths are local or
    # projection rows of the coverage table.
    for absent in ("input_url", "status", "error", "transcript", "raw"):
        assert absent not in plan.fields


def test_a_failed_transcript_row_is_not_a_unit(fixture_project) -> None:
    """It has no directory on disk, so there is nothing to carry."""
    assert "imp-3333333333333333" not in _plans_by_id(fixture_project.context)


#: A `copy` unit's published object, complete.
_COPY_UNIT: dict[str, Any] = {
    "import_id": "imp-1",
    "source": "copy",
    "build_policy": "buildable",
    "root": "openphysics-imports/handout",
    "entries": [],
}


def _published(plan) -> dict[str, Any]:
    """A plan's fields as the directory object carries them, its listing aside."""
    return {**plan.fields, "entries": []}


@pytest.mark.parametrize(
    "overrides,absent,message",
    [
        ({}, "import_id", "'import_id' is absent"),
        ({}, "source", "'source' is absent"),
        ({}, "root", "'root' is absent"),
        ({}, "entries", "'entries' is absent"),
        ({"import_id": " "}, None, "'import_id' is empty"),
        ({"source": "sideways"}, None, "'source' is not one of"),
        ({"entries": "readme.md"}, None, "'entries' is not a member listing"),
        ({"entries": [["readme.md"]]}, None, r"'entries\[0\]' is not a \[path, object\]"),
        ({"share_url": "https://example.org/share/1"}, None, "'share_url' is a field of a 'share' unit"),
        ({"origin": "/home/researcher/handout"}, None, "'origin' is not a field"),
    ],
)
def test_a_unit_that_is_not_its_field_list_is_refused(overrides, absent, message) -> None:
    """The object is checked against the family's field list before the manifest
    projection indexes it (`sharing.md` §"`families/`")."""
    payload = {**_COPY_UNIT, **overrides}
    if absent is not None:
        del payload[absent]
    with pytest.raises(ValidationError, match=message):
        imported_material.FAMILY.deserialize(payload)


@pytest.mark.parametrize(
    "source,root",
    [
        ("copy", "write-up"),
        ("copy", "user-notes"),
        ("copy", ".openphysics/main_agent"),
        ("copy", "openphysics-imports"),
        ("copy", "openphysics-imports/transcripts"),
        ("copy", "openphysics-imports/handout/inner"),
        ("copy", "openphysics-imports/../write-up"),
        ("share", "openphysics-imports/handout"),
        ("share", "openphysics-imports/transcripts"),
        ("share", "openphysics-imports/transcripts/chat/inner"),
    ],
)
def test_a_root_outside_its_import_class_is_refused(source, root) -> None:
    """A `copy` root is one component under `openphysics-imports/` other than the
    share directory; a `share` root one component under
    `openphysics-imports/transcripts/` (`data-model.md`, `imported_material`)."""
    with pytest.raises(ValidationError, match="not an import root"):
        imported_material.FAMILY.deserialize(
            {**_COPY_UNIT, "source": source, "root": root}
        )


@pytest.mark.parametrize(
    "source,root",
    [
        ("copy", "openphysics-imports/handout"),
        ("copy", "openphysics-imports/handout_1a2b3c4d_2.md"),
        ("share", "openphysics-imports/transcripts/chat-1"),
    ],
)
def test_a_root_inside_its_import_class_deserializes(source, root) -> None:
    """A keep-both rename keeps the root in its class."""
    row = imported_material.FAMILY.deserialize({**_COPY_UNIT, "source": source, "root": root})
    assert row["root"] == root


def test_round_trips_to_identical_canonical_bytes(
    fixture_project, empty_project, canonical_bytes
) -> None:
    plans = imported_material.FAMILY.plans(fixture_project.context)
    published = [dict(plan.fields) for plan in plans]

    rows = [imported_material.FAMILY.deserialize(_published(plan)) for plan in plans]
    getattr(empty_project.store, imported_material.APPLY)(rows)
    _stage_roots(fixture_project.root, empty_project.paths.root, plans)

    installed = [
        dict(plan.fields) for plan in imported_material.FAMILY.plans(empty_project)
    ]
    assert canonical_bytes(installed) == canonical_bytes(published)


def test_the_install_rebuilds_what_does_not_travel(
    fixture_project, empty_project
) -> None:
    """Status and the two paths inside a share root are reconstructed locally."""
    plans = imported_material.FAMILY.plans(fixture_project.context)
    rows = [imported_material.FAMILY.deserialize(_published(plan)) for plan in plans]
    getattr(empty_project.store, imported_material.APPLY)(rows)

    files = empty_project.store.get_onboarded_files()
    assert files == [
        {
            "import_id": fixture_project.file_import_id,
            "path": "openphysics-imports/handout.md",
            "build_policy": "buildable",
        }
    ]
    share_root = "openphysics-imports/transcripts/a-conversation"
    assert empty_project.store.get_onboarded_transcripts() == [
        {
            "import_id": fixture_project.share_import_id,
            "build_policy": "do_not_build",
            "status": "imported",
            "dir": share_root,
            "transcript": f"{share_root}/transcript.md",
            "raw": f"{share_root}/raw.json",
            "share_url": "https://example.test/share/a",
            "source": "claude",
            "title": "A conversation",
        }
    ]


def test_a_second_install_updates_the_row_it_wrote(
    fixture_project, empty_project
) -> None:
    """The `import_id` is the key, so a repeated Pull of one source adds no row."""
    plans = imported_material.FAMILY.plans(fixture_project.context)
    rows = [imported_material.FAMILY.deserialize(_published(plan)) for plan in plans]
    apply = getattr(empty_project.store, imported_material.APPLY)
    apply(rows)
    apply(rows)

    assert len(empty_project.store.get_onboarded_files()) == 1
    assert len(empty_project.store.get_onboarded_transcripts()) == 1


def test_the_merge_sees_rows_written_earlier_in_the_same_transaction(
    fixture_project, empty_project
) -> None:
    """The install is one write transaction, so the merge must read the manifest
    on that transaction's own connection: a read on a second connection would see
    the snapshot from before the install began and drop what it had written."""
    store = empty_project.store
    plans = imported_material.FAMILY.plans(fixture_project.context)
    rows = [imported_material.FAMILY.deserialize(_published(plan)) for plan in plans]

    with store.atomic_write_batch():
        store.set_onboarded_files(
            [
                {
                    "import_id": "imp-9999999999999999",
                    "path": "openphysics-imports/mine.md",
                    "build_policy": "buildable",
                }
            ]
        )
        getattr(store, imported_material.APPLY)(rows)

    assert [row["import_id"] for row in store.get_onboarded_files()] == [
        "imp-9999999999999999",
        fixture_project.file_import_id,
    ]


def test_a_local_import_keeps_its_place_in_the_manifest(
    fixture_project, empty_project
) -> None:
    """An install merges by id: the user's own imports keep their order."""
    empty_project.store.set_onboarded_files(
        [
            {
                "import_id": "imp-9999999999999999",
                "path": "openphysics-imports/mine.md",
                "build_policy": "buildable",
            }
        ]
    )
    plans = imported_material.FAMILY.plans(fixture_project.context)
    rows = [imported_material.FAMILY.deserialize(_published(plan)) for plan in plans]
    getattr(empty_project.store, imported_material.APPLY)(rows)

    assert [row["import_id"] for row in empty_project.store.get_onboarded_files()] == [
        "imp-9999999999999999",
        fixture_project.file_import_id,
    ]


# --- a single-file import root ---------------------------------------------


def _import_directory_object(snapshot, import_id: str) -> dict:
    """The published object of one import root, read back from the database the
    capture built."""
    return checkpoint_lab.snapshot_payloads(snapshot)["imported_material"][import_id]


def test_a_single_file_root_is_captured_as_one_entry_under_its_own_name(
    fixture_project, register_families, tmp_path
) -> None:
    """The onboarding writer copies a single file as its own import root, so a
    capture lists it as one entry under that file's name rather than refusing
    it as a directory that is not there."""
    register_families(imported_material.FAMILY)
    body = (fixture_project.root / "openphysics-imports" / "handout.md").read_bytes()

    snapshot = capture(fixture_project.context, tmp_path / "staging")

    assert checkpoint_lab.snapshot_rows(
        snapshot,
        "SELECT path, object_hash FROM checkpoint_directory_members "
        f"WHERE unit_id = '{fixture_project.file_import_id}'",
    ) == [("", hashlib.sha256(body).hexdigest())]
    published = _import_directory_object(snapshot, fixture_project.file_import_id)
    assert published["entries"] == [["handout.md", hashlib.sha256(body).hexdigest()]]
    assert published["root_kind"] == "file"


def test_a_file_root_and_a_directory_holding_one_file_of_its_name_list_apart(
    fixture_project, empty_project, register_families, tmp_path
) -> None:
    """`X` as a file and `X/` holding one file `X` carry the same one entry, so
    the listing says which of the two the root is."""
    register_families(imported_material.FAMILY)
    body = (fixture_project.root / "openphysics-imports" / "handout.md").read_bytes()
    folder = empty_project.paths.root / "openphysics-imports" / "handout.md"
    folder.mkdir(parents=True)
    (folder / "handout.md").write_bytes(body)
    empty_project.store.set_onboarded_files(
        [
            {
                "import_id": fixture_project.file_import_id,
                "path": "openphysics-imports/handout.md",
                "build_policy": "buildable",
            }
        ]
    )

    as_file = _import_directory_object(
        capture(fixture_project.context, tmp_path / "staging-file"),
        fixture_project.file_import_id,
    )
    as_directory = _import_directory_object(
        capture(empty_project, tmp_path / "staging-directory"),
        fixture_project.file_import_id,
    )

    assert as_file["entries"] == as_directory["entries"]
    assert "root_kind" not in as_directory
    assert canonical_json(as_file) != canonical_json(as_directory)


def test_a_single_file_root_is_published_as_the_workspace_reads_it(
    fixture_project, register_families, publish, origin_store
) -> None:
    """A checkpoint side reads each import as the workspace side does, a file
    root as the one file its root row names."""
    register_families(imported_material.FAMILY)
    checkpoint_id = publish(fixture_project.context)

    published = checkpoint_lab.published(origin_store, checkpoint_id, fixture_project.paths)
    workspace = state_payloads(
        comparable_workspace(fixture_project.store, fixture_project.paths, ())
    )

    assert published["imported_material"] == workspace["imported_material"]
    handout = published["imported_material"][fixture_project.file_import_id]
    assert handout["root_kind"] == "file"
    assert handout["entries"] == [
        [
            "handout.md",
            hashlib.sha256(
                (fixture_project.root / "openphysics-imports" / "handout.md").read_bytes()
            ).hexdigest(),
        ]
    ]


def _publish_import(
    origin_store, *, source: str = "copy", root_object: str | None = None, members=()
) -> str:
    """A checkpoint carrying one `imported_material` unit as its rows are written:
    its manifest row, its root row naming ``root_object``, and ``members``."""

    def write(store) -> None:
        if source == "copy":
            store.set_onboarded_files(
                [
                    {
                        "import_id": "imp-1111111111111111",
                        "path": "openphysics-imports/handout.md",
                        "build_policy": "buildable",
                    }
                ]
            )
        else:
            store.set_onboarded_transcripts(
                [
                    {
                        "import_id": "imp-1111111111111111",
                        "share_url": "https://example.org/share/1",
                        "source": "claude",
                        "status": "imported",
                        "build_policy": "do_not_build",
                        "dir": "openphysics-imports/transcripts/handout",
                    }
                ]
            )
        store.write_checkpoint_directory_members(
            [
                {
                    "family": "imported_material",
                    "unit_id": "imp-1111111111111111",
                    "path": path,
                    "object_hash": object_hash,
                }
                for path, object_hash in (("", root_object), *members)
            ]
        )

    return checkpoint_lab.put_written(
        origin_store, write, origin=origin_store.identity().origin_id
    )


def test_a_file_root_is_published_as_the_file_its_root_row_names(
    empty_project, register_families, origin_store
) -> None:
    """A root row naming an object is a root that is one file: its one entry is
    that file under the root's own name."""
    register_families(imported_material.FAMILY)
    handout = origin_store.write_object(b"# Handout\n")
    checkpoint_id = _publish_import(origin_store, root_object=handout)

    published = checkpoint_lab.published(origin_store, checkpoint_id, empty_project.paths)

    unit = published["imported_material"]["imp-1111111111111111"]
    assert unit["root_kind"] == "file"
    assert unit["entries"] == [["handout.md", handout]]


def test_a_file_root_with_members_is_invalid(
    empty_project, register_families, origin_store
) -> None:
    """A root that is one file holds no members."""
    register_families(imported_material.FAMILY)
    handout = origin_store.write_object(b"# Handout\n")
    other = origin_store.write_object(b"# Other\n")
    checkpoint_id = _publish_import(
        origin_store, root_object=handout, members=(("other.md", other),)
    )

    arrival = classify_checkpoint(origin_store, checkpoint_id)
    assert arrival.state == "invalid"
    assert "is one file and has members" in arrival.detail
    with pytest.raises(CheckpointInvalidError):
        materialize(origin_store, checkpoint_id, empty_project.paths)


def test_a_file_root_that_becomes_a_directory_before_its_copy_refuses_the_capture(
    fixture_project, register_families, monkeypatch, tmp_path
) -> None:
    """The copy follows the plan's shape, so a root changed between the plan and
    the copy stops the capture rather than publishing an object whose
    `root_kind` contradicts its entries."""
    register_families(imported_material.FAMILY)
    root = fixture_project.root / "openphysics-imports" / "handout.md"
    planned = imported_material.FAMILY.plans

    def plan_then_replace(context):
        plans = planned(context)
        root.unlink()
        root.mkdir()
        (root / "a.md").write_text("a\n", encoding="utf-8")
        (root / "b.md").write_text("b\n", encoding="utf-8")
        return plans

    monkeypatch.setattr(imported_material.FAMILY, "plans", plan_then_replace)

    with pytest.raises(CaptureUnstableError, match="planned as one file"):
        capture(fixture_project.context, tmp_path / "staging")


@pytest.mark.parametrize(
    "unit",
    [
        {"source": "copy", "root_kind": "dir"},
        {"source": "copy", "root_kind": None},
        {"source": "share", "root_kind": "file"},
    ],
)
def test_a_root_kind_the_family_does_not_admit_is_refused(unit) -> None:
    payload = {**_COPY_UNIT, "root": "openphysics-imports/x", **unit}
    with pytest.raises(ValidationError, match="root_kind"):
        imported_material.FAMILY.deserialize(payload)
    with pytest.raises(ValidationError, match="root_kind"):
        imported_material.FAMILY.root_is_file(payload)


def test_a_published_root_kind_the_family_does_not_admit_is_invalid(
    empty_project, register_families, origin_store
) -> None:
    """A share import's root is a directory: a root row naming an object for
    one is a root kind the family refuses."""
    register_families(imported_material.FAMILY)
    handout = origin_store.write_object(b"# Handout\n")
    checkpoint_id = _publish_import(origin_store, source="share", root_object=handout)

    with pytest.raises(CheckpointInvalidError, match="root_kind"):
        materialize(origin_store, checkpoint_id, empty_project.paths)


# --- the manifests read on the capture's snapshot ----------------------------


def test_the_manifests_are_read_on_the_captures_snapshot(fixture_project) -> None:
    store = fixture_project.store
    with store.read_transaction() as conn:
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        later = fixture_project.root / "openphysics-imports" / "later.md"
        later.write_text("# Later\n", encoding="utf-8")
        store.set_onboarded_files(
            store.get_onboarded_files()
            + [
                {
                    "import_id": "imp-4444444444444444",
                    "path": "openphysics-imports/later.md",
                    "build_policy": "buildable",
                }
            ]
        )
        pinned = replace(fixture_project.context, connection=conn)

        assert set(_plans_by_id(pinned)) == {
            fixture_project.file_import_id,
            fixture_project.share_import_id,
        }

    assert "imp-4444444444444444" in _plans_by_id(fixture_project.context)


def test_capture_mints_a_missing_import_id_before_its_snapshot(
    fixture_project, register_families, tmp_path
) -> None:
    """The manifest read on the capture's connection mints nothing, so the
    one-time backfill runs before the capture opens its read transaction, and
    the row it minted for is captured under that id."""
    register_families(imported_material.FAMILY)
    store = fixture_project.store
    store.set_onboarded_files(
        [{"path": "openphysics-imports/handout.md", "build_policy": "buildable"}]
    )
    with store.read_transaction() as conn:
        assert "import_id" not in store.onboarded_files_in_conn(conn)[0]

    snapshot = capture(fixture_project.context, tmp_path / "staging")

    with store.read_transaction() as conn:
        (row,) = store.onboarded_files_in_conn(conn)
    assert row["import_id"].startswith("imp-")
    assert row["import_id"] in checkpoint_lab.snapshot_payloads(snapshot)["imported_material"]


# --- an import root outside its class ---------------------------------------


@pytest.mark.parametrize("root", ["write-up", "user-notes", ".openphysics/main_agent"])
def test_an_import_rooted_outside_its_class_never_reaches_a_plan(
    tmp_path: Path, root: str
) -> None:
    """An import named at another family's path is refused when its checkpoint is
    materialized, so no preview offers it and the install that would write the
    root whole never clears the local tree there."""
    from install_lab import Share

    share = Share(tmp_path, audience="collaborators")
    reader = share.workspace("reader")
    for relative, body in (("intro.tex", "local\n"), ("sections/bound.tex", "local\n")):
        local = reader.paths.root / root / relative
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_text(body, encoding="utf-8")
    member = share.origin.write_object(b"replacement\n")

    def write(store) -> None:
        store.set_onboarded_files(
            [{"import_id": "imp-deadbeefdeadbeef", "path": root, "build_policy": "buildable"}]
        )
        store.write_checkpoint_directory_members(
            [
                {"family": "imported_material", "unit_id": "imp-deadbeefdeadbeef",
                 "path": path, "object_hash": object_hash}
                for path, object_hash in (("", None), ("readme.md", member))
            ]
        )

    checkpoint_id = checkpoint_lab.put_written(
        share.origin, write, origin=share.origin_id, collaborator_name="Mallory"
    )

    with pytest.raises(CheckpointInvalidError, match="not an import root"):
        share.preview_pull(reader, checkpoint_id)
    assert sorted(
        path.relative_to(reader.paths.root / root).as_posix()
        for path in (reader.paths.root / root).rglob("*")
    ) == ["intro.tex", "sections", "sections/bound.tex"]
    assert reader.get_onboarded_files() == []


# --- the published form of a stored root -------------------------------------


def test_a_root_stored_with_the_platforms_separator_publishes_in_posix_form(
    fixture_project, monkeypatch
) -> None:
    """A manifest row a Windows writer stored with backslashes publishes its root
    under `/`, the published form, so it reads in class everywhere."""
    from pathlib import PureWindowsPath

    store = fixture_project.store
    monkeypatch.setattr(imported_material, "PurePath", PureWindowsPath)
    files = [
        {**row, "path": row["path"].replace("/", "\\")}
        for row in store.get_onboarded_files()
    ]
    transcripts = [
        {**row, "dir": row["dir"].replace("/", "\\")} if row.get("dir") else row
        for row in store.get_onboarded_transcripts()
    ]
    store.set_onboarded_files(files)
    store.set_onboarded_transcripts(transcripts)
    assert any("\\" in row["path"] for row in store.get_onboarded_files())

    plans = _plans_by_id(fixture_project.context)

    for import_id in (fixture_project.file_import_id, fixture_project.share_import_id):
        plan = plans[import_id]
        assert "\\" not in plan.path and plan.path == plan.fields["root"]
        imported_material.FAMILY.deserialize(_published(plan))
