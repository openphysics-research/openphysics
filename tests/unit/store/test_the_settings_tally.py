"""The thread's tally of committed moves of the `settings` revision
(`store/_internal.py`, `settings_moves_on_this_thread`), by which the engine
tells its own move from another process's.

A move is counted where the bump's statement moved a revision row, at the
commit of its transaction. A configuration write passes over a database whose
schema is not there yet, and over no other database error.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.service import BackendService
from openphysics.sharing import database
from openphysics.store._internal import settings_moves_on_this_thread


@pytest.fixture()
def backend(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def test_a_materializations_settings_write_adds_nothing_to_the_tally(tmp_path: Path) -> None:
    """A checkpoint's database holds no revision row: its settings write moves
    no revision, so it counts none."""
    paths = database.DatabaseDirectoryPaths(tmp_path / "build")
    database.create(paths)
    before = settings_moves_on_this_thread()

    paths.update_config(lambda config: {**config, "research_question": "from a checkpoint"})

    assert settings_moves_on_this_thread() == before


def test_a_roster_write_that_moves_settings_and_staffing_counts_one_move(
    backend: BackendService,
) -> None:
    store = backend.store
    before = store.get_revision_snapshot()
    tally = settings_moves_on_this_thread()

    store.update_staff_roster(
        lambda roster: [
            {**member, "model": "opus"} if member["slot"] == "subagent" else member
            for member in roster
        ]
    )

    after = store.get_revision_snapshot()
    assert (after["settings"] - before["settings"], after["staffing"] - before["staffing"]) == (1, 1)
    assert settings_moves_on_this_thread() == tally + 1


def test_a_move_in_a_write_that_is_rolled_back_is_not_counted(backend: BackendService) -> None:
    store = backend.store
    revision = store.get_revision("settings")
    tally = settings_moves_on_this_thread()

    with pytest.raises(RuntimeError, match="rolled back"):
        with store.atomic_write_batch():
            store.bump_settings_revision(actor="human")
            raise RuntimeError("rolled back")

    assert store.get_revision("settings") == revision
    assert settings_moves_on_this_thread() == tally


def test_the_move_passes_over_a_missing_table_and_no_other_database_error(
    backend: BackendService,
) -> None:
    store = backend.store
    missing = sqlite3.connect(":memory:")
    store._move_config_revisions(missing, ["settings"], actor="human")

    misshapen = sqlite3.connect(":memory:")
    misshapen.execute("CREATE TABLE project_state_revisions (revision_key TEXT, revision INTEGER)")
    with pytest.raises(sqlite3.OperationalError, match="no such column"):
        store._move_config_revisions(misshapen, ["settings"], actor="human")
