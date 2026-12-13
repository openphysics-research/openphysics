"""Materialization: a checkpoint's database copied, verified and converted into
a local read-only cache."""

from __future__ import annotations

import errno
import json
import os
import shutil
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import (
    CheckpointIncompleteError,
    CheckpointInvalidError,
    CheckpointUnsupportedError,
    ConflictError,
    MaterializationEvictedError,
)
from openphysics.sharing import READER_RULES, SHARING_FORMAT_VERSION
from openphysics.sharing import materialize as materialize_module
from openphysics.sharing.canonical import canonical_json, object_hash
from openphysics.sharing.diff import comparable_checkpoint, diff_states
from openphysics.sharing.materialize import (
    evict_materializations,
    materialization_paths,
    materialization_root,
    materialization_store,
    materialize,
)
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.families import guidance_entry
from openphysics.sharing.types import CaptureContext
from openphysics.store import SCHEMA_VERSION, OpenPhysicsStore

import checkpoint_lab
from fake_families import FakeDirectoryFamily, FakeFileFamily, FakeUnitFamily
from sharing_lab import Lab, goal, node, write


def a_context(store: OpenPhysicsStore, *scope: str) -> CaptureContext:
    return CaptureContext(store=store, paths=store.paths, scope=tuple(scope))


@pytest.fixture()
def a_checkpoint(
    workspace: OpenPhysicsStore,
    register_families: Any,
    project_file: Any,
    record_directory: Any,
    publish: Any,
) -> str:
    """A checkpoint carrying two units, two files and a record directory."""
    register_families(
        FakeUnitFamily(
            units={
                "node-a": {"uid": "node-a", "label": "One"},
                "node-b": {"uid": "node-b", "label": "Two"},
            }
        ),
        FakeFileFamily(
            file_plans=(
                project_file("write-up/intro.tex", "one\n"),
                project_file("user-notes/today.md", "notes\n"),
            )
        ),
        FakeDirectoryFamily(
            directory_plans=(
                record_directory(
                    ".openphysics/record/code/77ab.2_R1",
                    {"solver.py": "print(1)\n", "notes/why.md": "because\n"},
                ),
            )
        ),
    )
    return publish(a_context(workspace))


@pytest.fixture()
def builds(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The checkpoint of every build `materialize` runs, in order."""
    real = materialize_module._build
    seen: list[str] = []

    def counting(build: Any, origin: Any, checkpoint: Any, origin_id: str, source: Any) -> bool:
        seen.append(checkpoint.checkpoint_id)
        return real(build, origin, checkpoint, origin_id, source)

    monkeypatch.setattr(materialize_module, "_build", counting)
    return seen


def file_object(origin: OriginStore, checkpoint_id: str, path: str) -> str:
    """The object of the checkpoint's file row at ``path``."""
    ((name,),) = checkpoint_lab.rows(
        origin, checkpoint_id, f"SELECT object_hash FROM checkpoint_files WHERE path = '{path}'"
    )
    return str(name)


def test_a_materialization_lives_under_the_cache_path(
    workspace: OpenPhysicsStore, origin_store: OriginStore
) -> None:
    origin_id = origin_store.identity().origin_id
    checkpoint_id = "a" * 64
    source = origin_store.checkpoint_source_key(checkpoint_id)
    generation = object_hash(canonical_json(source))[:16]
    assert materialization_root(workspace.paths, origin_id, checkpoint_id, source_key=source) == (
        workspace.paths.openphysics_dir
        / "sharing"
        / "cache"
        / origin_id
        / f"{checkpoint_id}.{generation}"
    )


def test_materialization_paths_are_its_database_and_config_in_its_directory(
    tmp_path: Path,
) -> None:
    paths = materialization_paths(tmp_path / "one")
    assert paths.root == tmp_path / "one"
    assert paths.openphysics_dir == tmp_path / "one"
    assert paths.db_path == tmp_path / "one" / "materialized.db"
    assert paths.config_path == tmp_path / "one" / "config.json"


def test_a_materialization_holds_its_database_its_config_and_its_state(
    workspace: OpenPhysicsStore, origin_store: OriginStore, a_checkpoint: str
) -> None:
    """The checkpoint's database copied, and no file of the checkpoint's: those
    are read from the origin's objects (sharing.md § Reading a checkpoint)."""
    materialization = materialize(origin_store, a_checkpoint, workspace.paths)

    root = Path(materialization.root)
    assert materialization.checkpoint.checkpoint_id == a_checkpoint
    assert materialization.database_modified is False
    assert materialization.origin is origin_store
    assert sorted(entry.name for entry in root.iterdir()) == [
        "config.json",
        "materialized.db",
        "state.json",
    ]
    assert not list(root.parent.glob("*.install.lock"))
    connection = sqlite3.connect(materialization.db_path)
    try:
        paths = [row[0] for row in connection.execute("SELECT path FROM checkpoint_files ORDER BY path")]
        members = [
            row[0]
            for row in connection.execute(
                "SELECT path FROM checkpoint_directory_members ORDER BY path"
            )
        ]
    finally:
        connection.close()
    assert paths == ["user-notes/today.md", "write-up/intro.tex"]
    assert members == ["", "notes/why.md", "solver.py"]


def test_state_json_records_the_two_versions_and_the_identities(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
) -> None:
    materialization = materialize(origin_store, a_checkpoint, workspace.paths)
    state = json.loads(
        (Path(materialization.root) / "state.json").read_text(encoding="utf-8")
    )
    assert state == {
        "sharing_format_version": SHARING_FORMAT_VERSION,
        "reader_rules": READER_RULES,
        "schema_version": SCHEMA_VERSION,
        "origin": origin_store.identity().origin_id,
        "checkpoint": a_checkpoint,
        "source_key": state["source_key"],
        "database_modified": False,
        "completed_at": state["completed_at"],
        "last_used_at": state["last_used_at"],
    }
    assert state["completed_at"].endswith("Z")


def test_a_finished_materialization_is_reused_and_stamped(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    builds: list[str],
) -> None:
    first = materialize(origin_store, a_checkpoint, workspace.paths)
    marker = Path(first.root) / "marker"
    marker.write_text("left in the cache\n", encoding="utf-8")
    state_path = Path(first.root) / "state.json"
    json_before = json.loads(state_path.read_text(encoding="utf-8"))
    state_path.write_text(
        json.dumps(dict(json_before, last_used_at="2000-01-01T00:00:00Z")),
        encoding="utf-8",
    )

    materialize(origin_store, a_checkpoint, workspace.paths)

    assert marker.read_text(encoding="utf-8") == "left in the cache\n"
    assert len(builds) == 1
    after = json.loads(state_path.read_text(encoding="utf-8"))
    assert after["last_used_at"] != "2000-01-01T00:00:00Z"
    assert after["completed_at"] == json_before["completed_at"]


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda state: state.pop("completed_at"), id="never-finished"),
        pytest.param(
            lambda state: state.update(schema_version=SCHEMA_VERSION + 1),
            id="another-schema-version",
        ),
        pytest.param(
            lambda state: state.update(sharing_format_version=99),
            id="another-format-version",
        ),
        pytest.param(lambda state: state.update(checkpoint="x" * 64), id="another-checkpoint"),
    ],
)
def test_a_materialization_that_does_not_match_is_rebuilt(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    builds: list[str],
    mutate: Any,
) -> None:
    first = materialize(origin_store, a_checkpoint, workspace.paths)
    state_path = Path(first.root) / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    mutate(state)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    marker = Path(first.root) / "marker"
    marker.write_text("left in the cache\n", encoding="utf-8")

    materialize(origin_store, a_checkpoint, workspace.paths)

    assert not marker.exists()
    assert len(builds) == 2


def test_a_materialization_whose_database_is_gone_is_rebuilt(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    builds: list[str],
) -> None:
    first = materialize(origin_store, a_checkpoint, workspace.paths)
    Path(first.db_path).unlink()

    materialize(origin_store, a_checkpoint, workspace.paths)
    assert Path(first.db_path).is_file()
    assert len(builds) == 2


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda state: state.pop("reader_rules"), id="no-number"),
        pytest.param(lambda state: state.update(reader_rules=None), id="null"),
        pytest.param(
            lambda state: state.update(reader_rules=READER_RULES + 1), id="another-number"
        ),
        pytest.param(
            lambda state: state.update(reader_rules=READER_RULES - 1), id="an-earlier-number"
        ),
    ],
)
def test_a_materialization_built_under_other_reader_rules_is_rebuilt(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    builds: list[str],
    mutate: Any,
) -> None:
    """`state.json` records the number of the rules the checkpoint was read
    under; one naming another number, or none, is not reused, and the build
    that replaces it records this build's."""
    first = materialize(origin_store, a_checkpoint, workspace.paths)
    state_path = Path(first.root) / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    mutate(state)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    marker = Path(first.root) / "marker"
    marker.write_text("left in the cache\n", encoding="utf-8")

    again = materialize(origin_store, a_checkpoint, workspace.paths)

    assert not marker.exists()
    assert len(builds) == 2
    rebuilt = json.loads((Path(again.root) / "state.json").read_text(encoding="utf-8"))
    assert rebuilt["reader_rules"] == READER_RULES


def test_a_materialization_made_under_earlier_rules_is_built_again_and_its_checkpoint_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A checkpoint holding a record directory outside the record roots, which
    an earlier build's rules took: the materialization it made, its
    `state.json` carrying no number, is not reused. The handle's listing keeps
    the `complete` it recorded, and the read builds the materialization again
    under this build's rules, which refuse the checkpoint."""
    from install_lab import Share
    from openphysics.sharing.families import record_directory as record_directory_family

    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    node(theirs, "X", "x0", goal(theirs, "G"))
    write(theirs, "write-up/a.tex", "A\n")
    published = share.push(theirs)

    def outside(conn: Any) -> None:
        conn.execute(
            "INSERT INTO checkpoint_directory_members (family, unit_id, path, object_hash) "
            "VALUES ('record_directory', '.claude', '', NULL)"
        )

    checkpoint_id = checkpoint_lab.rewrite(share.origin, published, mutate=outside)
    ours = share.workspace("ours")
    handle = OriginStore(share.origin.root)
    with monkeypatch.context() as earlier:
        earlier.setattr(record_directory_family, "check_root", lambda unit_id: None)
        made = materialize(handle, checkpoint_id, ours.paths)
    state_path = Path(made.root) / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    del state["reader_rules"]
    state_path.write_text(json.dumps(state), encoding="utf-8")

    from openphysics.sharing.discovery import classify_checkpoint

    assert classify_checkpoint(handle, checkpoint_id).state == "complete"
    with pytest.raises(CheckpointInvalidError, match="is not a directory under a record root"):
        materialize(handle, checkpoint_id, ours.paths)


_AT = "2026-09-27T10:00:00Z"

#: What a checkpoint leaves empty, written into its database, and the sentence
#: the check of it answers.
_LEFT_EMPTY = {
    "a-table-row": (
        lambda conn: conn.execute(
            "INSERT INTO version_transitions (backend_version, changed, recorded_at) "
            f"VALUES ('0.1.18', 'initial', '{_AT}')"
        ),
        "the database holds a row in version_transitions, which a checkpoint leaves empty",
    ),
    "a-column": (
        lambda conn: conn.execute("UPDATE change_log SET turn_id = 'turn-1'"),
        "the database holds a value in change_log.turn_id, which a checkpoint leaves empty",
    ),
    "a-transcript-status": (
        lambda conn: conn.execute(
            "INSERT INTO project_state_values (key, value_json, source, updated_at) "
            "VALUES ('wizard.onboarded_transcripts', ?, 'wizard', ?)",
            (json.dumps([{"import_id": "imp-1111111111111111", "status": "failed"}]), _AT),
        ),
        "the database's wizard.onboarded_transcripts holds a row whose status is not imported",
    ),
    "an-install-marker": (
        lambda conn: conn.execute(
            "INSERT INTO sharing_install_state (marker_id, operation, origin_id, "
            "checkpoint_id, phase, holder_token, staging_dir, journal_path, started_at, "
            "updated_at) VALUES ('default', 'pull', 'origin-00000000000000aa', ?, "
            f"'committing', 'token', '/staging', '/staging/journal.jsonl', '{_AT}', '{_AT}')",
            ("a" * 64,),
        ),
        "the database holds a row in sharing_install_state, which a checkpoint leaves empty",
    ),
}


@pytest.mark.parametrize("case", sorted(_LEFT_EMPTY))
def test_a_checkpoint_recorded_complete_that_holds_what_stays_empty_is_refused_by_the_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """A checkpoint an earlier build recorded `complete`, its classification
    made without the check of what a checkpoint leaves empty: the handle's
    listing keeps the `complete`, and the read's own check refuses it, in its
    words, an install marker refused rather than waited on."""
    from install_lab import Share
    from openphysics.sharing import database
    from openphysics.sharing.discovery import classify_checkpoint

    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    node(theirs, "X", "x0", goal(theirs, "G"))
    published = share.push(theirs)
    mutate, sentence = _LEFT_EMPTY[case]
    checkpoint_id = checkpoint_lab.rewrite(share.origin, published, mutate=mutate)
    ours = share.workspace("ours")
    handle = OriginStore(share.origin.root)
    with monkeypatch.context() as earlier:
        earlier.setattr(database, "not_left_empty", lambda path: None)
        assert classify_checkpoint(handle, checkpoint_id).state == "complete"

    assert classify_checkpoint(handle, checkpoint_id).state == "complete"
    started = time.monotonic()
    with pytest.raises(CheckpointInvalidError) as refused:
        materialize(handle, checkpoint_id, ours.paths)
    assert time.monotonic() - started < 10
    assert str(refused.value) == f"checkpoint {checkpoint_id} is invalid: {sentence}"


def test_a_reused_materialization_keeps_its_number_and_is_reused_again(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    builds: list[str],
) -> None:
    """The stamp a reuse writes keeps the number of the rules the build was
    read under, so the next use reuses the materialization too."""
    first = materialize(origin_store, a_checkpoint, workspace.paths)
    state_path = Path(first.root) / "state.json"
    built = json.loads(state_path.read_text(encoding="utf-8"))

    materialize(origin_store, a_checkpoint, workspace.paths)
    materialize(origin_store, a_checkpoint, workspace.paths)

    assert len(builds) == 1
    stamped = json.loads(state_path.read_text(encoding="utf-8"))
    assert (stamped["reader_rules"], stamped["completed_at"]) == (
        READER_RULES, built["completed_at"],
    )


# --- arrival gating -------------------------------------------------------


def test_an_arriving_checkpoint_is_refused(
    workspace: OpenPhysicsStore, origin_store: OriginStore, a_checkpoint: str
) -> None:
    origin_store.object_path(
        file_object(origin_store, a_checkpoint, "write-up/intro.tex")
    ).unlink()

    with pytest.raises(CheckpointIncompleteError):
        materialize(origin_store, a_checkpoint, workspace.paths)


def test_a_checkpoint_whose_database_is_absent_is_refused(
    workspace: OpenPhysicsStore, origin_store: OriginStore, a_checkpoint: str
) -> None:
    origin_store.database_path(a_checkpoint).unlink()

    with pytest.raises(CheckpointIncompleteError):
        materialize(origin_store, a_checkpoint, workspace.paths)


def test_an_invalid_checkpoint_is_refused(
    workspace: OpenPhysicsStore, origin_store: OriginStore, a_checkpoint: str
) -> None:
    path = origin_store.checkpoint_path(a_checkpoint)
    path.write_bytes(path.read_bytes() + b" ")

    with pytest.raises(CheckpointInvalidError):
        materialize(origin_store, a_checkpoint, workspace.paths)


def test_an_unsupported_checkpoint_is_refused(
    workspace: OpenPhysicsStore, origin_store: OriginStore, a_checkpoint: str
) -> None:
    payload = checkpoint_lab.payload(origin_store.read_checkpoint(a_checkpoint).manifest)
    payload["format_version"] = 99
    checkpoint_id = checkpoint_lab.put(
        origin_store,
        raw=canonical_json(payload),
        database=origin_store.database_path(a_checkpoint).read_bytes(),
    )

    with pytest.raises(CheckpointUnsupportedError):
        materialize(origin_store, checkpoint_id, workspace.paths)


def test_a_row_its_family_refuses_makes_the_checkpoint_invalid(
    workspace: OpenPhysicsStore, origin_store: OriginStore, register_families: Any
) -> None:
    """Step 4 reads every row through its family's reader and checks it against
    the family's field list: a guidance entry whose content is bytes, which its
    column's affinity keeps, is one no family reads (sharing.md § Reading a
    checkpoint)."""
    register_families(guidance_entry.FAMILY)
    checkpoint_id = checkpoint_lab.put_database(
        origin_store,
        checkpoint_lab.guidance_entry(content=b"\x00\xff"),
        origin=origin_store.identity().origin_id,
    )

    with pytest.raises(CheckpointInvalidError, match="content"):
        materialize(origin_store, checkpoint_id, workspace.paths)


# --- the build and its placement ------------------------------------------


def _cache(workspace: OpenPhysicsStore, origin_store: OriginStore) -> Path:
    return (
        workspace.paths.openphysics_dir
        / "sharing"
        / "cache"
        / origin_store.identity().origin_id
    )


def _held(cache: Path) -> list[str]:
    """What a cache directory holds besides the lock its settings writes take."""
    return sorted(entry.name for entry in cache.iterdir() if entry.name != ".config.lock")


def test_a_failed_build_leaves_neither_its_build_nor_the_checkpoints_directory(
    workspace: OpenPhysicsStore, origin_store: OriginStore, register_families: Any
) -> None:
    register_families(guidance_entry.FAMILY)
    checkpoint_id = checkpoint_lab.put_database(
        origin_store,
        checkpoint_lab.guidance_entry(content=b"\x00"),
        origin=origin_store.identity().origin_id,
    )

    with pytest.raises(CheckpointInvalidError):
        materialize(origin_store, checkpoint_id, workspace.paths)

    assert _held(_cache(workspace, origin_store)) == []


def test_a_build_that_finds_a_peers_finished_build_at_the_rename_keeps_it(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A peer that finishes first holds the directory; the later build yields.

    The peer is a second `materialize` run while the first is between its build
    and its rename, which is where a second process's build lands in the race.
    """
    real_build = materialize_module._build
    peer: dict[str, Any] = {}
    built: list[str] = []

    def build_then_let_a_peer_finish(*args: Any) -> bool:
        modified = real_build(*args)
        built.append("build")
        if not peer:
            peer["started"] = True
            peer["materialization"] = materialize(
                origin_store, a_checkpoint, workspace.paths
            )
            marker = Path(peer["materialization"].root) / "peer.txt"
            marker.write_text("the peer's build\n", encoding="utf-8")
        return modified

    monkeypatch.setattr(materialize_module, "_build", build_then_let_a_peer_finish)

    materialization = materialize(origin_store, a_checkpoint, workspace.paths)

    assert materialization.root == peer["materialization"].root
    root = Path(materialization.root)
    assert (root / "peer.txt").read_text(encoding="utf-8") == "the peer's build\n"
    assert Path(materialization.db_path).is_file()
    assert len(built) == 2
    assert _held(_cache(workspace, origin_store)) == [
        Path(materialization.root).name
    ]


def test_a_build_renews_its_lease_as_it_reads(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renewed: list[str] = []
    real_utime = os.utime

    def recording_utime(path: Any, *args: Any, **kwargs: Any) -> None:
        renewed.append(Path(path).name)
        real_utime(path, *args, **kwargs)

    monkeypatch.setattr(materialize_module, "_LEASE_RENEW_SECONDS", 0)
    monkeypatch.setattr(materialize_module.os, "utime", recording_utime)

    materialize(origin_store, a_checkpoint, workspace.paths)

    assert renewed
    assert {name.rsplit("-", 1)[0] for name in renewed} == {f".build-{a_checkpoint}"}


def test_reusing_a_materialization_replaces_its_state_whole(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
) -> None:
    first = materialize(origin_store, a_checkpoint, workspace.paths)
    materialize(origin_store, a_checkpoint, workspace.paths)

    assert sorted(entry.name for entry in Path(first.root).iterdir()) == [
        "config.json",
        "materialized.db",
        "state.json",
    ]


def test_eviction_keeps_the_most_recently_used(
    workspace: OpenPhysicsStore, origin_store: OriginStore
) -> None:
    origin_id = origin_store.identity().origin_id
    cache = workspace.paths.openphysics_dir / "sharing" / "cache" / origin_id
    for index in range(5):
        checkpoint_id = f"{index:064x}"
        root = cache / checkpoint_id
        root.mkdir(parents=True)
        (root / "state.json").write_text(
            json.dumps(
                {
                    "sharing_format_version": SHARING_FORMAT_VERSION,
                    "schema_version": SCHEMA_VERSION,
                    "origin": origin_id,
                    "checkpoint": checkpoint_id,
                    "completed_at": f"2026-09-2{index}T00:00:00Z",
                    "last_used_at": f"2026-09-2{index}T00:00:00Z",
                }
            ),
            encoding="utf-8",
        )
        _age(root, materialize_module._LEASE_SECONDS + 60)

    evict_materializations(workspace.paths, origin_id, keep=2)

    assert sorted(entry.name for entry in cache.iterdir()) == [
        f"{3:064x}",
        f"{4:064x}",
    ]


# --- a build or a reader past its lease ------------------------------------


def _lab_checkpoint(tmp_path: Path, *, files: int = 40) -> tuple[Lab, Any, str]:
    """A real checkpoint of ten nodes and ``files`` write-up files."""
    lab = Lab(tmp_path / "lab")
    source = lab.project("source")
    target = goal(source, "Goal")
    for index in range(10):
        node(source, f"N{index}", f"content {index}", target)
    for index in range(files):
        write(source, f"write-up/part{index}.tex", f"body {index}\n")
    return lab, source, lab.publish(source)


def _read_whole(root: Path) -> dict[str, Any]:
    database = root / "materialized.db"
    nodes = files = None
    if database.is_file():
        connection = sqlite3.connect(database)
        try:
            nodes = connection.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
            files = connection.execute(
                "SELECT COUNT(*) FROM checkpoint_files WHERE path LIKE '%.tex'"
            ).fetchone()[0]
        finally:
            connection.close()
    return {"db": database.is_file(), "nodes": nodes, "files": files}


def _evict_the_build_at(
    monkeypatch: pytest.MonkeyPatch,
    cache: Path,
    origin_id: str,
    paths: Any,
    *,
    hold_number: int,
    recreate: bool = False,
) -> None:
    """At one of the build's holds, its lease lapses and another process evicts it.

    The machine slept past the lease; on waking another process's eviction
    takes the build directory. With ``recreate``, a write that followed brought
    the directory's path back, as a parent-creating write would.
    """
    real = materialize_module._Build.hold
    calls = {"count": 0}

    def stalled(self: Any) -> None:
        calls["count"] += 1
        if calls["count"] == hold_number:
            build = next(entry for entry in cache.iterdir() if entry.name.startswith(".build-"))
            _age(build, materialize_module._LEASE_SECONDS + 5)
            evict_materializations(paths, origin_id)
            assert not build.exists()
            if recreate:
                build.mkdir()
        real(self)

    monkeypatch.setattr(materialize_module._Build, "hold", stalled)


@pytest.mark.parametrize(
    "hold_number",
    [1, 2, 3, 4, 5],
    ids=["before-copy", "after-copy", "after-checks", "before-settings", "rows"],
)
@pytest.mark.parametrize("recreate", [False, True], ids=["gone", "brought-back"])
def test_a_build_evicted_past_its_lease_fails_and_places_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recreate: bool, hold_number: int
) -> None:
    lab, _, checkpoint_id = _lab_checkpoint(tmp_path)
    workspace = lab.project("workspace")
    origin_id = lab.origin.identity().origin_id
    cache = workspace.paths.openphysics_dir / "sharing" / "cache" / origin_id
    cache.mkdir(parents=True)
    _evict_the_build_at(
        monkeypatch, cache, origin_id, workspace.paths, hold_number=hold_number, recreate=recreate
    )

    with pytest.raises(MaterializationEvictedError):
        materialize(lab.origin, checkpoint_id, workspace.paths)

    assert _held(cache) == []
    monkeypatch.undo()
    again = materialize(lab.origin, checkpoint_id, workspace.paths)
    assert _read_whole(Path(again.root)) == {"db": True, "nodes": 10, "files": 40}


def test_a_lease_renews_on_the_clock_its_lapse_is_measured_by(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A machine that slept: the wall clock moved, the monotonic clock did not."""
    directory = tmp_path / "held"
    directory.mkdir()
    lease = materialize_module._Lease(directory)
    _age(directory, materialize_module._LEASE_SECONDS + 5)
    woke = time.time() + materialize_module._LEASE_RENEW_SECONDS + 1
    monkeypatch.setattr(materialize_module.time, "time", lambda: woke)

    lease.renew()

    assert directory.stat().st_mtime > woke - materialize_module._LEASE_SECONDS


def test_a_finished_materialization_in_use_is_not_evicted(
    workspace: OpenPhysicsStore, origin_store: OriginStore
) -> None:
    cache = _cache(workspace, origin_store)
    in_use = _finished_directory(cache, f"{8:064x}", "2026-09-21T00:00:00Z", in_use=True)
    _finished_directory(cache, f"{9:064x}", "2026-09-22T00:00:00Z")

    evict_materializations(workspace.paths, origin_store.identity().origin_id, keep=0)

    assert [entry.name for entry in cache.iterdir()] == [in_use.name]


def test_a_reader_renews_the_lease_of_the_materialization_it_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab, _, checkpoint_id = _lab_checkpoint(tmp_path, files=2)
    workspace = lab.project("workspace")
    materialization = materialize(lab.origin, checkpoint_id, workspace.paths)
    root = Path(materialization.root)
    store = materialization_store(root)
    _age(root, materialize_module._LEASE_SECONDS + 5)
    renewed: list[Path] = []
    real_utime = os.utime

    def recording_utime(path: Any, *args: Any, **kwargs: Any) -> None:
        renewed.append(Path(path))
        real_utime(path, *args, **kwargs)

    monkeypatch.setattr(materialize_module, "_LEASE_RENEW_SECONDS", 0)
    monkeypatch.setattr(materialize_module.os, "utime", recording_utime)

    assert len(store.list_nodes()) == 10
    evict_materializations(workspace.paths, lab.origin.identity().origin_id, keep=0)

    assert root in renewed
    assert root.is_dir()


def test_a_reader_whose_materialization_was_evicted_gets_a_named_error(
    tmp_path: Path,
) -> None:
    lab, _, checkpoint_id = _lab_checkpoint(tmp_path, files=2)
    workspace = lab.project("workspace")
    materialization = materialize(lab.origin, checkpoint_id, workspace.paths)
    store = materialization_store(Path(materialization.root))
    shutil.rmtree(materialization.root)

    with pytest.raises(MaterializationEvictedError):
        store.list_nodes()
    with pytest.raises(MaterializationEvictedError):
        store.dependency_states(["A goal"])


def test_a_diff_keeps_its_materialization_while_other_builds_evict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Eight other checkpoints materialized while a Diff reads one of them."""
    lab, source, checkpoint_id = _lab_checkpoint(tmp_path, files=4)
    workspace = lab.clone(source, "workspace")
    others = []
    for index in range(8):
        write(source, f"write-up/extra{index}.tex", "x\n")
        others.append(lab.publish(source))
    materialization = materialize(lab.origin, checkpoint_id, workspace.paths)
    right = comparable_checkpoint(materialization, materialization.checkpoint.manifest.scope)
    left = lab.workspace(workspace)

    from openphysics.sharing import families

    nodes = families.FAMILY_REGISTRY["node"]
    real_unit_ids = nodes.unit_ids
    fired: list[bool] = []

    def unit_ids_while_others_build(context: Any) -> Any:
        if not fired and str(context.paths.root).startswith(materialization.root):
            fired.append(True)
            for other in others:
                materialize(lab.origin, other, workspace.paths)
        return real_unit_ids(context)

    monkeypatch.setattr(nodes, "unit_ids", unit_ids_while_others_build)

    result = diff_states(left, right)

    assert fired
    assert Path(materialization.root).is_dir()
    research = result.families["research_file"]
    assert (research.added, research.removed, research.changed) == ((), (), ())


def test_a_reader_never_finds_state_json_torn(tmp_path: Path) -> None:
    """`state.json` is replaced whole while a reader keeps reading it."""
    root = tmp_path / "materialization"
    root.mkdir()
    padding = "x" * 200_000
    materialize_module._write_state(root, {"completed_at": "a", "padding": padding})
    done = threading.Event()
    torn: list[str] = []

    def read() -> None:
        while not done.is_set():
            try:
                json.loads((root / "state.json").read_text(encoding="utf-8"))
            except ValueError as exc:
                torn.append(str(exc))

    reader = threading.Thread(target=read)
    reader.start()
    try:
        for index in range(300):
            materialize_module._write_state(
                root, {"completed_at": "a", "last_used_at": str(index), "padding": padding}
            )
    finally:
        done.set()
        reader.join()

    assert torn == []


def _finished_directory(
    cache: Path, cache_name: str, last_used_at: str, *, in_use: bool = False
) -> Path:
    """A finished materialization, last used long ago unless ``in_use``."""
    root = cache / cache_name
    root.mkdir(parents=True)
    (root / "state.json").write_text(
        json.dumps({"completed_at": last_used_at, "last_used_at": last_used_at}),
        encoding="utf-8",
    )
    if not in_use:
        _age(root, materialize_module._LEASE_SECONDS + 60)
    return root


def _age(directory: Path, seconds: float) -> None:
    moment = time.time() - seconds
    os.utime(directory, (moment, moment))


@pytest.mark.parametrize("oldest_in_use", [False, True], ids=["expired", "leased"])
def test_eviction_counts_actual_generations_and_retains_the_newest_after_its_lease_lapses(
    workspace: OpenPhysicsStore, origin_store: OriginStore, oldest_in_use: bool
) -> None:
    origin_id = origin_store.identity().origin_id
    cache = _cache(workspace, origin_store)
    roots = []
    for index in range(3):
        root = materialization_root(
            workspace.paths, origin_id, "a" * 64, source_key=("generation", index)
        )
        roots.append(_finished_directory(
            cache, root.name, f"2026-09-2{index}T00:00:00Z",
            in_use=oldest_in_use and index == 0,
        ))

    evict_materializations(workspace.paths, origin_id, keep=1)

    expected = {roots[-1].name}
    if oldest_in_use:
        expected.add(roots[0].name)
    assert set(_held(cache)) == expected


@pytest.mark.parametrize("keep", [1, 2])
def test_eviction_counts_full_hash_generation_names_for_cleanup(
    workspace: OpenPhysicsStore, origin_store: OriginStore, keep: int
) -> None:
    origin_id = origin_store.identity().origin_id
    cache = _cache(workspace, origin_store)
    checkpoint_id = "b" * 64
    source_key = ("generation", 1)
    full_hash = object_hash(canonical_json(source_key))
    older = _finished_directory(
        cache, f"{checkpoint_id}.{full_hash}", "2026-09-20T00:00:00Z"
    )
    current = materialization_root(
        workspace.paths, origin_id, checkpoint_id, source_key=source_key
    )
    _finished_directory(cache, current.name, "2026-09-21T00:00:00Z")

    evict_materializations(workspace.paths, origin_id, keep=keep)

    expected = {current.name} if keep == 1 else {older.name, current.name}
    assert set(_held(cache)) == expected


def test_eviction_leaves_a_build_whose_lease_holds_and_removes_an_abandoned_one(
    workspace: OpenPhysicsStore, origin_store: OriginStore
) -> None:
    cache = _cache(workspace, origin_store)
    _finished_directory(cache, f"{1:064x}", "2026-09-21T00:00:00Z")
    _finished_directory(cache, f"{2:064x}", "2026-09-22T00:00:00Z")
    working = cache / f".build-{3:064x}-{'a' * 16}"
    working.mkdir()
    (working / "materialized.db").write_bytes(b"")
    abandoned = cache / f".build-{4:064x}-{'b' * 16}"
    abandoned.mkdir()
    _age(abandoned, materialize_module._LEASE_SECONDS + 60)

    evict_materializations(workspace.paths, origin_store.identity().origin_id, keep=1)

    assert sorted(entry.name for entry in cache.iterdir()) == sorted(
        [f"{2:064x}", working.name]
    )


def test_eviction_removes_an_unfinished_checkpoint_directory_only_once_its_lease_lapses(
    workspace: OpenPhysicsStore, origin_store: OriginStore
) -> None:
    cache = _cache(workspace, origin_store)
    fresh = cache / f"{5:064x}"
    fresh.mkdir(parents=True)
    stale = cache / f"{6:064x}"
    stale.mkdir()
    (stale / "state.json").write_text(json.dumps({"last_used_at": "x"}), encoding="utf-8")
    _age(stale, materialize_module._LEASE_SECONDS + 60)

    evict_materializations(workspace.paths, origin_store.identity().origin_id, keep=0)

    assert [entry.name for entry in cache.iterdir()] == [fresh.name]


def test_eviction_moves_a_materialization_aside_before_deleting_it(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = _cache(workspace, origin_store)
    _finished_directory(cache, f"{7:064x}", "2026-09-21T00:00:00Z")
    leftover = cache / f".evict-{'c' * 16}"
    leftover.mkdir()
    deleted: list[str] = []
    real_rmtree = materialize_module.shutil.rmtree

    def recording_rmtree(path: Any, *args: Any, **kwargs: Any) -> None:
        deleted.append(Path(path).name)
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(materialize_module.shutil, "rmtree", recording_rmtree)

    evict_materializations(workspace.paths, origin_store.identity().origin_id, keep=0)

    assert list(cache.iterdir()) == []
    assert deleted and all(name.startswith(".evict-") for name in deleted)


def test_eviction_of_an_origin_with_no_cache_is_a_no_op(
    workspace: OpenPhysicsStore, origin_store: OriginStore
) -> None:
    evict_materializations(workspace.paths, origin_store.identity().origin_id)


def test_building_a_ninth_materialization_evicts_the_least_recently_used(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
) -> None:
    origin_id = origin_store.identity().origin_id
    cache = workspace.paths.openphysics_dir / "sharing" / "cache" / origin_id
    for index in range(8):
        checkpoint_id = f"{index:064x}"
        root = cache / checkpoint_id
        root.mkdir(parents=True)
        (root / "state.json").write_text(
            json.dumps(
                {
                    "completed_at": f"2026-09-0{index + 1}T00:00:00Z",
                    "last_used_at": f"2026-09-0{index + 1}T00:00:00Z",
                }
            ),
            encoding="utf-8",
        )
        _age(root, materialize_module._LEASE_SECONDS + 60)

    materialization = materialize(origin_store, a_checkpoint, workspace.paths)

    remaining = _held(cache)
    assert len(remaining) == 8
    assert Path(materialization.root).name in remaining
    assert f"{0:064x}" not in remaining
    assert Path(materialization.db_path).is_file()


@pytest.mark.parametrize(
    "member", ["../escape.txt", "..\\escape.txt", "/etc/passwd", "a/../../out.txt"]
)
def test_a_directory_member_that_leaves_its_root_is_invalid(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    member: str,
) -> None:
    checkpoint_id = checkpoint_lab.rewrite(
        origin_store,
        a_checkpoint,
        mutate=lambda conn: conn.execute(
            "UPDATE checkpoint_directory_members SET path = ? WHERE path = 'solver.py'",
            (member,),
        ),
    )

    with pytest.raises(CheckpointInvalidError):
        materialize(origin_store, checkpoint_id, workspace.paths)


def test_the_settings_families_land_in_the_materializations_own_config(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    register_families: Any,
    publish: Any,
) -> None:
    register_families(
        FakeUnitFamily(
            units={
                "project": {"research_question": "why", "conventions": "SI units"}
            },
            name="research_context",
            APPLY=None,
        ),
        FakeUnitFamily(
            units={"project": {"workflow": {"full_auto": True}}},
            name="operational_preferences",
            category="optional",
            APPLY=None,
        ),
    )
    checkpoint_id = publish(a_context(workspace, "preferences"))

    materialization = materialize(origin_store, checkpoint_id, workspace.paths)

    config = materialization_paths(Path(materialization.root)).load_config()
    assert config["research_question"] == "why"
    assert config["conventions"] == "SI units"
    assert config["workflow"]["full_auto"] is True


def test_a_settings_family_outside_the_scope_writes_no_leaves(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    register_families: Any,
    publish: Any,
) -> None:
    register_families(
        FakeUnitFamily(
            units={"project": {"workflow": {"full_auto": True}}},
            name="operational_preferences",
            category="optional",
            APPLY=None,
        )
    )
    checkpoint_id = publish(a_context(workspace))

    materialization = materialize(origin_store, checkpoint_id, workspace.paths)

    assert "operational_preferences" not in materialization.checkpoint.manifest.settings
    config = materialization_paths(Path(materialization.root)).load_config()
    assert config["workflow"]["full_auto"] is False


# --- a local failure while a checkpoint is materialized ---------------------


#: The names SQLite gives the result codes these tests inject.
_CODE_NAMES = {
    sqlite3.SQLITE_CANTOPEN: "SQLITE_CANTOPEN",
    sqlite3.SQLITE_IOERR_READ: "SQLITE_IOERR_READ",
    sqlite3.SQLITE_CORRUPT: "SQLITE_CORRUPT",
}


def _coded(code: int, message: str) -> sqlite3.OperationalError:
    """An error as SQLite raises it, carrying its result code and its name."""
    error = sqlite3.OperationalError(message)
    error.sqlite_errorcode = code  # type: ignore[attr-defined]
    error.sqlite_errorname = _CODE_NAMES[code]  # type: ignore[attr-defined]
    return error


def _local(checkpoint_id: str) -> str:
    """How a materialization that failed locally begins its refusal."""
    return f"checkpoint {checkpoint_id} could not be read on this machine: "


def _in(workspace: OpenPhysicsStore, origin_store: OriginStore) -> str:
    """How it ends: the origin's cache directory, where the copy is made."""
    return f" (local copy in {_cache(workspace, origin_store)})"


def _build_connect_fails(monkeypatch: pytest.MonkeyPatch, at: int) -> list[str]:
    """SQLite's connect to the build's own copy fails once, at the ``at``-th
    connect to it, with `SQLITE_CANTOPEN`: the first is `not_well_formed`'s,
    the second `not_converted`'s, the third `not_left_empty`'s."""
    real = sqlite3.connect
    calls: list[str] = []

    def connect(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        if materialize_module.BUILD_PREFIX in os.fspath(database):
            calls.append(os.fspath(database))
            if len(calls) == at:
                raise _coded(sqlite3.SQLITE_CANTOPEN, "unable to open database file")
        return real(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    return calls


@pytest.mark.parametrize("at", [1, 3], ids=["not_well_formed", "not_left_empty"])
def test_a_build_whose_copy_cannot_be_opened_is_refused_as_still_arriving(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
    at: int,
) -> None:
    """The build's copy that SQLite cannot open is the machine's failure, not
    a checkpoint that is not well-formed; a later call with the cause gone
    materializes it."""
    from openphysics.sharing.discovery import classify_checkpoint

    assert classify_checkpoint(origin_store, a_checkpoint).state == "complete"
    with monkeypatch.context() as patch:
        calls = _build_connect_fails(patch, at)
        with pytest.raises(CheckpointIncompleteError) as refused:
            materialize(origin_store, a_checkpoint, workspace.paths)
    assert len(calls) == at
    assert str(refused.value) == (
        f"{_local(a_checkpoint)}unable to open database file (SQLITE_CANTOPEN)"
        f"{_in(workspace, origin_store)}"
    )

    assert Path(materialize(origin_store, a_checkpoint, workspace.paths).db_path).is_file()


class _FailingAt:
    """A connection whose ``at``-th statement raises ``error``, as SQLite
    raises one met in the middle of a read; every other statement is the
    connection's own."""

    def __init__(self, connection: sqlite3.Connection, at: int, error: Exception) -> None:
        self._connection = connection
        self._left = at
        self._error = error

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        self._left -= 1
        if self._left == 0:
            raise self._error
        return self._connection.execute(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


def test_a_build_whose_read_of_what_stays_empty_fails_locally_is_refused_as_still_arriving(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`not_left_empty`'s first read of the build's copy, after its connection
    opened, meeting an I/O error of the machine's: the build is refused as
    still arriving, not as a checkpoint that is invalid; a later call with the
    cause gone materializes it."""
    real = sqlite3.connect
    opened: list[str] = []

    def connect(database: Any, *args: Any, **kwargs: Any) -> Any:
        connection = real(database, *args, **kwargs)
        if materialize_module.BUILD_PREFIX in os.fspath(database):
            opened.append(os.fspath(database))
            if len(opened) == 3:
                # `not_left_empty`'s: its first read follows `query_only`.
                return _FailingAt(
                    connection, 2, _coded(sqlite3.SQLITE_IOERR_READ, "disk I/O error")
                )
        return connection

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", connect)
        with pytest.raises(CheckpointIncompleteError) as refused:
            materialize(origin_store, a_checkpoint, workspace.paths)
    assert len(opened) == 3
    assert str(refused.value) == (
        f"{_local(a_checkpoint)}disk I/O error (SQLITE_IOERR_READ){_in(workspace, origin_store)}"
    )

    assert Path(materialize(origin_store, a_checkpoint, workspace.paths).db_path).is_file()


def test_a_build_whose_settings_write_fails_is_refused_as_still_arriving(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import errno

    from openphysics.sharing import database

    def full(self: Any, update: Any) -> Any:
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(database.DatabaseDirectoryPaths, "update_config", full)
        with pytest.raises(CheckpointIncompleteError) as refused:
            materialize(origin_store, a_checkpoint, workspace.paths)
    assert str(refused.value) == (
        f"{_local(a_checkpoint)}[Errno 28] No space left on device{_in(workspace, origin_store)}"
    )
    assert [
        entry.name
        for entry in _cache(workspace, origin_store).iterdir()
        if entry.name.startswith(materialize_module.BUILD_PREFIX)
    ] == []

    assert Path(materialize(origin_store, a_checkpoint, workspace.paths).db_path).is_file()


def test_a_family_reader_over_the_build_failing_locally_is_refused_as_still_arriving(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A unit family's reader over the build's store failing for a reason of
    the machine's is let through step 4's row check and refused as still
    arriving; another code, or none, is a row its family does not carry."""
    from openphysics.sharing import families

    (unit_family,) = [
        family
        for family in families.FAMILY_REGISTRY.values()
        if family.shape == "unit" and family.name not in families.SETTINGS_FAMILIES
    ]
    failures = [
        (_coded(sqlite3.SQLITE_IOERR_READ, "disk I/O error"), CheckpointIncompleteError),
        (_coded(sqlite3.SQLITE_CORRUPT, "database disk image is malformed"), CheckpointInvalidError),
        (sqlite3.OperationalError("Could not decode to UTF-8 column 'uid'"), CheckpointInvalidError),
    ]
    for failure, refusal in failures:

        def failing(context: Any, failure: Exception = failure) -> Any:
            raise failure

        with monkeypatch.context() as patch:
            patch.setattr(unit_family, "unit_ids", failing)
            with pytest.raises(refusal) as refused:
                materialize(origin_store, a_checkpoint, workspace.paths)
        if refusal is CheckpointIncompleteError:
            assert str(refused.value) == (
                f"{_local(a_checkpoint)}disk I/O error (SQLITE_IOERR_READ)"
                f"{_in(workspace, origin_store)}"
            )

    assert Path(materialize(origin_store, a_checkpoint, workspace.paths).db_path).is_file()


def test_a_build_whose_rows_read_fails_locally_is_refused_naming_the_origins_cache(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The build's read of its file and member rows failing for a reason of the
    machine's is refused as the build's other local failures are, naming the
    origin's cache directory; a later call with the cause gone materializes
    it."""
    from openphysics.sharing import database
    from openphysics.sharing.discovery import classify_checkpoint

    assert classify_checkpoint(origin_store, a_checkpoint).state == "complete"

    def failing(_conn: Any) -> Any:
        raise _coded(sqlite3.SQLITE_IOERR_READ, "disk I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(database, "checkpoint_file_rows", failing)
        with pytest.raises(CheckpointIncompleteError) as refused:
            materialize(origin_store, a_checkpoint, workspace.paths)
    assert str(refused.value) == (
        f"{_local(a_checkpoint)}disk I/O error (SQLITE_IOERR_READ){_in(workspace, origin_store)}"
    )

    assert Path(materialize(origin_store, a_checkpoint, workspace.paths).db_path).is_file()


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="a directory's mode binds only an unprivileged user on POSIX",
)
def test_a_reuse_whose_stamp_cannot_be_written_is_refused_and_the_checkpoint_stays_complete(
    workspace: OpenPhysicsStore, origin_store: OriginStore, a_checkpoint: str
) -> None:
    from openphysics.sharing.discovery import classify_checkpoint

    root = Path(materialize(origin_store, a_checkpoint, workspace.paths).root)
    root.chmod(0o500)
    try:
        with pytest.raises(CheckpointIncompleteError) as refused:
            materialize(origin_store, a_checkpoint, workspace.paths)
    finally:
        root.chmod(0o700)
    assert str(refused.value).startswith(_local(a_checkpoint))
    assert "Permission denied" in str(refused.value)
    assert classify_checkpoint(origin_store, a_checkpoint).state == "complete"

    assert materialize(origin_store, a_checkpoint, workspace.paths).root == str(root)


def test_an_eviction_that_fails_after_the_build_is_placed_returns_the_materialization(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing(*args: Any, **kwargs: Any) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(materialize_module, "evict_materializations", failing)

    materialization = materialize(origin_store, a_checkpoint, workspace.paths)

    assert Path(materialization.db_path).is_file()
    assert (Path(materialization.root) / "state.json").is_file()


def _root(workspace: OpenPhysicsStore, origin_store: OriginStore, checkpoint_id: str) -> Path:
    """Where the checkpoint's materialization is placed."""
    return materialization_root(
        workspace.paths,
        origin_store.identity().origin_id,
        checkpoint_id,
        source_key=origin_store.checkpoint_source_key(checkpoint_id),
    )


def _renames_failing(
    monkeypatch: pytest.MonkeyPatch, failure: OSError, *, prefix: str
) -> None:
    """Each rename of a directory whose name starts with ``prefix`` fails with
    ``failure``; every other rename is the system's."""
    real = os.rename

    def rename(source: Any, destination: Any, *args: Any, **kwargs: Any) -> None:
        if Path(source).name.startswith(prefix) or Path(destination).name.startswith(prefix):
            raise failure
        real(source, destination, *args, **kwargs)

    monkeypatch.setattr(materialize_module.os, "rename", rename)


@pytest.mark.parametrize(
    "failure",
    [
        OSError(errno.ENOSPC, "No space left on device"),
        PermissionError(errno.EACCES, "Permission denied"),
    ],
    ids=["no space", "permission"],
)
def test_a_placing_whose_rename_fails_with_nothing_at_the_root_is_refused_as_still_arriving(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
    failure: OSError,
) -> None:
    """The finished build's rename failing where nothing stands at the
    checkpoint's directory, so nothing holds it open, is a local failure of
    the placing; the build is removed, and a later call with the cause gone
    materializes the checkpoint."""
    with monkeypatch.context() as patch:
        _renames_failing(patch, failure, prefix=materialize_module.BUILD_PREFIX)
        with pytest.raises(CheckpointIncompleteError) as refused:
            materialize(origin_store, a_checkpoint, workspace.paths)
    assert str(refused.value) == (
        f"{_local(a_checkpoint)}{failure}{_in(workspace, origin_store)}"
    )
    assert _held(_cache(workspace, origin_store)) == []

    assert Path(materialize(origin_store, a_checkpoint, workspace.paths).db_path).is_file()


def test_a_placing_over_a_directory_the_platform_will_not_move_is_a_conflict(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A directory at the checkpoint's place that is no finished
    materialization, and that the platform refuses to move aside, as it
    refuses a directory another process holds open: the build is refused
    with `ConflictError` after its attempts, and the directory stays."""
    root = _root(workspace, origin_store, a_checkpoint)
    root.mkdir(parents=True)
    (root / "held.txt").write_text("open elsewhere\n", encoding="utf-8")
    with monkeypatch.context() as patch:
        _renames_failing(
            patch, OSError(errno.EBUSY, "Device or resource busy"),
            prefix=materialize_module.EVICT_PREFIX,
        )
        with pytest.raises(ConflictError, match="which another process holds open"):
            materialize(origin_store, a_checkpoint, workspace.paths)
    assert (root / "held.txt").is_file()


def test_a_reuse_whose_stamp_fails_leaves_no_staged_state_in_the_materialization(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = Path(materialize(origin_store, a_checkpoint, workspace.paths).root)
    real = os.replace

    def replace(source: Any, destination: Any, *args: Any, **kwargs: Any) -> None:
        if Path(destination) == root / "state.json":
            raise OSError(errno.ENOSPC, "No space left on device")
        real(source, destination, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(materialize_module.os, "replace", replace)
        with pytest.raises(CheckpointIncompleteError):
            materialize(origin_store, a_checkpoint, workspace.paths)
    assert sorted(entry.name for entry in root.iterdir()) == [
        "config.json",
        "materialized.db",
        "state.json",
    ]


def test_a_build_whose_directory_cannot_be_made_is_refused_as_still_arriving(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = Path.mkdir

    def mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.name.startswith(materialize_module.BUILD_PREFIX):
            raise OSError(errno.ENOSPC, "No space left on device")
        real(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "mkdir", mkdir)
        with pytest.raises(CheckpointIncompleteError) as refused:
            materialize(origin_store, a_checkpoint, workspace.paths)
    assert str(refused.value) == (
        f"{_local(a_checkpoint)}[Errno 28] No space left on device{_in(workspace, origin_store)}"
    )

    assert Path(materialize(origin_store, a_checkpoint, workspace.paths).db_path).is_file()


def test_a_build_whose_state_cannot_be_written_is_refused_as_still_arriving(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The build's `state.json`, its last write, failing for want of space:
    nothing is placed and no build is left behind."""
    real = os.replace

    def replace(source: Any, destination: Any, *args: Any, **kwargs: Any) -> None:
        target = Path(destination)
        if target.name == "state.json" and target.parent.name.startswith(
            materialize_module.BUILD_PREFIX
        ):
            raise OSError(errno.ENOSPC, "No space left on device")
        real(source, destination, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(materialize_module.os, "replace", replace)
        with pytest.raises(CheckpointIncompleteError) as refused:
            materialize(origin_store, a_checkpoint, workspace.paths)
    assert str(refused.value) == (
        f"{_local(a_checkpoint)}[Errno 28] No space left on device{_in(workspace, origin_store)}"
    )
    assert _held(_cache(workspace, origin_store)) == []

    assert Path(materialize(origin_store, a_checkpoint, workspace.paths).db_path).is_file()


def test_a_database_unreadable_after_the_classification_refuses_as_an_unreadable_origin_file(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The checkpoint classified `complete`, its database then refusing the
    build's read: `OriginFileUnreadableError` naming the file and the system's
    reason, an origin file that cannot be read, and no local failure."""
    from openphysics.errors import OriginUnavailableError
    from openphysics.sharing import origin as origin_module
    from openphysics.sharing.discovery import classify_checkpoint
    from openphysics.sharing.origin import OriginFileUnreadableError

    assert classify_checkpoint(origin_store, a_checkpoint).state == "complete"
    path = origin_store.database_path(a_checkpoint)
    real = origin_module.open_regular

    def open_regular(target: Any) -> Any:
        if Path(target) == path:
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return real(target)

    with monkeypatch.context() as patch:
        patch.setattr(origin_module, "open_regular", open_regular)
        with pytest.raises(OriginUnavailableError) as refused:
            materialize(origin_store, a_checkpoint, workspace.paths)
    assert isinstance(refused.value, OriginFileUnreadableError)
    assert not isinstance(refused.value, CheckpointIncompleteError)
    assert str(refused.value) == f"{path}: Permission denied"


def test_a_settled_wrong_digest_object_makes_materialize_report_invalid(
    workspace: OpenPhysicsStore,
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openphysics.sharing import discovery
    from openphysics.sharing.discovery import _ARRIVAL_SETTLE_SECONDS

    corrupt = file_object(origin_store, a_checkpoint, "write-up/intro.tex")
    origin_store.object_path(corrupt).write_bytes(b"still transferring")
    clock = {"seconds": 0}
    monkeypatch.setattr(
        discovery,
        "utc_now",
        lambda: f"2026-09-27T10:00:{clock['seconds']:02d}Z",
    )

    # A first look cannot tell a corrupt object from one still in transfer.
    with pytest.raises(CheckpointIncompleteError):
        materialize(origin_store, a_checkpoint, workspace.paths)

    clock["seconds"] = _ARRIVAL_SETTLE_SECONDS + 1
    with pytest.raises(CheckpointInvalidError):
        materialize(origin_store, a_checkpoint, workspace.paths)
