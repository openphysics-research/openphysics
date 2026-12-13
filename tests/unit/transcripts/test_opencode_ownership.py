"""Project ownership of OpenCode sessions, read out of the shared database.

Every session OpenCode has ever run — every project's, every clone's — lives in
one SQLite file, so ownership is the whole safety story: nothing else stops one
project's daemon from observing another's transcripts. The classification keys
on `session.directory` and never on the project row, and these tests stage the
configurations Phase 0 showed the project row getting wrong.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from openphysics.project import ProjectPaths
from openphysics.providers.opencode.adapter import OpenCodeAdapter
from openphysics.providers.opencode.transcripts import (
    discover_transcripts,
    reset_change_gate,
    transcript_export_dir,
)
from openphysics.providers.opencode_paths import OpenCodePaths
from openphysics.service import BackendService
from openphysics.transcripts import TranscriptWatcher

from opencode_fixture import (
    CLONE_A_SESSION,
    CLONE_B_SESSION,
    GLOBAL_A_SESSION,
    GLOBAL_B_SESSION,
    MAIN_CHILD,
    MAIN_PARENT,
    SUBDIRECTORY_SESSION,
    UNRELATED_SESSION,
    build_opencode_database,
    load_opencode_fixture,
    stage_project,
)


def _classify(project_root: Path, database: Path) -> dict[str, tuple[str, str]]:
    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )
    return {
        str(source.session_id): (source.membership_status, source.membership_reason)
        for source in [*discovery.sources, *discovery.classifications]
    }


def _adapter(database: Path | None, tmp_path: Path) -> OpenCodeAdapter:
    return OpenCodeAdapter(
        opencode_paths=OpenCodePaths(
            home=tmp_path,
            data=tmp_path / "data",
            config=tmp_path / "config",
            database=database,
        )
    )


# --- membership ------------------------------------------------------------


def test_session_in_its_own_directory_is_a_member(tmp_path: Path) -> None:
    project_root, database = stage_project(tmp_path)

    assert _classify(project_root, database)[MAIN_PARENT] == (
        "member",
        "session_directory_exact",
    )


def test_sibling_clone_sharing_one_project_row_is_not_admitted(tmp_path: Path) -> None:
    """The hazard Phase 0 measured: `project.id` derives from the git remote, so
    two clones of one remote share a project row whose `worktree` names
    whichever clone created it. Classifying on that row would admit the other
    clone's sessions as this project's own.
    """
    root, database = stage_project(tmp_path)
    checkouts = root.parent

    # Both sessions are filed under one project row, whose worktree is cloneA.
    connection = sqlite3.connect(database)
    try:
        rows = dict(
            connection.execute(
                "SELECT id, project_id FROM session WHERE id IN (?, ?)",
                (CLONE_A_SESSION, CLONE_B_SESSION),
            )
        )
        worktrees = {
            row[0]: row[1]
            for row in connection.execute("SELECT id, worktree FROM project")
        }
    finally:
        connection.close()
    assert rows[CLONE_A_SESSION] == rows[CLONE_B_SESSION]
    assert worktrees[rows[CLONE_B_SESSION]] == str(checkouts / "cloneA")

    from_clone_a = _classify(checkouts / "cloneA", database)
    from_clone_b = _classify(checkouts / "cloneB", database)

    assert from_clone_a[CLONE_A_SESSION] == ("member", "session_directory_exact")
    assert from_clone_a[CLONE_B_SESSION] == ("foreign", "session_directory_outside_root")
    assert from_clone_b[CLONE_B_SESSION] == ("member", "session_directory_exact")
    assert from_clone_b[CLONE_A_SESSION] == ("foreign", "session_directory_outside_root")


def test_global_project_id_carries_no_membership_information(tmp_path: Path) -> None:
    """A directory with no git remote and no commits is filed under
    `project_id = 'global'`, whose `worktree` column is rewritten on every open.
    Two unrelated directories therefore share the row, and the directory is the
    only thing that separates them.
    """
    root, database = stage_project(tmp_path)
    checkouts = root.parent

    connection = sqlite3.connect(database)
    try:
        project_ids = {
            row[0]: row[1]
            for row in connection.execute(
                "SELECT id, project_id FROM session WHERE id IN (?, ?)",
                (GLOBAL_A_SESSION, GLOBAL_B_SESSION),
            )
        }
    finally:
        connection.close()
    assert set(project_ids.values()) == {"global"}

    from_a = _classify(checkouts / "globalA", database)
    assert from_a[GLOBAL_A_SESSION] == ("member", "session_directory_exact")
    assert from_a[GLOBAL_B_SESSION] == ("foreign", "session_directory_outside_root")


def test_session_opened_from_a_subdirectory_is_a_member(tmp_path: Path) -> None:
    """`opencode` started in `main/src` records `directory=<root>/main/src` and
    `path=src`; it is the same project."""
    project_root, database = stage_project(tmp_path)

    assert _classify(project_root, database)[SUBDIRECTORY_SESSION] == (
        "member",
        "session_directory_within_root",
    )


def test_unrelated_project_is_foreign(tmp_path: Path) -> None:
    project_root, database = stage_project(tmp_path)

    assert _classify(project_root, database)[UNRELATED_SESSION] == (
        "foreign",
        "session_directory_outside_root",
    )


def test_session_opened_in_an_ancestor_of_the_root_is_foreign(tmp_path: Path) -> None:
    """The membership boundary in the other direction: below the canonical root
    is the same project, above it is not.

    Classified against `<checkouts>/main/src`, the session opened in
    `<checkouts>/main` sits one level up. A checkout opened as a workspace and a
    subdirectory of it opened as one are different projects with different
    daemons, and the ancestor's sessions are not this project's to read.
    """
    project_root, database = stage_project(tmp_path, checkout="main/src")

    classified = _classify(project_root, database)
    assert classified[SUBDIRECTORY_SESSION] == ("member", "session_directory_exact")
    assert classified[MAIN_PARENT] == ("foreign", "session_directory_outside_root")


def test_session_without_a_directory_inherits_its_parent(tmp_path: Path) -> None:
    """A legacy row may persist an empty `directory`. It carries no evidence of
    its own, so the parent decides — and a child of a foreign parent stays out.
    """
    root, database = stage_project(tmp_path)
    connection = sqlite3.connect(database)
    try:
        connection.execute("UPDATE session SET directory = '' WHERE id = ?", (MAIN_CHILD,))
        connection.commit()
    finally:
        connection.close()

    assert _classify(root, database)[MAIN_CHILD] == ("member", "accepted_parent")
    assert _classify(root.parent / "cloneA", database)[MAIN_CHILD] == (
        "foreign",
        "foreign_parent",
    )


def test_session_without_a_directory_or_a_parent_is_deferred(tmp_path: Path) -> None:
    root, database = stage_project(tmp_path)
    connection = sqlite3.connect(database)
    try:
        connection.execute("UPDATE session SET directory = '' WHERE id = ?", (MAIN_PARENT,))
        connection.commit()
    finally:
        connection.close()

    assert _classify(root, database)[MAIN_PARENT] == (
        "deferred",
        "session_directory_missing",
    )


def test_disagreeing_path_columns_are_malformed(tmp_path: Path) -> None:
    """`path` is `directory` relative to the worktree resolved at open, so a
    `path` that is not a suffix of `directory` means the two columns describe
    different opens. Fail closed rather than pick one."""
    root, database = stage_project(tmp_path)
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE session SET path = 'somewhere/else' WHERE id = ?", (MAIN_PARENT,)
        )
        connection.commit()
    finally:
        connection.close()

    assert _classify(root, database)[MAIN_PARENT] == (
        "malformed",
        "session_path_not_a_suffix_of_directory",
    )


def test_parent_cycle_is_conflicting_rather_than_a_hang(tmp_path: Path) -> None:
    root, database = stage_project(tmp_path)
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE session SET directory = '', parent_id = ? WHERE id = ?",
            (MAIN_CHILD, MAIN_PARENT),
        )
        connection.execute(
            "UPDATE session SET directory = '' WHERE id = ?", (MAIN_CHILD,)
        )
        connection.commit()
    finally:
        connection.close()

    statuses = _classify(root, database)
    assert statuses[MAIN_PARENT] == ("conflicting", "parent_cycle")
    assert statuses[MAIN_CHILD][0] == "conflicting"


def test_missing_parent_defers_rather_than_admitting(tmp_path: Path) -> None:
    root, database = stage_project(tmp_path)
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE session SET directory = '', parent_id = 'ses_not_here' WHERE id = ?",
            (MAIN_CHILD,),
        )
        connection.commit()
    finally:
        connection.close()

    assert _classify(root, database)[MAIN_CHILD] == ("deferred", "parent_missing")


# --- read-only safety ------------------------------------------------------


def test_reading_leaves_the_database_byte_identical(tmp_path: Path) -> None:
    """The database belongs to the harness: a `mode=ro` connection refuses every
    write at the SQLite level, so the file's bytes are the same afterwards.

    The WAL index beside it is a different matter — SQLite builds `-shm` (and an
    empty `-wal`) to read a WAL database at all, whoever opens it — so the
    assertion is on the database file, not on the directory.
    """
    project_root, database = stage_project(tmp_path)
    digest = hashlib.sha256(database.read_bytes()).hexdigest()
    stat_before = database.stat()

    for _ in range(3):
        reset_change_gate()
        discovery = discover_transcripts(
            provider_name="opencode", database=database, project_root=project_root
        )
        assert discovery.sources

    assert hashlib.sha256(database.read_bytes()).hexdigest() == digest
    assert database.stat().st_size == stat_before.st_size
    assert database.stat().st_mtime_ns == stat_before.st_mtime_ns


def test_the_reader_cannot_write_to_the_database(tmp_path: Path) -> None:
    """Directly: the connection the reader opens rejects a write."""
    _, database = stage_project(tmp_path)
    from openphysics.providers.opencode.transcripts import _connect

    connection = _connect(database)
    try:
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("UPDATE session SET title = 'tampered'")
    finally:
        connection.close()


# --- degraded discovery ----------------------------------------------------


@pytest.mark.parametrize(
    ("database_name", "reason"),
    [(None, "database_in_memory"), ("absent.db", "database_missing")],
)
def test_no_database_is_empty_incomplete_and_says_why(
    tmp_path: Path, database_name: str | None, reason: str
) -> None:
    """`OPENCODE_DB=:memory:` leaves nothing on disk and a missing file may mean
    the path was resolved on the wrong installation channel. Neither is an
    error, and neither is authoritative: `complete=False` keeps the watcher from
    retiring what it never looked at."""
    project_root = tmp_path / "project"
    project_root.mkdir()
    database = None if database_name is None else tmp_path / database_name

    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )

    assert discovery.sources == []
    assert discovery.complete is False
    assert [(row.source_id, row.membership_reason) for row in discovery.classifications] == [
        ("opencode:database", reason)
    ]
    assert discovery.classifications[0].path == (
        Path(":memory:") if database is None else database
    )


def test_an_unreadable_database_degrades_rather_than_raising(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    database = tmp_path / "opencode.db"
    database.write_bytes(b"this is not a SQLite file")

    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=project_root
    )

    assert discovery.sources == []
    assert discovery.complete is False
    assert discovery.classifications[0].membership_reason == "database_unreadable"


def test_no_project_root_classifies_nothing(tmp_path: Path) -> None:
    """Without a canonical root there is nothing to classify against, so the
    pass admits nothing rather than guessing."""
    _, database = stage_project(tmp_path)

    discovery = discover_transcripts(
        provider_name="opencode", database=database, project_root=None
    )

    assert discovery.sources == []
    assert discovery.complete is False
    assert discovery.classifications[0].membership_reason == "project_root_unavailable"


# --- the attachment path --------------------------------------------------


def test_the_export_lands_under_the_project_generated_tree(tmp_path: Path) -> None:
    project_root, _ = stage_project(tmp_path)

    assert transcript_export_dir(project_root) == (
        ProjectPaths(project_root).generated_dir / "opencode" / "transcripts"
    )


# --- the watcher and the service ------------------------------------------


def test_watcher_admits_only_this_project_and_parses_its_sessions(
    tmp_path: Path,
) -> None:
    """The database-source seam end to end: the watcher asks the adapter for
    each session's stat, parses it from the database, and accepts it — and no
    file is written under the project for any of it."""
    project_root, database = stage_project(tmp_path)
    adapter = _adapter(database, tmp_path)
    watcher = TranscriptWatcher(adapter, project_root)

    result = watcher.poll()

    assert result.sessions
    assert {session.session_id for session in result.sessions} == {
        source.session_id for source in result.discovery.sources
    }
    assert all(session.membership_status == "member" for session in result.sessions)
    assert MAIN_PARENT in {session.session_id for session in result.sessions}
    assert CLONE_A_SESSION not in {session.session_id for session in result.sessions}
    assert all(source.kind == "database" for source in result.discovery.sources)
    assert not transcript_export_dir(project_root).exists()


def test_watcher_reparses_nothing_when_the_database_has_not_moved(
    tmp_path: Path,
) -> None:
    project_root, database = stage_project(tmp_path)
    watcher = TranscriptWatcher(_adapter(database, tmp_path), project_root)
    first = watcher.poll()
    assert first.changed_sources

    second = watcher.poll()
    third = watcher.poll()

    assert second.changed_sources == []
    assert third.changed_sources == []
    # The first poll's fingerprint carries an empty prior cursor for every
    # source, so it never repeats; from the second on, a quiet database is a
    # quiet fingerprint and the sync cycle above the watcher rests.
    assert third.fingerprint == second.fingerprint


def test_a_service_sync_stores_only_this_projects_sessions(
    tmp_path: Path,
) -> None:
    project_root, database = stage_project(tmp_path)
    service = BackendService(project_root)
    service.initialize_project()
    adapter = _adapter(database, tmp_path)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root, logger=service.logger)

    service.sync_transcripts()

    rows = service.store.list_sessions(limit=None)
    session_ids = {row["session_id"] for row in rows}
    assert MAIN_PARENT in session_ids
    assert CLONE_A_SESSION not in session_ids
    assert GLOBAL_B_SESSION not in session_ids
    assert {row["provider"] for row in rows} == {"opencode"}


# --- the fixture itself ----------------------------------------------------


def test_fixture_carries_the_shapes_its_manifest_claims(tmp_path: Path) -> None:
    """The fixture's `sessions` map is its own index; a subset extracted from a
    fresh capture that lost a shape should fail here rather than quietly weaken
    every test above."""
    fixture = load_opencode_fixture()
    session_ids = {row["id"] for row in fixture["tables"]["session"]}

    assert set(fixture["sessions"]) == session_ids
    assert {row["aggregate_id"] for row in fixture["tables"]["event_sequence"]} == session_ids
    assert fixture["opencode_version"] == "1.18.26"

    parents = {row["id"]: row["parent_id"] for row in fixture["tables"]["session"]}
    assert len([child for child, parent in parents.items() if parent]) >= 4
    tools = {
        row["data"].get("tool")
        for row in fixture["tables"]["part"]
        if row["data"].get("type") == "tool"
    }
    assert {"task", "apply_patch", "edit", "write"} <= tools
    assert any(
        row["data"].get("synthetic") is True for row in fixture["tables"]["part"]
    )


def test_fixture_paths_are_all_placeholders(tmp_path: Path) -> None:
    """No machine of the maintainer's may reach the public tree, and the
    substitution is what lets one capture stand in for six checkouts."""
    text = json.dumps(load_opencode_fixture())

    assert "/home/" not in text
    assert text.count("{{ROOT}}") > 50


def test_a_subset_build_carries_only_the_named_sessions(tmp_path: Path) -> None:
    database = build_opencode_database(
        tmp_path / "subset.db", tmp_path / "root", session_ids={MAIN_PARENT}
    )

    connection = sqlite3.connect(database)
    try:
        assert [row[0] for row in connection.execute("SELECT id FROM session")] == [
            MAIN_PARENT
        ]
        assert connection.execute(
            "SELECT count(*) FROM message WHERE session_id <> ?", (MAIN_PARENT,)
        ).fetchone()[0] == 0
    finally:
        connection.close()
