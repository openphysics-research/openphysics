"""Checkpoints no encoder of this build writes — another build's, or a hand's —
per sharing.md § The database, § File anchors, § Arrival states and § Reading a
checkpoint.

A checkpoint's data is a database of its own, and every hostile shape of one
classifies as the contract lists it: a file that is not SQLite, one failing its
integrity check, one stamped another version than its manifest names, one
defining a table, trigger or view this build does not, and one holding a row
its family cannot read are `invalid`; a compressed file cut short is `arriving`
by its size and `invalid` once settled; a well-formed database under another
hash is `complete` with `database_modified`; a newer schema or another
format version is `unsupported`; a directory without its manifest is not a
checkpoint at all. A stored path is writable text inside its tree, so a
checkpoint carrying anything else is `invalid`, and every operation reading it
refuses with the contract's error rather than a raw exception from the first
write it would make.
"""

from __future__ import annotations

import json
import lzma
import os
import re
import sqlite3
import tempfile
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from openphysics.common import utc_seconds_ago
from openphysics.errors import (
    CheckpointInvalidError,
    CheckpointUnsupportedError,
    NotFoundError,
    OriginUnavailableError,
    ValidationError,
)
from openphysics.sharing import bookkeeping, operations
from openphysics.sharing.canonical import canonical_json
from openphysics.sharing.capture import workspace_signature
from openphysics.sharing.discovery import classify_checkpoint, scan_origin
from openphysics.sharing.materialize import materialize
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.types import Arrival, FileAnchor
from openphysics.store import ensure_project
from openphysics.store.migration import SCHEMA_VERSION

import checkpoint_lab
from openphysics.sharing import SHARING_FORMAT_VERSION
from install_lab import Share
from sharing_lab import goal, node, paper, record_directory, write


@pytest.fixture()
def share(tmp_path: Path) -> Share:
    return Share(tmp_path)


@pytest.fixture()
def published(share: Share) -> str:
    """A real checkpoint carrying a node, a research file and a record directory."""
    theirs = share.workspace("theirs")
    node(theirs, "X", "x0", goal(theirs, "G"))
    write(theirs, "write-up/a.tex", "A\n")
    record_directory(theirs, "r1", {"x.txt": "X\n"})
    return share.push(theirs)


def _aged(arrival: Arrival, seconds: int) -> Arrival:
    """``arrival`` as it would read ``seconds`` later, its signatures unmoved."""
    return replace(
        arrival,
        observed_at=utc_seconds_ago(seconds),
        unverified=tuple(
            replace(signature, first_seen_at=utc_seconds_ago(seconds))
            for signature in arrival.unverified
        ),
    )


def _passes(handle: OriginStore, checkpoint_id: str) -> tuple[Arrival, Arrival]:
    """A first classification through ``handle``, and one past the settle
    interval with every signature unmoved."""
    first = classify_checkpoint(handle, checkpoint_id)
    return first, classify_checkpoint(handle, checkpoint_id, previous=_aged(first, 31))


# --- a stored path no file system can take ----------------------------------


def _file_row(path_sql: str, *params: Any, anchor: str | None = None) -> Callable[[Any], None]:
    """A database mutation adding a file row beside `write-up/a.tex`, naming its
    object, at the path ``path_sql`` gives and, where one is given, under
    ``anchor``."""

    def mutate(conn: Any) -> None:
        conn.execute(
            "INSERT INTO checkpoint_files (family, anchor, path, object_hash) "
            f"SELECT family, {'?' if anchor is not None else 'anchor'}, {path_sql}, "
            "object_hash FROM checkpoint_files WHERE path = 'write-up/a.tex'",
            (*((anchor,) if anchor is not None else ()), *params),
        )

    return mutate


def _member_row(path_sql: str, *params: Any) -> Callable[[Any], None]:
    """A database mutation adding a member to the record directory, naming its
    one member's object, at the path ``path_sql`` gives."""

    def mutate(conn: Any) -> None:
        conn.execute(
            "INSERT INTO checkpoint_directory_members (family, unit_id, path, object_hash) "
            f"SELECT family, unit_id, {path_sql}, object_hash "
            "FROM checkpoint_directory_members WHERE path = 'x.txt'",
            params,
        )

    return mutate


_HOSTILE_PATHS = {
    "file-path-nul": _file_row("?", "write-up/a\x00b.tex"),
    "member-nul": _member_row("?", "a\x00x.txt"),
    "member-encoded-surrogate": _member_row("CAST(x'eda080782e747874' AS TEXT)"),
    "member-not-utf8": _member_row("CAST(x'ff782e747874' AS TEXT)"),
}


@pytest.mark.parametrize("hostile", sorted(_HOSTILE_PATHS))
def test_a_checkpoint_storing_a_path_no_file_system_can_take_is_invalid_everywhere(
    share: Share, published: str, hostile: str
) -> None:
    """Classified `invalid`, materialized and previewed as `CheckpointInvalidError`
    (library-016's writable text)."""
    origin = share.origin
    checkpoint_id = checkpoint_lab.rewrite(origin, published, mutate=_HOSTILE_PATHS[hostile])
    ours = share.workspace("ours")

    assert classify_checkpoint(OriginStore(origin.root), checkpoint_id).state == "invalid"
    with pytest.raises(CheckpointInvalidError):
        materialize(OriginStore(origin.root), checkpoint_id, ours.paths)
    with pytest.raises(CheckpointInvalidError):
        share.preview_pull(ours, checkpoint_id)
    assert not [
        path
        for path in (ours.paths.openphysics_dir / "sharing").rglob("*")
        if b"\xff" in os.fsencode(path)
    ]


# --- a database of another shape --------------------------------------------


def _not_sqlite(origin: OriginStore, checkpoint_id: str) -> str:
    return checkpoint_lab.rewrite(
        origin,
        checkpoint_id,
        raw_database=lambda _: checkpoint_lab.compress(b"not a database\n" * 64),
    )


def _failing_its_integrity_check(origin: OriginStore, checkpoint_id: str) -> str:
    def mutate(conn: Any) -> None:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        checkpoint_lab.guidance_entry(author_kind="robot")(conn)
        conn.execute("PRAGMA ignore_check_constraints = OFF")

    return checkpoint_lab.rewrite(origin, checkpoint_id, mutate=mutate)


def _stamped(version: int) -> Callable[[OriginStore, str], str]:
    def derive(origin: OriginStore, checkpoint_id: str) -> str:
        return checkpoint_lab.rewrite(
            origin,
            checkpoint_id,
            mutate=lambda conn: conn.execute(f"PRAGMA user_version = {version}"),
        )

    return derive


def _defining(sql: str) -> Callable[[OriginStore, str], str]:
    def derive(origin: OriginStore, checkpoint_id: str) -> str:
        return checkpoint_lab.rewrite(
            origin, checkpoint_id, mutate=lambda conn: conn.execute(sql)
        )

    return derive


_ILL_SHAPED = {
    "not-sqlite": (_not_sqlite, "file is not a database"),
    "failing-integrity-check": (_failing_its_integrity_check, "integrity check"),
    "user-version-below": (_stamped(SCHEMA_VERSION - 1), "stamped schema version"),
    "user-version-above": (_stamped(SCHEMA_VERSION + 1), "stamped schema version"),
    "extra-table": (_defining("CREATE TABLE extra (x TEXT)"), "which this build does not"),
    "extra-index": (
        _defining("CREATE INDEX extra_nodes ON nodes (label)"),
        "which this build does not",
    ),
    "trigger": (
        _defining(
            "CREATE TRIGGER extra AFTER INSERT ON nodes BEGIN "
            "DELETE FROM checkpoint_files; END"
        ),
        "holds a trigger",
    ),
    "view": (_defining("CREATE VIEW extra AS SELECT uid FROM nodes"), "holds a view"),
    "ill-shaped-file-row": (
        lambda origin, cid: checkpoint_lab.rewrite(
            origin, cid, mutate=_file_row("'write-up/b.tex'", anchor='{ "kind": "project" }')
        ),
        "not its canonical JSON",
    ),
}


@pytest.mark.parametrize("shape", sorted(_ILL_SHAPED))
def test_a_database_that_is_not_well_formed_is_invalid_everywhere(
    share: Share, published: str, shape: str
) -> None:
    """Its manifest names it, so it is read at once; it is not well-formed, so
    the checkpoint is `invalid`, and a materialization and a preview refuse it."""
    derive, detail = _ILL_SHAPED[shape]
    checkpoint_id = derive(share.origin, published)
    ours = share.workspace("ours")

    arrival = classify_checkpoint(OriginStore(share.origin.root), checkpoint_id)
    assert arrival.state == "invalid"
    assert detail in arrival.detail
    with pytest.raises(CheckpointInvalidError):
        materialize(OriginStore(share.origin.root), checkpoint_id, ours.paths)
    with pytest.raises(CheckpointInvalidError):
        share.preview_pull(ours, checkpoint_id)


def test_a_unit_row_its_family_cannot_read_is_invalid_where_the_rows_are_read(
    share: Share, published: str
) -> None:
    """Classification reads the database's file and member rows; the unit rows
    are read, every one through its family's reader, by the materialization
    (§ Reading a checkpoint, step 4), which refuses the checkpoint, and so does
    every operation reading it."""
    checkpoint_id = checkpoint_lab.rewrite(
        share.origin, published, mutate=checkpoint_lab.guidance_entry(tags="not json")
    )
    ours = share.workspace("ours")

    assert classify_checkpoint(OriginStore(share.origin.root), checkpoint_id).state == "complete"
    with pytest.raises(CheckpointInvalidError, match="guidance_entry"):
        materialize(OriginStore(share.origin.root), checkpoint_id, ours.paths)
    with pytest.raises(CheckpointInvalidError, match="guidance_entry"):
        share.preview_pull(ours, checkpoint_id)


def test_a_database_that_decompresses_past_its_raw_size_is_invalid(
    share: Share, published: str
) -> None:
    """A small file that expands far past the size its manifest names — a bomb
    or a corruption — is `invalid`, and no classification or materialization
    writes more than that size (sharing.md § Reading a checkpoint)."""
    raw = lzma.decompress(share.origin.database_path(published).read_bytes())
    bomb = checkpoint_lab.compress(raw + bytes(32 * 1024 * 1024))
    checkpoint_id = checkpoint_lab.rewrite(
        share.origin,
        published,
        raw_database=lambda _: bomb,
        manifest=lambda manifest: replace(
            manifest, database=replace(manifest.database, raw_size=len(raw))
        ),
    )
    ours = share.workspace("ours")

    arrival = classify_checkpoint(OriginStore(share.origin.root), checkpoint_id)
    assert arrival.state == "invalid"
    assert "decompresses past its raw size" in arrival.detail
    with pytest.raises(CheckpointInvalidError, match="past its raw size"):
        materialize(OriginStore(share.origin.root), checkpoint_id, ours.paths)


def _install_marker(conn: Any) -> None:
    conn.execute(
        "INSERT INTO sharing_install_state (marker_id, operation, origin_id, "
        "checkpoint_id, phase, holder_token, staging_dir, journal_path, started_at, "
        "updated_at) VALUES ('default', 'pull', 'origin-00000000000000aa', ?, "
        "'committing', 'token', '/staging', '/staging/journal.jsonl', "
        "'2026-09-27T10:00:00Z', '2026-09-27T10:00:00Z')",
        ("a" * 64,),
    )


_NOT_LEFT_EMPTY = {
    "install-marker": (_install_marker, "sharing_install_state"),
    "serving-state": (
        lambda conn: conn.execute(
            "UPDATE agent_sessions SET last_served_at = '2026-09-27T10:00:00Z'"
        ),
        "agent_sessions.last_served_at",
    ),
    "a-roster": (
        lambda conn: conn.execute(
            "UPDATE staffing_snapshots SET snapshot_json = '{\"staff\": []}'"
        ),
        "a roster",
    ),
    "a-local-state-value": (
        lambda conn: conn.execute(
            "INSERT INTO project_state_values (key, value_json, source, updated_at) "
            "VALUES ('wizard.active_step', '3', 'wizard', '2026-09-27T10:00:00Z')"
        ),
        "wizard.active_step",
    ),
    "an-active-goal": (
        lambda conn: conn.execute("UPDATE targets SET active = 1"),
        "active Goal",
    ),
}


@pytest.fixture()
def with_a_session(share: Share) -> str:
    """A real checkpoint of the graph fixture, whose sessions put the placeholder
    roster rows their helper writes into its database."""
    from test_graph_family_round_trip import build_fixture

    return share.push(share.workspace("theirs", build_fixture))


@pytest.mark.parametrize("shape", sorted(_NOT_LEFT_EMPTY))
def test_a_database_holding_what_a_checkpoint_leaves_empty_is_invalid(
    share: Share, with_a_session: str, shape: str
) -> None:
    """The coverage table's empty tables and columns hold nothing but what
    the helpers write there. Classification checks its scratch copy for them,
    on a connection of its own, so the materialization and the preview refuse
    the checkpoint from its listing's `invalid`, an install marker among them
    refused rather than waited on (sharing.md § Reading a checkpoint, step 4)."""
    placed = checkpoint_lab.rows(
        share.origin, with_a_session, "SELECT snapshot_json FROM staffing_snapshots"
    )
    assert placed and all(json == '{"unavailable": true}' for (json,) in placed)
    mutate, detail = _NOT_LEFT_EMPTY[shape]
    checkpoint_id = checkpoint_lab.rewrite(share.origin, with_a_session, mutate=mutate)
    ours = share.workspace("ours")

    started = time.monotonic()
    with pytest.raises(CheckpointInvalidError, match=re.escape(detail)):
        materialize(OriginStore(share.origin.root), checkpoint_id, ours.paths)
    assert time.monotonic() - started < 10
    with pytest.raises(CheckpointInvalidError):
        share.preview_pull(ours, checkpoint_id)


def test_a_database_holding_the_role_set_keying_spine_is_read(
    share: Share, with_a_session: str
) -> None:
    """The keying spine is a projection held in a `project_state_values` key,
    not a table of its own, so the coverage table leaves it outside what stays
    empty (sharing.md § The database, data-model.md's coverage table)."""
    spine = '{"manifest_id": "manifest-1", "entries": {}}'
    checkpoint_id = checkpoint_lab.rewrite(
        share.origin,
        with_a_session,
        mutate=lambda conn: conn.execute(
            "INSERT INTO project_state_values (key, value_json, source, updated_at) "
            "VALUES ('composition.role_set_key_spine', ?, 'system', "
            "'2026-09-27T10:00:00Z')",
            (spine,),
        ),
    )
    assert checkpoint_lab.rows(
        share.origin,
        checkpoint_id,
        "SELECT value_json FROM project_state_values "
        "WHERE key = 'composition.role_set_key_spine'",
    ) == [(spine,)]
    ours = share.workspace("ours")

    materialize(OriginStore(share.origin.root), checkpoint_id, ours.paths)
    share.preview_pull(ours, checkpoint_id)


def _refused_where_it_is_read(
    share: Share, ours: Any, checkpoint_id: str, match: str
) -> None:
    """A materialization, a Pull preview and a Diff of the checkpoint each
    refuse it as `invalid`, the refusal matching ``match``, and nothing of it
    is placed in ``ours``."""
    from openphysics.sharing_surface import WORKSPACE_LABEL, SharingSurface

    before = _tree(ours.paths.root)
    with pytest.raises(CheckpointInvalidError, match=match):
        materialize(OriginStore(share.origin.root), checkpoint_id, ours.paths)
    with pytest.raises(CheckpointInvalidError, match=match):
        share.preview_pull(ours, checkpoint_id)
    with pytest.raises(CheckpointInvalidError, match=match):
        SharingSurface(ours, ours.paths).diff(
            WORKSPACE_LABEL, f"{share.origin_id}:{checkpoint_id}"
        )
    assert _tree(ours.paths.root) == before


def _tree(root: Path) -> dict[str, bytes]:
    """Every regular file of a workspace outside `.openphysics/`, by its path."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
        and not path.is_symlink()
        and path.relative_to(root).parts[0] != ".openphysics"
    }


# --- a transcript row that is no import ---------------------------------------


def _transcript_rows(*entries: dict[str, Any]) -> Callable[[Any], None]:
    """A database mutation writing ``entries`` as the transcript imports'
    manifest, with no root row for any of them."""

    def mutate(conn: Any) -> None:
        conn.execute(
            "INSERT INTO project_state_values (key, value_json, source, updated_at) "
            "VALUES ('wizard.onboarded_transcripts', ?, 'wizard', '2026-09-27T10:00:00Z')",
            (json.dumps(list(entries)),),
        )

    return mutate


_NO_IMPORT = {
    "import_id": "imp-1111111111111111",
    "share_url": "https://example.test/share/one",
    "source": "claude",
    "build_policy": "buildable",
}


@pytest.mark.parametrize(
    "entry",
    [
        dict(_NO_IMPORT, status="failed"),
        dict(_NO_IMPORT, status="duplicate"),
        dict(_NO_IMPORT),
    ],
    ids=["failed", "duplicate", "no-status"],
)
def test_a_transcript_row_whose_status_is_not_imported_is_refused_where_it_is_read(
    share: Share, published: str, entry: dict[str, Any]
) -> None:
    """A checkpoint's database holds the `status` `imported` in each
    transcript import's row and nothing else there (sharing.md § The
    database): the listing reads what a checkpoint leaves empty and says
    `invalid` with the fault, and every read of the checkpoint's rows refuses
    it."""
    checkpoint_id = checkpoint_lab.rewrite(
        share.origin, published, mutate=_transcript_rows(entry)
    )

    arrival = classify_checkpoint(OriginStore(share.origin.root), checkpoint_id)
    assert (arrival.state, arrival.detail) == (
        "invalid",
        "the checkpoint's database is not well-formed: the database's "
        "wizard.onboarded_transcripts holds a row whose status is not imported",
    )
    _refused_where_it_is_read(
        share, share.workspace("ours"), checkpoint_id, "status is not imported"
    )


def test_a_pushed_conversation_import_is_read(share: Share) -> None:
    """The control: an imported conversation the Push carries, its row
    `imported` and its root rows standing, reads and previews."""
    from install_lab import conversation

    theirs = share.workspace("theirs")
    conversation(
        theirs,
        "imp-2222222222222222",
        "openphysics-imports/transcripts/a-chat",
        {"transcript.md": "# A chat\n", "raw.json": "{}\n"},
    )
    checkpoint_id = share.push(theirs)
    assert checkpoint_lab.rows(
        share.origin,
        checkpoint_id,
        "SELECT value_json FROM project_state_values WHERE key = 'wizard.onboarded_transcripts'",
    )
    ours = share.workspace("ours")

    materialize(OriginStore(share.origin.root), checkpoint_id, ours.paths)
    share.preview_pull(ours, checkpoint_id)


# --- a file row its family does not carry -------------------------------------


_A_WORKING_DIR = (
    '{"dir":"code","kind":"working_dir","revision":0,"target":"target-1111111111111111"}'
)
_A_PAPER_DIR = '{"kind":"paper_dir","paper":"arxiv:2501.00001"}'
_PROJECT = '{"kind":"project"}'

#: File rows no family's plans claim: each family, its anchor, and the path.
_UNCARRIED = [
    ("research_file", _PROJECT, ".openphysics/config.json"),
    ("research_file", _PROJECT, ".claude/settings.local.json"),
    ("research_file", _PROJECT, "openphysics-imports/stray.txt"),
    ("research_file", _PROJECT, "user-notes/x.md"),
    ("research_file", _PROJECT, "write-up/__pycache__/x.pyc"),
    ("research_file", _A_WORKING_DIR, ".openphysics-target"),
    ("research_file", _A_WORKING_DIR, "sub/.openphysics-target"),
    ("research_file", _A_WORKING_DIR, "build/x.py"),
    ("research_file", _A_WORKING_DIR, "sub/__pycache__/x.pyc"),
    ("research_file", _A_PAPER_DIR, "source/main.tex"),
    ("research_file", _A_PAPER_DIR, "source/readme.md"),
    ("research_file", _A_PAPER_DIR, "cite.bib"),
    ("user_note_file", _PROJECT, "notes.md"),
    ("user_note_file", _PROJECT, "user-notes-old/x.md"),
    ("user_note_file", _A_WORKING_DIR, "x.md"),
    ("main_agent_file", _PROJECT, ".openphysics/main_agent_old/x.md"),
    # A path of the family's class under an anchor of another kind.
    ("restricted_literature_file", _PROJECT, "AGENTS.md"),
    ("restricted_literature_file", _PROJECT, "x.md"),
    ("user_note_file", _A_WORKING_DIR, "user-notes/x.md"),
    ("user_note_file", _A_PAPER_DIR, "user-notes/x.md"),
    ("main_agent_file", _A_WORKING_DIR, ".openphysics/main_agent/x.md"),
    # Almost one of the names a plan claims exactly, or almost a note.
    ("research_file", _PROJECT, "requirements_ab12cd34.txt"),
    ("research_file", _PROJECT, "requirements.txt.bak"),
    ("research_file", _PROJECT, "Manifest.toml/x"),
    ("research_file", _PROJECT, ".openphysics/preamble_ab12cd34.tex"),
    ("research_file", _PROJECT, ".openphysics/preamble.tex/x"),
    ("research_file", _A_PAPER_DIR, "x.MD"),
]


def _carried_row(family: str, anchor: str, path: str) -> Callable[[Any], None]:
    """A database mutation adding a ``family`` file row at ``path`` under
    ``anchor``, naming the object of `write-up/a.tex`."""

    def mutate(conn: Any) -> None:
        conn.execute(
            "INSERT INTO checkpoint_files (family, anchor, path, object_hash) "
            "SELECT ?, ?, ?, object_hash FROM checkpoint_files WHERE path = 'write-up/a.tex'",
            (family, anchor, path),
        )

    return mutate


@pytest.mark.parametrize(
    ("family", "anchor", "path"),
    _UNCARRIED,
    ids=[f"{family}-{json.loads(anchor)['kind']}-{path}" for family, anchor, path in _UNCARRIED],
)
def test_a_file_row_its_family_does_not_carry_is_invalid_and_writes_nothing(
    share: Share, published: str, family: str, anchor: str, path: str
) -> None:
    """A file row is held to the path class its family's plans claim under its
    anchor (`data-model.md`, File classes), so a row naming the receiver's
    settings, a harness's tree, another family's folder, a directory a walk
    skips, or its own family's class under another kind of anchor is
    `invalid`, its detail naming the family and the path, and the receiver's
    tree, a file of its own at that path among it, stays as it was."""
    checkpoint_id = checkpoint_lab.rewrite(
        share.origin, published, mutate=_carried_row(family, anchor, path)
    )
    ours = share.workspace("ours")
    mine = ours.paths.root / path
    if not mine.exists():
        mine.parent.mkdir(parents=True, exist_ok=True)
        mine.write_bytes(b"the receiver's own\n")
    held = _whole_tree(ours)
    assert path in held

    arrival = classify_checkpoint(OriginStore(share.origin.root), checkpoint_id)
    assert arrival.state == "invalid"
    assert f"a {family} file row is not one its family carries: {path!r}" in arrival.detail
    with pytest.raises(CheckpointInvalidError, match="not one its family carries"):
        share.preview_pull(ours, checkpoint_id)
    assert _whole_tree(ours) == held


def _whole_tree(store: Any) -> dict[str, bytes]:
    """Every regular file under a workspace's root, by its path, its settings
    and its other `.openphysics/` files among them; the files of its database,
    and the sharing directory a read of a checkpoint keeps its copies in, are
    left out."""
    root = store.paths.root
    database = store.paths.db_path.name
    skipped = {database, f"{database}-wal", f"{database}-shm", f"{database}-journal"}
    sharing = store.paths.openphysics_dir / "sharing"
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
        and not path.is_symlink()
        and not path.is_relative_to(sharing)
        and not (path.parent == store.paths.db_path.parent and path.name in skipped)
    }


# --- a record directory outside the record roots ------------------------------


def _record_root(unit_id: str) -> Callable[[Any], None]:
    """A database mutation adding a record directory at ``unit_id``: its root
    row, and one member naming the object of the published record's."""

    def mutate(conn: Any) -> None:
        conn.execute(
            "INSERT INTO checkpoint_directory_members (family, unit_id, path, object_hash) "
            "VALUES ('record_directory', ?, '', NULL)",
            (unit_id,),
        )
        conn.execute(
            "INSERT INTO checkpoint_directory_members (family, unit_id, path, object_hash) "
            "SELECT family, ?, 'settings.local.json', object_hash "
            "FROM checkpoint_directory_members WHERE path = 'x.txt'",
            (unit_id,),
        )

    return mutate


@pytest.mark.parametrize(
    "unit_id",
    [
        ".claude",
        ".openphysics/hooks",
        ".openphysics/record/calculations",
        ".openphysics/record/code/a/b",
    ],
)
def test_a_record_directory_outside_the_record_roots_is_refused_and_writes_nothing(
    share: Share, published: str, unit_id: str
) -> None:
    """A record directory is one directory directly under a record root, as
    its family plans one: any other root is refused where the directory units
    are read, and the install writes no tree there."""
    checkpoint_id = checkpoint_lab.rewrite(share.origin, published, mutate=_record_root(unit_id))
    ours = share.workspace("ours")

    with pytest.raises(CheckpointInvalidError, match="is not a directory under a record root"):
        materialize(OriginStore(share.origin.root), checkpoint_id, ours.paths)
    with pytest.raises(CheckpointInvalidError, match="is not a directory under a record root"):
        share.preview_pull(ours, checkpoint_id)
    assert not (ours.paths.root / unit_id / "settings.local.json").exists()


def test_a_kept_both_record_directory_is_read(share: Share, published: str) -> None:
    """The control: a kept-both rename's root is one directory under a record
    root, as a build's install leaves one."""
    checkpoint_id = checkpoint_lab.rewrite(
        share.origin,
        published,
        mutate=_record_root(".openphysics/record/calculations/round-1_9b2f41c0"),
    )
    ours = share.workspace("ours")

    materialize(OriginStore(share.origin.root), checkpoint_id, ours.paths)
    share.preview_pull(ours, checkpoint_id)


# --- what the listing refuses ------------------------------------------------------


#: How the listing's detail begins for a fault of the database's.
_NOT_WELL_FORMED = "the checkpoint's database is not well-formed: "


def _listed(share: Share) -> dict[str, tuple[str, str]]:
    """Every checkpoint of the origin by a pass of a fresh handle: its state and
    its detail."""
    return {
        name: (arrival.state, arrival.detail)
        for name, arrival in scan_origin(OriginStore(share.origin.root)).items()
    }


@pytest.mark.parametrize(
    ("unit_id", "sentence"),
    [
        ("../escape", "is not a path inside the project"),
        (".claude", "is not a directory under a record root"),
        (".openphysics/hooks", "is not a directory under a record root"),
        (".openphysics/record/calculations", "is not a directory under a record root"),
        (".openphysics/record/code/a/b", "is not a directory under a record root"),
    ],
)
def test_a_record_directory_outside_the_record_roots_is_invalid_in_the_listing(
    share: Share, published: str, unit_id: str, sentence: str
) -> None:
    """Classification holds each record directory's root to its family's rule
    once the file and member rows have answered: the listing says `invalid`,
    in the words a read of the directory units refuses it in, and the pass
    over the origin lists the checkpoint beside it."""
    checkpoint_id = checkpoint_lab.rewrite(share.origin, published, mutate=_record_root(unit_id))
    detail = (
        f"{_NOT_WELL_FORMED}the checkpoint's record_directory units are malformed: "
        f"record_directory: {unit_id!r} {sentence}."
    )

    arrival = classify_checkpoint(OriginStore(share.origin.root), checkpoint_id)
    assert (arrival.state, arrival.detail) == ("invalid", detail)
    assert _listed(share) == {published: ("complete", ""), checkpoint_id: ("invalid", detail)}


@pytest.mark.parametrize(
    "entry",
    [
        dict(_NO_IMPORT, status="failed"),
        dict(_NO_IMPORT, status="duplicate"),
        dict(_NO_IMPORT),
    ],
    ids=["failed", "duplicate", "no-status"],
)
def test_a_transcript_row_that_is_no_import_is_invalid_in_a_pass_over_the_origin(
    share: Share, published: str, entry: dict[str, Any]
) -> None:
    checkpoint_id = checkpoint_lab.rewrite(
        share.origin, published, mutate=_transcript_rows(entry)
    )

    assert _listed(share) == {
        published: ("complete", ""),
        checkpoint_id: (
            "invalid",
            f"{_NOT_WELL_FORMED}the database's wizard.onboarded_transcripts holds a "
            "row whose status is not imported",
        ),
    }


def test_a_family_this_build_does_not_know_outranks_what_a_checkpoint_leaves_empty(
    share: Share, published: str
) -> None:
    """A database holding a row of a family this build does not know and a
    transcript row that is no import is `unsupported`: the rows are read before
    what stays empty."""

    def mutate(conn: Any) -> None:
        _transcript_rows(dict(_NO_IMPORT, status="failed"))(conn)
        conn.execute(
            "INSERT INTO checkpoint_files (family, anchor, path, object_hash) "
            "SELECT 'sketchbook', anchor, 'write-up/b.tex', object_hash "
            "FROM checkpoint_files WHERE path = 'write-up/a.tex'"
        )

    checkpoint_id = checkpoint_lab.rewrite(share.origin, published, mutate=mutate)

    arrival = classify_checkpoint(OriginStore(share.origin.root), checkpoint_id)
    assert (arrival.state, arrival.detail) == ("unsupported", "unknown family: 'sketchbook'")
    assert _listed(share)[checkpoint_id] == ("unsupported", "unknown family: 'sketchbook'")


def _transcripts_value(value_sql: str) -> Callable[[Any], None]:
    """A database mutation writing the transcript imports' manifest as the
    value ``value_sql`` gives."""

    def mutate(conn: Any) -> None:
        conn.execute(
            "INSERT INTO project_state_values (key, value_json, source, updated_at) "
            f"VALUES ('wizard.onboarded_transcripts', {value_sql}, 'wizard', "
            "'2026-09-27T10:00:00Z')"
        )

    return mutate


def test_a_transcripts_value_nested_deeper_than_the_decoder_reads_is_left_to_the_rows_read(
    share: Share, published: str
) -> None:
    """The check of what stays empty passes a value it cannot decode to its
    family's reader: the listing says `complete`, and a read of the rows
    refuses the checkpoint."""
    checkpoint_id = checkpoint_lab.rewrite(
        share.origin, published, mutate=_transcripts_value(f"'{_nested_text(_TOO_DEEP)}'")
    )

    assert classify_checkpoint(OriginStore(share.origin.root), checkpoint_id).state == "complete"
    assert _listed(share)[checkpoint_id] == ("complete", "")
    with pytest.raises(CheckpointInvalidError, match="nested too deep to read"):
        materialize(OriginStore(share.origin.root), checkpoint_id, share.workspace("ours").paths)


def test_a_transcripts_value_that_is_no_utf8_is_invalid_in_the_listing(
    share: Share, published: str
) -> None:
    checkpoint_id = checkpoint_lab.rewrite(
        share.origin, published, mutate=_transcripts_value("CAST(x'80ff' AS TEXT)")
    )

    arrival = classify_checkpoint(OriginStore(share.origin.root), checkpoint_id)
    assert arrival.state == "invalid"
    assert arrival.detail.startswith(f"{_NOT_WELL_FORMED}the database cannot be read: ")
    assert "UTF-8" in arrival.detail
    assert _listed(share)[checkpoint_id] == ("invalid", arrival.detail)


def test_a_pushed_conversation_and_a_kept_both_record_directory_are_complete_in_the_listing(
    share: Share, published: str
) -> None:
    from install_lab import conversation

    theirs = share.workspace("theirs")
    conversation(
        theirs,
        "imp-2222222222222222",
        "openphysics-imports/transcripts/a-chat",
        {"transcript.md": "# A chat\n", "raw.json": "{}\n"},
    )
    pushed = share.push(theirs)
    kept_both = checkpoint_lab.rewrite(
        share.origin,
        published,
        mutate=_record_root(".openphysics/record/calculations/round-1_9b2f41c0"),
    )

    listed = _listed(share)
    assert (listed[pushed], listed[kept_both]) == (("complete", ""), ("complete", ""))


def test_a_record_directory_outside_the_record_roots_with_no_member_is_invalid_in_the_listing(
    share: Share, published: str
) -> None:
    """A root row alone, an empty directory a capture can write, is held to
    the record roots as a root with members is."""

    def mutate(conn: Any) -> None:
        conn.execute(
            "INSERT INTO checkpoint_directory_members (family, unit_id, path, object_hash) "
            "VALUES ('record_directory', '.claude', '', NULL)"
        )

    checkpoint_id = checkpoint_lab.rewrite(share.origin, published, mutate=mutate)

    assert _listed(share)[checkpoint_id] == (
        "invalid",
        f"{_NOT_WELL_FORMED}the checkpoint's record_directory units are malformed: "
        "record_directory: '.claude' is not a directory under a record root.",
    )


def test_a_file_row_its_family_does_not_carry_is_named_before_a_record_root_outside_the_roots(
    share: Share, published: str
) -> None:
    """The file rows are read before the record directories' roots: a database
    holding both faults is refused for its file row."""

    def mutate(conn: Any) -> None:
        _carried_row("research_file", _PROJECT, ".openphysics/config.json")(conn)
        _record_root(".claude")(conn)

    checkpoint_id = checkpoint_lab.rewrite(share.origin, published, mutate=mutate)

    state, detail = _listed(share)[checkpoint_id]
    assert state == "invalid"
    assert detail == (
        f"{_NOT_WELL_FORMED}a research_file file row is not one its family carries: "
        "'.openphysics/config.json' under a project anchor"
    )


def _left_empty_or_outside(share: Share, published: str, case: str) -> str:
    """A checkpoint holding a record directory outside the record roots, or a
    local state value a checkpoint leaves empty."""
    if case == "record-root":
        return checkpoint_lab.rewrite(share.origin, published, mutate=_record_root(".claude"))
    mutate, _ = _NOT_LEFT_EMPTY["a-local-state-value"]
    return checkpoint_lab.rewrite(share.origin, published, mutate=mutate)


_DETAILS = {
    "record-root": (
        f"{_NOT_WELL_FORMED}the checkpoint's record_directory units are malformed: "
        "record_directory: '.claude' is not a directory under a record root."
    ),
    "left-empty": f"{_NOT_WELL_FORMED}the database holds the local state value 'wizard.active_step'",
}


@pytest.mark.parametrize("case", sorted(_DETAILS))
def test_a_refusal_at_classification_holds_through_a_handle_that_persists_its_records(
    share: Share, published: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """A handle keeping a record classifies such a checkpoint `invalid` again
    from what it remembers, without reading the database a second time; a
    second handle on the same record says `invalid` too; and no record of the
    objects the database names is written for it."""
    from read_spies import counting_reads

    checkpoint_id = _left_empty_or_outside(share, published, case)
    record = tmp_path / "cache" / "verified-objects.jsonl"
    first = OriginStore(share.origin.root, verified=record)
    arrival = classify_checkpoint(first, checkpoint_id)
    assert (arrival.state, arrival.detail) == ("invalid", _DETAILS[case])

    database = counting_reads(monkeypatch, share.origin.database_path(checkpoint_id))
    again = classify_checkpoint(first, checkpoint_id)
    assert (again.state, again.detail) == ("invalid", _DETAILS[case])
    assert database.total == 0
    second = classify_checkpoint(OriginStore(share.origin.root, verified=record), checkpoint_id)
    assert (second.state, second.detail) == ("invalid", _DETAILS[case])
    assert not (tmp_path / "cache" / f"{checkpoint_id}.objects").exists()


def test_a_settled_database_under_another_hash_holding_what_stays_empty_is_invalid(
    share: Share, published: str
) -> None:
    """A database that hashed wrong and settled is checked as one that hashed
    right: holding what a checkpoint leaves empty, it is `invalid`, not
    `complete` with the warning."""
    mutate, _ = _NOT_LEFT_EMPTY["a-local-state-value"]
    checkpoint_id = checkpoint_lab.rewrite(share.origin, published, mutate=mutate)
    path = share.origin.database_path(checkpoint_id)
    path.write_bytes(lzma.compress(lzma.decompress(path.read_bytes()), preset=1))

    first, settled = _passes(OriginStore(share.origin.root), checkpoint_id)

    assert first.state == "arriving"
    assert (settled.state, settled.detail, settled.database_modified) == (
        "invalid", _DETAILS["left-empty"], False,
    )


@pytest.mark.parametrize("shape", sorted(_NOT_LEFT_EMPTY))
def test_a_session_checkpoint_holding_what_a_checkpoint_leaves_empty_is_invalid_in_the_listing(
    share: Share, with_a_session: str, shape: str
) -> None:
    """Each fault the check of what stays empty finds, in a checkpoint whose
    sessions put the placeholder rosters there, is the listing's."""
    mutate, detail = _NOT_LEFT_EMPTY[shape]
    checkpoint_id = checkpoint_lab.rewrite(share.origin, with_a_session, mutate=mutate)

    arrival = classify_checkpoint(OriginStore(share.origin.root), checkpoint_id)
    assert arrival.state == "invalid"
    assert arrival.detail.startswith(_NOT_WELL_FORMED)
    assert detail in arrival.detail


# --- a row or a settings payload nested too deep --------------------------------


#: Deeper than the JSON decoder reads, which refuses at some 9,997 levels.
_TOO_DEEP = 20_000


def _nested_text(depth: int) -> str:
    """A JSON array nested ``depth`` levels deep, as text."""
    return "[" * depth + "]" * depth


def _nested_list(depth: int) -> list[Any]:
    """A list nested ``depth`` levels deep, built level by level."""
    value: list[Any] = []
    for _ in range(depth - 1):
        value = [value]
    return value


def _deep_state_value(conn: Any) -> None:
    conn.execute(
        "INSERT INTO project_state_values (key, value_json, source, updated_at) "
        "VALUES ('wizard.onboarded_files', ?, 'wizard', '2026-09-27T10:00:00Z')",
        (_nested_text(_TOO_DEEP),),
    )


@pytest.mark.parametrize(
    "mutate",
    [_deep_state_value, checkpoint_lab.guidance_entry(tags=_nested_text(_TOO_DEEP))],
    ids=["a-state-value", "a-unit-familys-json-column"],
)
def test_a_row_nested_deeper_than_the_decoder_reads_is_refused_where_it_is_read(
    share: Share, published: str, mutate: Any
) -> None:
    """The decoder refuses such a row as one it cannot read, and so does the
    left-empty check, which passes it to its family's reader: the checkpoint
    is refused at once by every read of its rows."""
    checkpoint_id = checkpoint_lab.rewrite(share.origin, published, mutate=mutate)
    ours = share.workspace("ours")

    started = time.monotonic()
    with pytest.raises(CheckpointInvalidError, match="nested too deep to read"):
        materialize(OriginStore(share.origin.root), checkpoint_id, ours.paths)
    assert time.monotonic() - started < 10
    _refused_where_it_is_read(share, ours, checkpoint_id, "nested too deep to read")


def test_a_settings_payload_nested_past_the_bound_is_refused(
    share: Share, published: str
) -> None:
    """A settings leaf nested 101 levels is one its family refuses, so the
    manifest that carries it is invalid and the materialization refuses it,
    naming the family, the leaf and the bound."""
    checkpoint_id = checkpoint_lab.rewrite(
        share.origin,
        published,
        manifest=lambda manifest: replace(
            manifest,
            settings={
                **manifest.settings,
                "research_context": {
                    "research_question": "",
                    "conventions": _nested_list(101),
                },
            },
        ),
    )
    ours = share.workspace("ours")

    started = time.monotonic()
    with pytest.raises(
        CheckpointInvalidError,
        match=re.escape("is malformed: research_context: 'conventions' nests deeper than 100 levels."),
    ):
        materialize(OriginStore(share.origin.root), checkpoint_id, ours.paths)
    assert time.monotonic() - started < 10


def test_a_settings_payload_nested_past_the_bound_is_refused_naming_its_family(
    share: Share, published: str
) -> None:
    """Under a scope that carries both settings families, a shallow research
    context beside operational preferences whose `workflow` nests 101 levels:
    the refusal names the family and the leaf that nests past the bound."""
    checkpoint_id = checkpoint_lab.rewrite(
        share.origin,
        published,
        manifest=lambda manifest: replace(
            manifest,
            scope=("preferences",),
            settings={
                "research_context": dict(manifest.settings["research_context"]),
                "operational_preferences": {
                    **checkpoint_lab.PREFERENCES,
                    "workflow": {"steps": _nested_list(100)},
                },
            },
        ),
    )
    ours = share.workspace("ours")

    with pytest.raises(
        CheckpointInvalidError,
        match=re.escape(
            "is malformed: operational_preferences: 'workflow' nests deeper than 100 levels."
        ),
    ):
        materialize(OriginStore(share.origin.root), checkpoint_id, ours.paths)


# --- the left-empty check, whole ----------------------------------------------


#: The tables, the columns and the import manifest keys the coverage table
#: leaves empty in a checkpoint's database (sharing.md § The database,
#: data-model.md's coverage table), written out.
_LEFT_EMPTY_TABLES = (
    "project_guidance",
    "project_state_revisions",
    "provider_artifact_manifests",
    "version_transitions",
    "turns",
    "session_artifact_records",
    "paper_old_folders",
    "sharing_publish_attempts",
    "sharing_install_state",
)
_LEFT_EMPTY_COLUMNS = {
    "agent_sessions": (
        "transcript_path",
        "session_id_from_transcript",
        "role_attribution_from_transcript",
        "attribution_drift_diagnostic",
        "current_turn_started_at",
        "full_snapshot_served_at",
        "composed_bundle_hash",
        "last_served_revisions",
        "last_served_settings",
        "last_served_at",
        "last_served_instructions",
        "last_served_digest",
    ),
    "delegation_events": ("child_session_id_from_transcript", "attribution_drift_diagnostic"),
    "change_log": ("turn_id",),
    "sharing_origins": ("folder_path", "last_seen_at"),
}
_LOCAL_IMPORT_KEYS = {
    "wizard.onboarded_files": ("origin",),
    "wizard.onboarded_transcripts": ("input_url", "error"),
}

_AT = "2026-09-27T10:00:00Z"

#: One row of each table that stays empty, each column of it a value the
#: table's checks admit.
_A_ROW: dict[str, dict[str, Any]] = {
    "project_guidance": {
        "guidance_id": "default",
        "rendered_path": "AGENTS.md",
        "updated_at": _AT,
        "updated_by": "system",
    },
    "project_state_revisions": {
        "revision_key": "graph",
        "revision": 1,
        "updated_at": _AT,
        "updated_by": "system",
    },
    "provider_artifact_manifests": {
        "manifest_id": "manifest-1",
        "manifest_version": 1,
        "provider": "claude_code",
        "provider_adapter_version": "1",
        "staffing_snapshot": "{}",
        "settings_snapshot": "{}",
        "capability_snapshot": "{}",
        "source_inputs_hash": "a" * 64,
        "provider_inputs_hash": "b" * 64,
        "stale_check_hash": "c" * 64,
        "manifest_json": "{}",
        "generated_at": _AT,
    },
    "version_transitions": {"backend_version": "0.1.18", "changed": "initial", "recorded_at": _AT},
    "turns": {"turn_id": "turn-1", "session_id": "sess-1", "turn_index": 0, "started_at": _AT},
    "session_artifact_records": {
        "uid": "record-1",
        "subagent_session_id": "sess-1",
        "artifact_kind": "file",
        "artifact_ref": "write-up/a.tex",
        "recorded_at": _AT,
    },
    "paper_old_folders": {"paper_id": 1, "old_folder": "an-old-folder"},
    "sharing_publish_attempts": {
        "attempt_id": "attempt-1",
        "origin_id": "origin-00000000000000aa",
        "checkpoint_id": "a" * 64,
        "manifest_json": "{}",
        "state": "previewed",
        "started_at": _AT,
        "updated_at": _AT,
    },
    "sharing_install_state": {
        "marker_id": "default",
        "operation": "pull",
        "origin_id": "origin-00000000000000aa",
        "checkpoint_id": "a" * 64,
        "phase": "committing",
        "holder_token": "token",
        "staging_dir": "/staging",
        "journal_path": "/staging/journal.jsonl",
        "started_at": _AT,
        "updated_at": _AT,
    },
    # The tables whose columns stay empty: a row with those columns empty.
    "agent_sessions": {
        "session_id": "sess-crafted",
        "session_kind": "main",
        "staffing_snapshot_hash": "d" * 64,
        "started_at": _AT,
    },
    "delegation_events": {
        "delegation_event_id": "delegation-1",
        "provider": "claude_code",
        "observed_at": _AT,
    },
    "change_log": {"uid": "change-1", "operation": "update", "actor": "human", "created_at": _AT},
    "sharing_origins": {
        "origin_id": "origin-00000000000000bb",
        "label": "another",
        "audience": "personal",
        "format_version": 1,
        "attached_at": _AT,
    },
}


def _insert(table: str, **columns: Any) -> Callable[[Any], None]:
    row = {**_A_ROW[table], **columns}

    def mutate(conn: Any) -> None:
        conn.execute(
            f'INSERT INTO "{table}" ({", ".join(row)}) VALUES ({", ".join("?" for _ in row)})',
            tuple(row.values()),
        )

    return mutate


def _import_row(key: str, local: str) -> Callable[[Any], None]:
    """A database mutation writing one import manifest row under ``key``
    carrying the machine-local key ``local``; a transcript's row is
    `imported`, as the helper writes it."""
    entry: dict[str, Any] = {"import_id": "imp-4444444444444444", local: "/elsewhere"}
    if key == "wizard.onboarded_transcripts":
        entry["status"] = "imported"

    def mutate(conn: Any) -> None:
        conn.execute(
            "INSERT INTO project_state_values (key, value_json, source, updated_at) "
            "VALUES (?, ?, 'wizard', ?)",
            (key, json.dumps([entry]), _AT),
        )

    return mutate


def test_the_left_empty_check_reads_what_the_contract_leaves_empty() -> None:
    from openphysics.sharing import database

    assert database._EMPTY_TABLES == _LEFT_EMPTY_TABLES
    assert dict(database._EMPTY_COLUMNS) == _LEFT_EMPTY_COLUMNS
    assert database._LOCAL_IMPORT_KEYS == _LOCAL_IMPORT_KEYS
    assert set(_A_ROW) == set(_LEFT_EMPTY_TABLES) | set(_LEFT_EMPTY_COLUMNS)


_LEFT_EMPTY = [
    *(
        pytest.param(_insert(table), f"holds a row in {table},", id=f"table-{table}")
        for table in _LEFT_EMPTY_TABLES
    ),
    *(
        pytest.param(
            _insert(table, **{column: "local"}),
            f"holds a value in {table}.{column},",
            id=f"column-{table}.{column}",
        )
        for table, columns in _LEFT_EMPTY_COLUMNS.items()
        for column in columns
    ),
    *(
        pytest.param(
            _import_row(key, local),
            f"the database's {key} holds an import's machine-local source",
            id=f"import-{key}.{local}",
        )
        for key, locals_ in _LOCAL_IMPORT_KEYS.items()
        for local in locals_
    ),
]


@pytest.mark.parametrize(("mutate", "detail"), _LEFT_EMPTY)
def test_each_table_column_and_import_key_the_contract_leaves_empty_is_refused(
    share: Share, published: str, mutate: Any, detail: str
) -> None:
    """One row in a table, one value in a column or one machine-local key in
    an import's row, written into a real checkpoint's database, makes the
    classification `invalid`, so the materialization refuses the checkpoint
    from its listing, naming the table, the column or the manifest key."""
    checkpoint_id = checkpoint_lab.rewrite(share.origin, published, mutate=mutate)
    ours = share.workspace("ours")

    with pytest.raises(CheckpointInvalidError, match=re.escape(detail)):
        materialize(OriginStore(share.origin.root), checkpoint_id, ours.paths)


@pytest.mark.parametrize(("mutate", "detail"), _LEFT_EMPTY)
def test_each_table_column_and_import_key_the_contract_leaves_empty_is_invalid_in_the_listing(
    share: Share, published: str, mutate: Any, detail: str
) -> None:
    """Classification checks what a checkpoint leaves empty over its scratch
    copy, so each of these faults, an import carrying its machine-local source
    among them, is `invalid` in the listing with its sentence."""
    checkpoint_id = checkpoint_lab.rewrite(share.origin, published, mutate=mutate)

    arrival = classify_checkpoint(OriginStore(share.origin.root), checkpoint_id)
    assert arrival.state == "invalid"
    assert arrival.detail.startswith(_NOT_WELL_FORMED)
    assert detail in arrival.detail


# --- a name the database library cannot decode ----------------------------------


def _unvacuumed(mutate: Callable[[Any], None]) -> Callable[[bytes], bytes]:
    """A compressed database's bytes with ``mutate`` run on them and nothing
    rebuilt after, so a schema row changed in place stays as it was written."""

    def derive(compressed: bytes) -> bytes:
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "checkpoint.db"
            path.write_bytes(lzma.decompress(compressed))
            conn = sqlite3.connect(path)
            try:
                mutate(conn)
                conn.commit()
            finally:
                conn.close()
            return checkpoint_lab.compress(path.read_bytes())

    return derive


def _an_index_name_alone(conn: Any) -> None:
    """One byte of `idx_turns_session`'s name in `sqlite_master` that is no
    UTF-8, its `CREATE` text as it was."""
    conn.execute("PRAGMA writable_schema = ON")
    conn.execute(
        "UPDATE sqlite_master SET name = CAST(? AS TEXT) WHERE name = 'idx_turns_session'",
        (b"idx_turns_s\xffssion",),
    )
    conn.execute("PRAGMA writable_schema = OFF")


def _a_column_name_in_its_create_text(conn: Any) -> None:
    """One byte of a column's name inside `idx_turns_session`'s `CREATE` text
    that is no UTF-8."""
    conn.execute("PRAGMA writable_schema = ON")
    (sql,) = conn.execute(
        "SELECT sql FROM sqlite_master WHERE name = 'idx_turns_session'"
    ).fetchone()
    assert "session_id" in sql
    conn.execute(
        "UPDATE sqlite_master SET sql = CAST(? AS TEXT) WHERE name = 'idx_turns_session'",
        (sql.encode("utf-8").replace(b"session_id", b"s\xffssion_id", 1),),
    )
    conn.execute("PRAGMA writable_schema = OFF")


@pytest.mark.parametrize(
    "mutate",
    [_an_index_name_alone, _a_column_name_in_its_create_text],
    ids=["an-index-name-alone", "a-column-name-in-its-create-text"],
)
def test_a_database_with_a_name_that_is_no_utf8_is_invalid_and_its_neighbours_listed(
    share: Share, published: str, mutate: Any
) -> None:
    """The decode error the database library raises over such a name is the
    copy's fault: its checkpoint is `invalid`, the checkpoint beside it is
    listed, and a discovery pass over the origin raises nothing."""
    checkpoint_id = checkpoint_lab.rewrite(
        share.origin, published, raw_database=_unvacuumed(mutate)
    )

    for _ in range(2):
        states = {
            name: arrival.state
            for name, arrival in scan_origin(OriginStore(share.origin.root)).items()
        }
        assert states == {published: "complete", checkpoint_id: "invalid"}


def test_a_compressed_database_cut_short_is_arriving_then_invalid_once_settled(
    share: Share, published: str
) -> None:
    path = share.origin.database_path(published)
    whole = path.read_bytes()
    path.write_bytes(whole[: len(whole) // 2])

    first, settled = _passes(OriginStore(share.origin.root), published)

    assert first.state == "arriving"
    assert [signature.object_hash for signature in first.unverified] == [
        share.origin.read_checkpoint(published).manifest.database.hash
    ]
    assert settled.state == "invalid"
    assert "does not decompress" in settled.detail


def test_a_well_formed_database_under_another_hash_is_complete_with_the_warning(
    share: Share, published: str
) -> None:
    """Changed outside OpenPhysics and still well-formed: the user's call
    (ruling R63), so it is `complete`, and it is read, its materialization
    carrying the warning."""
    path = share.origin.database_path(published)
    path.write_bytes(lzma.compress(lzma.decompress(path.read_bytes()), preset=1))
    ours = share.workspace("ours")
    handle = OriginStore(share.origin.root)

    first, settled = _passes(handle, published)

    assert first.state == "arriving"
    assert settled.state == "complete"
    assert settled.database_modified is True
    materialization = materialize(handle, published, ours.paths)
    assert materialization.database_modified is True


def test_a_schema_version_above_this_builds_is_unsupported(
    share: Share, published: str
) -> None:
    newer = checkpoint_lab.rewrite(
        share.origin,
        published,
        manifest=lambda manifest: replace(
            manifest, database=replace(manifest.database, schema_version=SCHEMA_VERSION + 1)
        ),
    )
    ours = share.workspace("ours")

    assert classify_checkpoint(OriginStore(share.origin.root), newer).state == "unsupported"
    with pytest.raises(CheckpointUnsupportedError):
        materialize(OriginStore(share.origin.root), newer, ours.paths)


def test_another_format_version_is_unsupported(share: Share, published: str) -> None:
    """The format is at version 1, the only one this build reads: a manifest at
    any other version is unsupported."""
    payload = checkpoint_lab.payload(share.origin.read_checkpoint(published).manifest)
    payload["format_version"] = SHARING_FORMAT_VERSION + 1
    another_version = checkpoint_lab.put(
        share.origin,
        raw=canonical_json(payload),
        database=share.origin.database_path(published).read_bytes(),
    )

    arrival = classify_checkpoint(OriginStore(share.origin.root), another_version)
    assert arrival.state == "unsupported"


def test_a_directory_without_its_manifest_is_passed_by(share: Share, published: str) -> None:
    """A checkpoint is its manifest: a directory holding a database and no
    `checkpoint.json` is no checkpoint, whatever else the origin holds."""
    stray = "e" * 64
    directory = share.origin.checkpoint_path(stray).parent
    directory.mkdir()
    (directory / "database.db.xz").write_bytes(
        share.origin.database_path(published).read_bytes()
    )
    handle = OriginStore(share.origin.root)

    assert handle.list_checkpoint_ids() == (published,)
    assert set(scan_origin(handle)) == {published}
    with pytest.raises(NotFoundError):
        classify_checkpoint(handle, stray)


# --- the install's containment, and names the workspace cannot take ------------


def test_install_places_nothing_outside_the_project_whatever_a_path_names(
    share: Share,
) -> None:
    """A path that climbs out of its anchor is refused before it is joined, and
    the joined path is checked again once normalized, so a paper folder the
    local row names cannot carry a write out of the project either."""
    from openphysics.sharing.install import _resolve

    ours = share.workspace("ours")
    project = FileAnchor(kind="project")
    for relative in (False, True):
        with pytest.raises(ValidationError, match="inside its anchor"):
            _resolve(ours, ours.paths, project, "../pwned.txt", create=False, relative=relative)

    held = paper(ours, {"arxiv_id": "2501.00001"})
    with ours._write_transaction() as conn:
        conn.execute(
            "UPDATE papers SET folder = '../../outside' WHERE paper_id = ?", (held["paper_id"],)
        )
    climbing = FileAnchor(kind="paper_dir", paper="arxiv:2501.00001")
    for relative in (False, True):
        with pytest.raises(ValidationError, match="inside the project"):
            _resolve(ours, ours.paths, climbing, "notes.md", create=False, relative=relative)


def test_a_workspace_file_whose_name_is_not_utf8_is_refused_by_name(share: Share) -> None:
    """A Pull or Move Base preview signs the workspace's files by unit id; a
    file named with a byte that is not UTF-8 is refused naming it, as the Push
    refuses it, never a raw codec error (library-031)."""
    ours = share.workspace("ours")
    directory = os.fsencode(ours.paths.root / "write-up")
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, b"bad\xff.tex"), "wb") as handle:
        handle.write(b"x")

    with pytest.raises(ValidationError, match=r"bad\\udcff\.tex"):
        workspace_signature(ours, ours.paths, ())


# --- a file of the origin that cannot be read --------------------------------


_UNPRIVILEGED = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="a permission fault needs an unprivileged user",
)


def _locked(path: Path) -> Path:
    path.chmod(0)
    return path


@_UNPRIVILEGED
def test_a_database_that_cannot_be_read_refuses_the_materialization(
    share: Share, published: str
) -> None:
    """Classification answers from what the handle verified, so a mode change
    surfaces where the bytes are read: the materialization refuses with the
    unavailable origin, naming the database (sharing.md § origin.py; review r2
    S4)."""
    handle = OriginStore(share.origin.root)
    assert classify_checkpoint(handle, published).state == "complete"
    path = _locked(handle.database_path(published))
    ours = share.workspace("ours")
    try:
        with pytest.raises(OriginUnavailableError, match="Permission denied") as caught:
            materialize(handle, published, ours.paths)
    finally:
        path.chmod(0o600)
    assert str(path) in str(caught.value)


@_UNPRIVILEGED
def test_an_object_that_cannot_be_read_at_the_install_refuses_it(
    share: Share, published: str
) -> None:
    """The install reads each file's object as it stages it; one that cannot be
    read refuses the Pull with the unavailable origin before anything is placed
    (review r2 S4)."""
    ours = share.workspace("ours")
    preview = share.preview_pull(ours, published)
    ((name,),) = checkpoint_lab.rows(
        share.origin,
        published,
        "SELECT object_hash FROM checkpoint_files WHERE path = 'write-up/a.tex'",
    )
    path = _locked(share.origin.object_path(name))
    try:
        with pytest.raises(OriginUnavailableError, match="Permission denied"):
            operations.apply_preview(ours, ours.paths, preview)
    finally:
        path.chmod(0o600)
    assert not (ours.paths.root / "write-up" / "a.tex").exists()


@_UNPRIVILEGED
def test_a_restore_reads_its_bookkeeping_units_from_the_materialization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restore reads the checkpoint's `workspace_bookkeeping` units from the
    materialization its preview made (`operations.py` `_bookkeeping_units`), so
    an origin whose database cannot be read once the preview is built holds up
    nothing the restore reads from it."""
    share = Share(tmp_path, audience="personal")
    home = share.workspace("home")
    node(home, "X", "x0", goal(home, "G"))
    # Another attached origin's draft is what a workspace_bookkeeping unit carries.
    group = OriginStore.create(tmp_path / "group", label="group", audience="collaborators")
    bookkeeping.attach_origin(home, group.identity(), group.root)
    checkpoint_id = share.push(home, scope=share.draft(home).scope)
    path = share.origin.database_path(checkpoint_id)
    previewed = operations.preview_move_base

    def then_locked(*args: object, **kwargs: object) -> object:
        preview = previewed(*args, **kwargs)
        _locked(path)
        return preview

    monkeypatch.setattr(operations, "preview_move_base", then_locked)
    fresh = ensure_project(tmp_path / "fresh")
    try:
        operations.restore_workspace(fresh, fresh.paths, share.origin.root, checkpoint_id)
    finally:
        path.chmod(0o600)
    assert sorted(row["origin_id"] for row in fresh.list_sharing_origins()) == sorted(
        [share.origin_id, group.identity().origin_id]
    )
