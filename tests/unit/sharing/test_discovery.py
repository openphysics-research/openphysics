"""Discovery: the origin scan and the four arrival states."""

from __future__ import annotations

import errno
import hashlib
import json
import lzma
import os
import shutil
import sqlite3
import sys
import tempfile
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from openphysics.common import utc_seconds_ago
from openphysics.sharing import discovery
from openphysics.sharing import origin as origin_module
from openphysics.errors import NotFoundError
from openphysics.sharing.canonical import canonical_json, object_hash
from openphysics.sharing.discovery import (
    _ARRIVAL_SETTLE_SECONDS,
    classify_checkpoint,
    scan_origin,
)
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.types import Arrival, CaptureContext, ObjectSignature
from openphysics.store import OpenPhysicsStore

import checkpoint_lab
from fake_families import FakeDirectoryFamily, FakeFileFamily, FakeUnitFamily
from read_spies import counting_reads, named_pipe, opened_under, returns_within


@pytest.fixture()
def a_checkpoint(
    workspace: OpenPhysicsStore,
    register_families: Any,
    project_file: Any,
    record_directory: Any,
    publish: Any,
) -> str:
    """One complete checkpoint carrying a unit, a file and a record directory."""
    register_families(
        FakeUnitFamily(units={"node-a": {"uid": "node-a", "label": "One"}}),
        FakeFileFamily(file_plans=(project_file("write-up/intro.tex", "one\n"),)),
        FakeDirectoryFamily(
            directory_plans=(
                record_directory(
                    ".openphysics/record/code/77ab.2_R1", {"solver.py": "print(1)\n"}
                ),
            )
        ),
    )
    return publish(
        CaptureContext(store=workspace, paths=workspace.paths, scope=())
    )


def object_hashes(origin: OriginStore, checkpoint_id: str) -> list[str]:
    """Every file object the checkpoint's database names."""
    return sorted(
        str(row[0])
        for row in checkpoint_lab.rows(
            origin,
            checkpoint_id,
            "SELECT object_hash FROM checkpoint_files UNION SELECT object_hash "
            "FROM checkpoint_directory_members WHERE object_hash IS NOT NULL",
        )
    )


def file_hash(origin: OriginStore, checkpoint_id: str) -> str:
    """The object of the checkpoint's one file row."""
    ((name,),) = checkpoint_lab.rows(origin, checkpoint_id, "SELECT object_hash FROM checkpoint_files")
    return str(name)


def member_hash(origin: OriginStore, checkpoint_id: str) -> str:
    """The object of the record directory's one member."""
    ((name,),) = checkpoint_lab.rows(
        origin,
        checkpoint_id,
        "SELECT object_hash FROM checkpoint_directory_members WHERE path != ''",
    )
    return str(name)


def database_hash(origin: OriginStore, checkpoint_id: str) -> str:
    return origin.read_checkpoint(checkpoint_id).manifest.database.hash


def rewrite_manifest(origin: OriginStore, checkpoint_id: str, payload: Any) -> str:
    """Store ``payload`` under the id its own bytes hash to, beside a copy of
    ``checkpoint_id``'s database."""
    return checkpoint_lab.put(
        origin,
        raw=canonical_json(payload),
        database=origin.database_path(checkpoint_id).read_bytes(),
    )


def manifest_payload(origin: OriginStore, checkpoint_id: str) -> dict[str, Any]:
    return checkpoint_lab.payload(origin.read_checkpoint(checkpoint_id).manifest)


# --- the four states ------------------------------------------------------


def test_a_checkpoint_whose_objects_all_verify_is_complete(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    arrival = classify_checkpoint(origin_store, a_checkpoint)
    assert arrival.state == "complete"
    assert arrival.missing_objects == ()
    assert arrival.unverified == ()
    assert arrival.observed_at.endswith("Z")


def test_a_checkpoint_missing_an_object_is_arriving(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    absent = object_hashes(origin_store, a_checkpoint)[0]
    origin_store.object_path(absent).unlink()

    arrival = classify_checkpoint(origin_store, a_checkpoint)
    assert arrival.state == "arriving"
    assert arrival.missing_objects == (absent,)
    assert "not yet available" in arrival.detail


def test_an_object_that_cannot_be_read_is_an_availability_condition(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    unreadable = object_hashes(origin_store, a_checkpoint)[0]
    path = origin_store.object_path(unreadable)
    path.unlink()
    path.mkdir()

    for _ in range(2):
        arrival = classify_checkpoint(
            origin_store,
            a_checkpoint,
            previous=Arrival(
                checkpoint_id=a_checkpoint,
                state="arriving",
                missing_objects=(unreadable,),
                observed_at=utc_seconds_ago(_ARRIVAL_SETTLE_SECONDS * 2),
            ),
        )
        assert arrival.state == "arriving"
        assert arrival.missing_objects == (unreadable,)


def test_a_record_directorys_unarrived_member_keeps_the_checkpoint_arriving(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    member = member_hash(origin_store, a_checkpoint)
    origin_store.object_path(member).unlink()

    arrival = classify_checkpoint(origin_store, a_checkpoint)
    assert arrival.state == "arriving"
    assert arrival.missing_objects == (member,)


def test_a_directory_member_without_its_root_row_is_invalid(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    rootless = checkpoint_lab.rewrite(
        origin_store,
        a_checkpoint,
        mutate=lambda conn: conn.execute(
            "DELETE FROM checkpoint_directory_members WHERE path = ''"
        ),
    )

    arrival = classify_checkpoint(origin_store, rootless)
    assert arrival.state == "invalid"
    assert "has members and no root row" in arrival.detail


def test_a_checkpoint_whose_database_is_absent_is_arriving(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    origin_store.database_path(a_checkpoint).unlink()

    arrival = classify_checkpoint(origin_store, a_checkpoint)
    assert arrival.state == "arriving"
    assert arrival.missing_objects == (database_hash(origin_store, a_checkpoint),)
    assert "the database is not yet available" in arrival.detail


def test_a_manifest_whose_bytes_do_not_hash_to_its_name_is_invalid(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    path = origin_store.checkpoint_path(a_checkpoint)
    path.write_bytes(path.read_bytes() + b" ")

    arrival = classify_checkpoint(origin_store, a_checkpoint)
    assert arrival.state == "invalid"
    assert "does not hash to its name" in arrival.detail


def test_a_manifest_that_does_not_parse_is_invalid(origin_store: OriginStore) -> None:
    checkpoint_id = checkpoint_lab.put(origin_store, raw=b"{not json")

    assert classify_checkpoint(origin_store, checkpoint_id).state == "invalid"


def test_a_manifest_missing_a_required_key_is_invalid(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    payload = manifest_payload(origin_store, a_checkpoint)
    payload.pop("collaborator_name")

    assert (
        classify_checkpoint(
            origin_store, rewrite_manifest(origin_store, a_checkpoint, payload)
        ).state
        == "invalid"
    )


def test_a_format_version_above_this_builds_is_unsupported(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    payload = manifest_payload(origin_store, a_checkpoint)
    payload["format_version"] = 99

    arrival = classify_checkpoint(
        origin_store, rewrite_manifest(origin_store, a_checkpoint, payload)
    )
    assert arrival.state == "unsupported"
    assert "newer than this build" in arrival.detail


def test_a_family_this_build_does_not_know_is_unsupported(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    """A row of the database naming a family this build does not know."""
    sketchbook = checkpoint_lab.rewrite(
        origin_store,
        a_checkpoint,
        mutate=lambda conn: conn.execute(
            "UPDATE checkpoint_files SET family = 'sketchbook'"
        ),
    )

    arrival = classify_checkpoint(origin_store, sketchbook)
    assert arrival.state == "unsupported"
    assert "unknown family" in arrival.detail


def test_an_anchor_kind_this_build_does_not_know_is_unsupported(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    """A file row of the database whose anchor names a kind this build does not
    know (sharing.md § The database)."""
    sketchbook = checkpoint_lab.rewrite(
        origin_store,
        a_checkpoint,
        mutate=lambda conn: conn.execute(
            "UPDATE checkpoint_files SET anchor = ?", ('{"kind":"sketchbook"}',)
        ),
    )

    arrival = classify_checkpoint(origin_store, sketchbook)
    assert arrival.state == "unsupported"
    assert "unknown file anchor kind" in arrival.detail


# --- the settle rule ------------------------------------------------------


def corrupt_one_object(origin: OriginStore, checkpoint_id: str) -> str:
    name = object_hashes(origin, checkpoint_id)[0]
    origin.object_path(name).write_bytes(b"still transferring")
    return name


def _at(seconds: int) -> str:
    """A timestamp ``seconds`` after a fixed instant, in `utc_now`'s form."""
    moment = datetime(2026, 9, 27, 10, 0, 0, tzinfo=UTC) + timedelta(seconds=seconds)
    return moment.isoformat().replace("+00:00", "Z")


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


def test_a_wrong_digest_keeps_the_checkpoint_arriving_on_the_first_pass(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    name = corrupt_one_object(origin_store, a_checkpoint)

    arrival = classify_checkpoint(OriginStore(origin_store.root), a_checkpoint)
    assert arrival.state == "arriving"
    assert [signature.object_hash for signature in arrival.unverified] == [name]
    assert "still changing" in arrival.detail
    # The window opens at the pass that first saw this signature.
    assert arrival.unverified[0].first_seen_at == arrival.observed_at


def test_a_wrong_digest_settles_once_its_signature_has_held_for_the_interval(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    fresh = OriginStore(origin_store.root)
    name = corrupt_one_object(origin_store, a_checkpoint)
    first = classify_checkpoint(fresh, a_checkpoint)
    assert first.state == "arriving"

    settled = classify_checkpoint(
        fresh,
        a_checkpoint,
        previous=_aged(first, _ARRIVAL_SETTLE_SECONDS + 1),
    )
    assert settled.state == "invalid"
    assert name in settled.detail


def test_a_wrong_digest_that_moved_since_the_last_pass_starts_the_window_again(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    fresh = OriginStore(origin_store.root)
    name = corrupt_one_object(origin_store, a_checkpoint)
    moved = Arrival(
        checkpoint_id=a_checkpoint,
        state="arriving",
        unverified=(
            ObjectSignature(
                object_hash=name,
                size=1,
                mtime_ns=1,
                first_seen_at=utc_seconds_ago(_ARRIVAL_SETTLE_SECONDS * 10),
            ),
        ),
        observed_at=utc_seconds_ago(_ARRIVAL_SETTLE_SECONDS * 10),
    )

    arrival = classify_checkpoint(fresh, a_checkpoint, previous=moved)
    assert arrival.state == "arriving"
    assert arrival.unverified[0].first_seen_at == arrival.observed_at


def test_a_wrong_digest_does_not_settle_before_the_interval(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    fresh = OriginStore(origin_store.root)
    corrupt_one_object(origin_store, a_checkpoint)
    first = classify_checkpoint(fresh, a_checkpoint)

    just_short = classify_checkpoint(
        fresh, a_checkpoint, previous=_aged(first, _ARRIVAL_SETTLE_SECONDS - 1)
    )
    assert just_short.state == "arriving"


def test_a_ten_second_cadence_reaches_invalid_at_thirty_seconds(
    origin_store: OriginStore, a_checkpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window is measured from the first pass that saw the signature.

    A watcher polling faster than the settle interval still settles, at the
    first pass at or after it — which is what a folder watcher's poll interval
    will plausibly be.
    """
    corrupt_one_object(origin_store, a_checkpoint)
    fresh = OriginStore(origin_store.root)
    clock = {"seconds": 0}
    monkeypatch.setattr(
        discovery, "utc_now", lambda: _at(clock["seconds"])
    )

    states = []
    previous = None
    for pass_number in range(6):
        clock["seconds"] = pass_number * 10
        previous = classify_checkpoint(fresh, a_checkpoint, previous=previous)
        states.append(previous.state)

    assert states == ["arriving"] * 3 + ["invalid"] * 3


def test_a_handle_carries_its_last_classification_to_a_caller_with_no_previous(
    origin_store: OriginStore, a_checkpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What lets `materialize`, whose signature takes no prior pass, see a settle."""
    corrupt_one_object(origin_store, a_checkpoint)
    fresh = OriginStore(origin_store.root)
    clock = {"seconds": 0}
    monkeypatch.setattr(discovery, "utc_now", lambda: _at(clock["seconds"]))

    assert classify_checkpoint(fresh, a_checkpoint).state == "arriving"
    clock["seconds"] = _ARRIVAL_SETTLE_SECONDS + 1
    assert classify_checkpoint(fresh, a_checkpoint).state == "invalid"
    # A handle that never watched has nothing to go on and waits.
    assert classify_checkpoint(OriginStore(origin_store.root), a_checkpoint).state == (
        "arriving"
    )


def test_a_checkpoint_once_complete_stays_complete(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    complete = classify_checkpoint(origin_store, a_checkpoint)
    assert complete.state == "complete"
    for name in object_hashes(origin_store, a_checkpoint):
        origin_store.object_path(name).unlink()

    assert (
        classify_checkpoint(origin_store, a_checkpoint, previous=complete).state
        == "complete"
    )


def test_an_object_whose_signature_is_unchanged_is_not_rehashed(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    name = object_hashes(origin_store, a_checkpoint)[0]
    path = origin_store.object_path(name)
    before = path.stat()
    assert origin_store.verify_object(name)

    path.write_bytes(b"x" * before.st_size)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

    assert origin_store.verify_object(name) is True
    assert OriginStore(origin_store.root).verify_object(name) is False


# --- the scan -------------------------------------------------------------


def test_scan_origin_classifies_every_checkpoint_it_lists(
    origin_store: OriginStore,
    a_checkpoint: str,
    workspace: OpenPhysicsStore,
    project_file: Any,
    publish: Any,
) -> None:
    project_file("write-up/intro.tex", "two\n")
    second = publish(CaptureContext(store=workspace, paths=workspace.paths, scope=()))
    assert second != a_checkpoint

    arrivals = scan_origin(origin_store)
    assert set(arrivals) == {a_checkpoint, second}
    assert {arrival.state for arrival in arrivals.values()} == {"complete"}


def test_scan_origin_carries_the_previous_pass_forward(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    first = scan_origin(origin_store)
    for name in object_hashes(origin_store, a_checkpoint):
        origin_store.object_path(name).unlink()

    assert scan_origin(origin_store, previous=first)[a_checkpoint].state == "complete"
    assert scan_origin(OriginStore(origin_store.root))[a_checkpoint].state == "arriving"


def test_a_pass_checks_each_object_once_whatever_number_of_checkpoints_name_it(
    origin_store: OriginStore, a_checkpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = checkpoint_lab.rewrite(
        origin_store,
        a_checkpoint,
        manifest=lambda manifest: replace(manifest, created_at="2026-01-01T00:00:00Z"),
    )
    handle = OriginStore(origin_store.root)
    checked: list[str] = []
    check = handle.check_object
    monkeypatch.setattr(
        handle, "check_object", lambda name: checked.append(name) or check(name)
    )

    arrivals = scan_origin(handle)

    assert {name: arrival.state for name, arrival in arrivals.items()} == {
        a_checkpoint: "complete",
        other: "complete",
    }
    assert sorted(checked) == object_hashes(origin_store, a_checkpoint)


def test_what_a_pass_found_of_an_object_does_not_outlive_the_pass(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    absent = object_hashes(origin_store, a_checkpoint)[0]
    path = origin_store.object_path(absent)
    held = path.read_bytes()
    path.unlink()
    handle = OriginStore(origin_store.root)
    first = scan_origin(handle)
    assert first[a_checkpoint].missing_objects == (absent,)

    path.write_bytes(held)
    assert scan_origin(handle, previous=first)[a_checkpoint].state == "complete"


def test_classifying_a_checkpoint_that_is_not_there_is_not_found(
    origin_store: OriginStore,
) -> None:
    with pytest.raises(NotFoundError):
        classify_checkpoint(origin_store, "a" * 64)


def test_a_directory_member_whose_path_leaves_its_root_is_invalid(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    escaping = checkpoint_lab.rewrite(
        origin_store,
        a_checkpoint,
        mutate=lambda conn: conn.execute(
            "UPDATE checkpoint_directory_members SET path = '../escape.py' WHERE path != ''"
        ),
    )

    arrival = classify_checkpoint(origin_store, escaping)
    assert arrival.state == "invalid"
    assert "is not writable text inside its root" in arrival.detail


def test_one_malformed_manifest_leaves_the_rest_of_the_origin_listable(
    origin_store: OriginStore,
    a_checkpoint: str,
    workspace: OpenPhysicsStore,
    publish: Any,
) -> None:
    """A checkpoint nothing can parse is one `invalid` row, not a failed pass."""
    payload = manifest_payload(origin_store, a_checkpoint)
    payload["provenance"] = [
        {
            "source": "f" * 64,
            "kind": "units",
            "scope": [],
            "units": [
                {
                    "family": "goal",
                    "id": "target-1",
                    "disposition": "retained",
                    "removals": [{"family": "node", "id": None, "decision": "deleted"}],
                }
            ],
        }
    ]
    malformed = rewrite_manifest(origin_store, a_checkpoint, payload)

    arrivals = scan_origin(OriginStore(origin_store.root))

    assert set(arrivals) == {a_checkpoint, malformed}
    assert arrivals[malformed].state == "invalid"
    assert arrivals[a_checkpoint].state == "complete"


# --- the persisted verified-object record -------------------------------------


def test_a_new_handle_classifies_from_the_record_an_earlier_one_persisted(
    origin_store: OriginStore, a_checkpoint: str, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The records let a new process's first classification stat the database
    and its file objects: the verified-object record answers for each file, and
    the checkpoint's file beside it names the objects the database names, so
    neither the database nor an object is opened."""
    record = tmp_path / "cache" / "verified-objects.jsonl"
    first = OriginStore(origin_store.root, verified=record)
    assert classify_checkpoint(first, a_checkpoint).state == "complete"
    assert record.is_file()

    opened = opened_under(monkeypatch, origin_store.root / "objects")
    database = counting_reads(monkeypatch, origin_store.database_path(a_checkpoint))
    later = OriginStore(origin_store.root, verified=record)
    assert classify_checkpoint(later, a_checkpoint).state == "complete"
    assert opened == []
    assert database.opens == 0


def test_a_checkpoints_objects_are_recorded_as_raw_digests_in_a_file_of_its_own(
    origin_store: OriginStore, a_checkpoint: str, tmp_path
) -> None:
    """`<checkpoint-id>.objects`: a versioned JSON folder/source header, then
    the raw digest of each object it names (sharing.md § Materialization cache and
    staging)."""
    record = tmp_path / "cache" / "verified-objects.jsonl"
    assert classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint).state == "complete"

    held = (tmp_path / "cache" / f"{a_checkpoint}.objects").read_bytes()
    stat = origin_store.database_path(a_checkpoint).stat()
    folder = hashlib.sha256(str(origin_store.root.absolute()).encode("utf-8")).hexdigest()
    header, separator, body = held.partition(b"\n")
    assert separator
    assert json.loads(header) == {
        "version": 2,
        "folder": folder,
        "signature": [database_hash(origin_store, a_checkpoint), *origin_module.file_key(stat, origin_store.database_path(a_checkpoint))],
    }
    assert sorted(body[at : at + 32].hex() for at in range(0, len(body), 32)) == (
        object_hashes(origin_store, a_checkpoint)
    )


def test_a_new_handle_reads_the_record_of_the_checkpoint_it_classifies_alone(
    origin_store: OriginStore, a_checkpoint: str, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = checkpoint_lab.rewrite(
        origin_store,
        a_checkpoint,
        manifest=lambda manifest: replace(manifest, created_at="2026-01-01T00:00:00Z"),
    )
    record = tmp_path / "cache" / "verified-objects.jsonl"
    first = OriginStore(origin_store.root, verified=record)
    assert {arrival.state for arrival in scan_origin(first).values()} == {"complete"}

    opened = opened_under(monkeypatch, tmp_path / "cache")
    later = OriginStore(origin_store.root, verified=record)
    assert classify_checkpoint(later, a_checkpoint).state == "complete"
    assert f"{a_checkpoint}.objects" in opened
    assert f"{other}.objects" not in opened


def test_a_database_whose_signature_moved_is_read_again_in_a_new_process(
    origin_store: OriginStore, a_checkpoint: str, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A recorded database's objects answer only while its file has the
    signature they were recorded under: a database rewritten in place is read
    and verified again, and its record then answers for its new signature."""
    record = tmp_path / "cache" / "verified-objects.jsonl"
    assert classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint).state == "complete"
    path = origin_store.database_path(a_checkpoint)
    body, kept = path.read_bytes(), path.stat()
    path.write_bytes(body)
    os.utime(path, ns=(kept.st_atime_ns, kept.st_mtime_ns + 1_000_000))

    reads = counting_reads(monkeypatch, path)
    later = OriginStore(origin_store.root, verified=record)
    assert classify_checkpoint(later, a_checkpoint).state == "complete"
    assert reads.opens == 1 and reads.total == len(body)

    assert classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint).state == "complete"
    assert reads.opens == 1


@pytest.mark.parametrize(
    "damage",
    [
        lambda held: held[:-1],
        lambda held: held[:40],
        lambda held: b"",
        lambda held: bytes(32) + held[32:],
        lambda held: held[:32] + bytes(32) + held[64:],
    ],
    ids=["cut-short", "header-cut-short", "empty", "another-folder", "another-database"],
)
def test_a_record_of_a_database_that_does_not_parse_or_match_answers_nothing(
    origin_store: OriginStore,
    a_checkpoint: str,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    damage: Any,
) -> None:
    record = tmp_path / "cache" / "verified-objects.jsonl"
    assert classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint).state == "complete"
    objects = tmp_path / "cache" / f"{a_checkpoint}.objects"
    objects.write_bytes(damage(objects.read_bytes()))

    reads = counting_reads(monkeypatch, origin_store.database_path(a_checkpoint))
    assert classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint).state == "complete"
    assert reads.opens == 1


def test_starting_the_record_again_removes_the_objects_another_folder_recorded(
    origin_store: OriginStore, a_checkpoint: str, tmp_path
) -> None:
    """The verified-object record starts again when a handle bound to another
    folder writes to it, and the database-object files naming the folder it
    held go with it."""
    other = checkpoint_lab.rewrite(
        origin_store,
        a_checkpoint,
        manifest=lambda manifest: replace(manifest, created_at="2026-01-01T00:00:00Z"),
    )
    record = tmp_path / "cache" / "verified-objects.jsonl"
    assert {
        arrival.state
        for arrival in scan_origin(OriginStore(origin_store.root, verified=record)).values()
    } == {"complete"}
    ours, theirs = (tmp_path / "cache" / f"{name}.objects" for name in (a_checkpoint, other))
    assert ours.is_file() and theirs.is_file()

    elsewhere = tmp_path / "elsewhere"
    shutil.copytree(origin_store.root, elsewhere)
    moved = OriginStore(elsewhere, verified=record)
    assert classify_checkpoint(moved, a_checkpoint).state == "complete"

    assert json.loads(record.read_text(encoding="utf-8").splitlines()[0]) == {
        "folder": str(elsewhere.absolute())
    }
    assert not theirs.exists()
    folder = hashlib.sha256(str(elsewhere.absolute()).encode("utf-8")).hexdigest()
    assert json.loads(ours.read_bytes().partition(b"\n")[0])["folder"] == folder


def test_starting_the_record_again_removes_the_observations_another_folder_recorded(
    origin_store: OriginStore, a_checkpoint: str, tmp_path, clock: dict[str, int]
) -> None:
    """An observation of a database that does not verify names its folder, and
    goes with the record when a handle bound to another folder starts it again,
    though that handle never classifies its checkpoint."""
    other = checkpoint_lab.rewrite(
        origin_store,
        a_checkpoint,
        manifest=lambda manifest: replace(manifest, created_at="2026-01-01T00:00:00Z"),
    )
    _recompressed(origin_store, other)
    record = tmp_path / "cache" / "verified-objects.jsonl"
    states = scan_origin(OriginStore(origin_store.root, verified=record))
    assert {name: arrival.state for name, arrival in states.items()} == {
        a_checkpoint: "complete",
        other: "arriving",
    }
    observed = record.parent / f"{other}.unverified"
    assert observed.is_file()

    elsewhere = tmp_path / "elsewhere"
    shutil.copytree(origin_store.root, elsewhere)
    assert classify_checkpoint(OriginStore(elsewhere, verified=record), a_checkpoint).state == (
        "complete"
    )

    assert json.loads(record.read_text(encoding="utf-8").splitlines()[0]) == {
        "folder": str(elsewhere.absolute())
    }
    assert not observed.exists()


def test_a_recorded_object_whose_signature_moved_is_rehashed(
    origin_store: OriginStore, a_checkpoint: str, tmp_path
) -> None:
    record = tmp_path / "cache" / "verified-objects.jsonl"
    assert classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint).state == "complete"
    name = object_hashes(origin_store, a_checkpoint)[0]
    path = origin_store.object_path(name)
    size = path.stat().st_size
    path.write_bytes(b"x" * size)

    assert OriginStore(origin_store.root, verified=record).verify_object(name) is False


def test_a_record_of_another_folder_or_a_line_that_does_not_parse_answers_nothing(
    origin_store: OriginStore, a_checkpoint: str, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "cache" / "verified-objects.jsonl"
    assert classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint).state == "complete"
    lines = record.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0]) == {"folder": str(origin_store.root.absolute())}
    name = object_hashes(origin_store, a_checkpoint)[0]

    record.write_text("\n".join([lines[0], "not json", "[1, 2]", *lines[1:]]) + "\n", encoding="utf-8")
    opened = opened_under(monkeypatch, origin_store.root / "objects")
    assert OriginStore(origin_store.root, verified=record).verify_object(name) is True
    assert opened == []

    record.write_text("\n".join([json.dumps({"folder": "/elsewhere"}), *lines[1:]]) + "\n", encoding="utf-8")
    elsewhere = OriginStore(origin_store.root, verified=record)
    assert elsewhere.verify_object(name) is True
    assert opened == [name]
    elsewhere.flush_verified()
    assert json.loads(record.read_text(encoding="utf-8").splitlines()[0]) == {
        "folder": str(origin_store.root.absolute())
    }


def test_open_origin_persists_under_the_workspaces_cache_for_the_origin(
    workspace: OpenPhysicsStore, origin_store: OriginStore, a_checkpoint: str
) -> None:
    from openphysics.sharing import bookkeeping

    identity = origin_store.identity()
    bookkeeping.attach_origin(workspace, identity, origin_store.root)
    handle = bookkeeping.open_origin(workspace, identity.origin_id)
    assert classify_checkpoint(handle, a_checkpoint).state == "complete"

    record = (
        workspace.paths.openphysics_dir / "sharing" / "cache" / identity.origin_id
        / bookkeeping.VERIFIED_RECORD_NAME
    )
    names = {json.loads(line)[0] for line in record.read_text(encoding="utf-8").splitlines()[1:]}
    assert set(object_hashes(origin_store, a_checkpoint)) <= names
    assert database_hash(origin_store, a_checkpoint) in names


# --- the fleet review's hostile inputs (F5) ---------------------------------


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("?", "x\x00.txt"),
        ("CAST(x'eda080782e747874' AS TEXT)", None),
        ("CAST(x'ff782e747874' AS TEXT)", None),
    ],
    ids=["nul", "encoded-surrogate", "not-utf8"],
)
def test_a_directory_member_whose_path_is_not_writable_text_is_invalid(
    origin_store: OriginStore, a_checkpoint: str, path: str, text: str | None
) -> None:
    """A member path is a stored path: UTF-8 text holding no U+0000. One that is
    not makes the checkpoint `invalid` rather than `complete` (library-016)."""
    def mutate(conn: sqlite3.Connection) -> None:
        conn.execute(
            f"UPDATE checkpoint_directory_members SET path = {path} WHERE path != ''",
            () if text is None else (text,),
        )

    hostile = checkpoint_lab.rewrite(origin_store, a_checkpoint, mutate=mutate)

    arrival = classify_checkpoint(origin_store, hostile)
    assert arrival.state == "invalid"
    assert "not well-formed" in arrival.detail


def _foreign_record(record: Any, folder: str, signatures: list[list[Any]]) -> None:
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(
        "\n".join([json.dumps({"folder": folder}), *map(json.dumps, signatures)]) + "\n",
        encoding="utf-8",
    )


def test_a_handle_that_writes_before_it_reads_starts_another_folders_record_again(
    origin_store: OriginStore, a_checkpoint: str, tmp_path
) -> None:
    """A Push verifies and writes without ever loading the record: what it
    persists goes under its own folder's header, never another's (library-035)."""
    record = tmp_path / "cache" / "verified-objects.jsonl"
    stranger = ["f" * 64, 3, 1]
    _foreign_record(record, "/elsewhere", [stranger])

    writer = OriginStore(origin_store.root, verified=record)
    writer.write_objects([b"two"])

    lines = record.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0]) == {"folder": str(origin_store.root.absolute())}
    assert stranger not in [json.loads(line) for line in lines[1:]]
    assert object_hash(b"two") in {json.loads(line)[0] for line in lines[1:]}


def test_a_handle_that_read_its_record_appends_only_while_the_record_names_its_folder(
    origin_store: OriginStore, a_checkpoint: str, tmp_path
) -> None:
    """A handle kept past a rebind loaded its record long ago; another folder's
    handle has started the record again since. The kept handle's next batch
    starts it again for its own folder rather than appending under the other
    folder's header (library-035)."""
    record = tmp_path / "cache" / "verified-objects.jsonl"
    kept = OriginStore(origin_store.root, verified=record)
    assert classify_checkpoint(kept, a_checkpoint).state == "complete"
    other = tmp_path / "other"
    shutil.copytree(origin_store.root, other)
    elsewhere = OriginStore(other, verified=record)
    assert classify_checkpoint(elsewhere, a_checkpoint).state == "complete"
    assert json.loads(record.read_text(encoding="utf-8").splitlines()[0]) == {
        "folder": str(other.absolute())
    }

    kept.write_objects([b"three"])

    lines = record.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0]) == {"folder": str(origin_store.root.absolute())}
    assert [json.loads(line)[0] for line in lines[1:]] == [object_hash(b"three")]


def test_a_manifest_that_classified_invalid_is_not_read_again_while_its_file_holds(
    origin_store: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A large file under a checkpoint's name that does not hash to it is read
    once, not on every pass; once it moves it is read again, so a manifest still
    in transfer heals (library-049, sharing.md § discovery.py)."""
    checkpoint_id = "e" * 64
    path = origin_store.checkpoint_path(checkpoint_id)
    path.parent.mkdir()
    path.write_bytes(b"x" * 1_000_000)
    reads = counting_reads(monkeypatch, path)
    handle = OriginStore(origin_store.root)

    passes = [scan_origin(handle), scan_origin(handle), scan_origin(handle)]
    assert [arrival[checkpoint_id].state for arrival in passes] == ["invalid"] * 3
    assert "does not hash to its name" in passes[2][checkpoint_id].detail
    assert reads.total == 1_000_000

    path.write_bytes(b"y" * 10)
    assert scan_origin(handle)[checkpoint_id].state == "invalid"
    assert reads.total == 1_000_010


def test_an_unsupported_manifest_is_not_read_again_while_its_file_holds(
    origin_store: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = checkpoint_lab.payload(checkpoint_lab.a_manifest())
    payload["format_version"] = 99
    raw = canonical_json(payload)
    checkpoint_id = checkpoint_lab.put(origin_store, raw=raw)
    path = origin_store.checkpoint_path(checkpoint_id)
    reads = counting_reads(monkeypatch, path)
    handle = OriginStore(origin_store.root)

    assert [scan_origin(handle)[checkpoint_id].state for _ in range(2)] == ["unsupported"] * 2
    assert reads.total == len(raw)


def test_a_wrong_digest_object_is_read_once_per_check_and_not_again_while_it_holds(
    origin_store: OriginStore, a_checkpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One read tells a wrong digest from an unreadable object, and the settle
    window runs on the signature without reading the object again (library-049)."""
    name = corrupt_one_object(origin_store, a_checkpoint)
    path = origin_store.object_path(name)
    reads = counting_reads(monkeypatch, path)
    handle = OriginStore(origin_store.root)

    first = classify_checkpoint(handle, a_checkpoint)
    assert first.state == "arriving"
    assert reads.total == path.stat().st_size

    settled = classify_checkpoint(handle, a_checkpoint, previous=_aged(first, 31))
    assert settled.state == "invalid"
    assert settled.unverified[0].first_seen_at == _aged(first, 31).unverified[0].first_seen_at
    assert reads.total == path.stat().st_size

    path.write_bytes(b"still transferring, longer")
    again = classify_checkpoint(handle, a_checkpoint, previous=settled)
    assert again.state == "arriving"
    assert reads.total == path.stat().st_size + len(b"still transferring")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a named pipe needs POSIX")
def test_a_pipe_under_a_checkpoints_name_is_not_waited_on(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    """A manifest is read only where it is a regular file: a pipe is a
    manifest that cannot be read, and the scan goes on to the rest (review S2)."""
    fifo = "e" * 64
    origin_store.checkpoint_path(fifo).parent.mkdir()
    named_pipe(origin_store.checkpoint_path(fifo))

    arrivals = returns_within(5, lambda: scan_origin(OriginStore(origin_store.root)))

    assert arrivals[fifo].state == "arriving"
    assert "cannot be read" in arrivals[fifo].detail
    assert arrivals[a_checkpoint].state == "complete"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a named pipe needs POSIX")
@pytest.mark.parametrize("entry", ["pipe", "device"])
@pytest.mark.parametrize("which", ["database", "file", "member"])
def test_an_object_that_is_not_a_regular_file_keeps_its_checkpoint_arriving(
    origin_store: OriginStore,
    a_checkpoint: str,
    entry: str,
    which: str,
    request: pytest.FixtureRequest,
) -> None:
    """A pipe or a device under the database's or an object's name is a file
    that cannot be read: the classification returns, and the checkpoint is
    `arriving`, never settling (sharing.md § Arrival states; review S2)."""
    name, path = _named(origin_store, a_checkpoint, which)
    path.unlink()
    if entry == "pipe":
        named_pipe(path)
    else:
        path.symlink_to(request.getfixturevalue("silent_device"))

    handle = OriginStore(origin_store.root)
    first = returns_within(5, lambda: classify_checkpoint(handle, a_checkpoint))
    later = returns_within(
        5, lambda: classify_checkpoint(handle, a_checkpoint, previous=_aged(first, 31))
    )

    assert first.state == later.state == "arriving"
    assert name in later.missing_objects


def _named(origin: OriginStore, checkpoint_id: str, which: str) -> tuple[str, Path]:
    """The hash a checkpoint's ``which`` goes by, and the path it lies at."""
    if which == "database":
        return database_hash(origin, checkpoint_id), origin.database_path(checkpoint_id)
    name = (file_hash if which == "file" else member_hash)(origin, checkpoint_id)
    return name, origin.object_path(name)


def _settle(handle: OriginStore, checkpoint_id: str) -> Arrival:
    first = classify_checkpoint(handle, checkpoint_id)
    settled = classify_checkpoint(handle, checkpoint_id, previous=_aged(first, 31))
    assert settled.state == "invalid"
    return settled


def _put_back(path: Any, payload: bytes, kept: os.stat_result, *, how: str) -> None:
    """``payload`` at ``path`` with the old size and modification time, as
    `cp -p` (a new file moved into place) or `rsync -t --inplace` (the same
    file rewritten) leave it."""
    if how == "replaced":
        fresh = path.parent / f"{path.name}.fresh"
        fresh.write_bytes(payload)
        os.utime(fresh, ns=(kept.st_atime_ns, kept.st_mtime_ns))
        os.replace(fresh, path)
    else:
        with open(path, "r+b") as handle:
            handle.write(payload)
        os.utime(path, ns=(kept.st_atime_ns, kept.st_mtime_ns))
    now = os.stat(path)
    assert (now.st_size, now.st_mtime_ns) == (kept.st_size, kept.st_mtime_ns)


@pytest.mark.parametrize("how", ["replaced", "rewritten"])
def test_a_settled_object_fixed_under_its_old_size_and_time_heals_in_the_same_handle(
    origin_store: OriginStore, a_checkpoint: str, how: str
) -> None:
    """The failure memo is keyed past what a transport can put back, so the
    watcher's long-lived handle reads the fixed object again and the
    checkpoint completes (review S1; design § 10 item 5: "recheck it when its
    contents change")."""
    name = object_hashes(origin_store, a_checkpoint)[0]
    path = origin_store.object_path(name)
    right = path.read_bytes()
    path.write_bytes(b"X" * len(right))
    kept = os.stat(path)
    handle = OriginStore(origin_store.root)
    settled = _settle(handle, a_checkpoint)

    _put_back(path, right, kept, how=how)

    assert classify_checkpoint(handle, a_checkpoint, previous=settled).state == "complete"


@pytest.mark.parametrize("how", ["replaced", "rewritten"])
def test_a_manifest_fixed_under_its_old_size_and_time_heals_in_the_same_handle(
    origin_store: OriginStore, a_checkpoint: str, how: str
) -> None:
    path = origin_store.checkpoint_path(a_checkpoint)
    right = path.read_bytes()
    path.write_bytes(b" " * len(right))
    kept = os.stat(path)
    handle = OriginStore(origin_store.root)
    assert classify_checkpoint(handle, a_checkpoint).state == "invalid"
    assert classify_checkpoint(handle, a_checkpoint).state == "invalid"

    _put_back(path, right, kept, how=how)

    assert classify_checkpoint(handle, a_checkpoint).state == "complete"


def _stat_reporting_another_ctime(monkeypatch: pytest.MonkeyPatch, target: Any) -> None:
    """A path's stat of ``target`` that reports another status-change time than
    a descriptor's, as Python on Windows does (a path's is its creation time)."""
    real = os.stat
    wanted = os.path.abspath(os.fspath(target))

    def stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        result = real(path, *args, **kwargs)
        if isinstance(path, int) or os.path.abspath(os.fspath(path)) != wanted:
            return result
        extra = {
            name: getattr(result, name)
            for name in dir(result)
            if name.startswith("st_")
            and name not in ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid", "st_gid", "st_size")
        }
        extra["st_ctime_ns"] = result.st_ctime_ns - 1_000_000_000
        return os.stat_result(tuple(result)[: os.stat_result.n_sequence_fields], extra)

    monkeypatch.setattr(os, "stat", stat)


def test_the_failure_memo_compares_the_key_of_the_file_it_reads(
    origin_store: OriginStore, a_checkpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The memo records a file's key from the descriptor it read through and
    compares it with the open file's own, so it answers where a path's stat
    reports other times than a descriptor's (library-049, review S1)."""
    name = corrupt_one_object(origin_store, a_checkpoint)
    path = origin_store.object_path(name)
    handle = OriginStore(origin_store.root)
    first = classify_checkpoint(handle, a_checkpoint)
    assert first.state == "arriving"

    _stat_reporting_another_ctime(monkeypatch, path)
    reads = counting_reads(monkeypatch, path)
    settled = classify_checkpoint(handle, a_checkpoint, previous=_aged(first, 31))

    assert settled.state == "invalid"
    assert reads.total == 0


def test_a_classification_reads_the_database_once(
    origin_store: OriginStore, a_checkpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database's digest is checked and it is decompressed from one read,
    and a later pass through the same handle reads it no more (sharing.md
    § discovery.py; review B1)."""
    database = origin_store.database_path(a_checkpoint)
    reads = counting_reads(monkeypatch, database)
    handle = OriginStore(origin_store.root)

    assert classify_checkpoint(handle, a_checkpoint).state == "complete"
    assert reads.opens == 1
    assert reads.total == database.stat().st_size

    assert classify_checkpoint(handle, a_checkpoint).state == "complete"
    assert reads.opens == 1


def test_a_database_shorter_than_its_size_is_not_read_until_it_settles(
    origin_store: OriginStore, a_checkpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database still arriving is judged by its size, and read only once its
    signature has held for the interval (sharing.md § Arrival states)."""
    path = origin_store.database_path(a_checkpoint)
    whole = path.read_bytes()
    path.write_bytes(whole[: len(whole) // 2])
    reads = counting_reads(monkeypatch, path)
    handle = OriginStore(origin_store.root)

    first = classify_checkpoint(handle, a_checkpoint)
    assert first.state == "arriving"
    assert [signature.object_hash for signature in first.unverified] == [
        database_hash(origin_store, a_checkpoint)
    ]
    assert "the database is still changing" in first.detail
    assert reads.total == 0

    settled = classify_checkpoint(handle, a_checkpoint, previous=_aged(first, 31))
    assert settled.state == "invalid"
    assert "does not decompress" in settled.detail
    assert reads.total == len(whole) // 2

    # Settled and not well-formed, it is not read again while its file holds.
    assert classify_checkpoint(handle, a_checkpoint, previous=settled).state == "invalid"
    assert reads.total == len(whole) // 2


def test_a_wrong_digest_database_is_read_once_before_it_settles_and_once_after(
    origin_store: OriginStore, a_checkpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database that reads whole with the wrong digest waits on its signature
    without being read again, and is read for its form once it settles
    (library-049; sharing.md § Arrival states)."""
    path = origin_store.database_path(a_checkpoint)
    size = path.stat().st_size
    path.write_bytes(b"x" * size)
    reads = counting_reads(monkeypatch, path)
    handle = OriginStore(origin_store.root)

    first = classify_checkpoint(handle, a_checkpoint)
    waiting = classify_checkpoint(handle, a_checkpoint, previous=_aged(first, 15))
    assert first.state == waiting.state == "arriving"
    assert reads.total == size

    settled = classify_checkpoint(handle, a_checkpoint, previous=_aged(first, 31))
    assert settled.state == "invalid"
    assert reads.total == 2 * size


def test_a_well_formed_database_under_another_hash_is_complete_with_a_warning(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    """A database changed outside OpenPhysics that is still well-formed is
    `complete` once settled, carrying `database_modified` (ruling R63)."""
    path = origin_store.database_path(a_checkpoint)
    raw = checkpoint_lab.database_copy(
        origin_store, a_checkpoint, path.parent.parent.parent / "copy.db"
    ).read_bytes()
    path.write_bytes(lzma.compress(raw, preset=1))
    handle = OriginStore(origin_store.root)

    first = classify_checkpoint(handle, a_checkpoint)
    assert first.state == "arriving"
    assert first.database_modified is False

    settled = classify_checkpoint(handle, a_checkpoint, previous=_aged(first, 31))
    assert settled.state == "complete"
    assert settled.database_modified is True
    later = classify_checkpoint(handle, a_checkpoint, previous=settled)
    assert later.state == "complete" and later.database_modified is True


def test_a_database_restored_to_its_manifests_bytes_drops_the_warning(
    origin_store: OriginStore, a_checkpoint: str
) -> None:
    """The bytes the manifest names, written back over a database that had
    settled under another hash, are the checkpoint again: `complete` without
    `database_modified`."""
    path = origin_store.database_path(a_checkpoint)
    published = path.read_bytes()
    _recompressed(origin_store, a_checkpoint)
    handle = OriginStore(origin_store.root)
    first = classify_checkpoint(handle, a_checkpoint)
    settled = classify_checkpoint(handle, a_checkpoint, previous=_aged(first, 31))
    assert (settled.state, settled.database_modified) == ("complete", True)

    path.write_bytes(published)
    restored = classify_checkpoint(handle, a_checkpoint, previous=settled)
    assert (restored.state, restored.database_modified) == ("complete", False)
    again = classify_checkpoint(handle, a_checkpoint, previous=restored)
    assert (again.state, again.database_modified) == ("complete", False)


def _recompressed(origin: OriginStore, checkpoint_id: str) -> None:
    """The checkpoint's database compressed again: the same rows under other
    bytes, well-formed and not what its manifest names."""
    path = origin.database_path(checkpoint_id)
    raw = checkpoint_lab.database_copy(
        origin, checkpoint_id, path.parent.parent.parent / "copy.db"
    ).read_bytes()
    path.write_bytes(lzma.compress(raw, preset=1))


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Discovery's clock, which the settle window is measured by, set by hand."""
    now = {"seconds": 0}
    monkeypatch.setattr(discovery, "utc_now", lambda: _at(now["seconds"]))
    return now


def test_a_database_settled_under_another_hash_keeps_its_warning_while_an_object_is_missing(
    origin_store: OriginStore,
    a_checkpoint: str,
    clock: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The database's dated signature is carried forward beside the objects',
    so once it settles the checkpoint stays `arriving` with the warning, pass
    after pass, never `invalid` by it, and is `complete` with the warning when
    the object lands; the database is read once before it settles and once
    after (review S3, from `probe_flip.py`)."""
    _recompressed(origin_store, a_checkpoint)
    name = file_hash(origin_store, a_checkpoint)
    payload = origin_store.object_path(name).read_bytes()
    origin_store.object_path(name).unlink()
    database = origin_store.database_path(a_checkpoint)
    reads = counting_reads(monkeypatch, database)
    handle = OriginStore(origin_store.root)

    seen = []
    opened_by_settle = 0
    for seconds in range(0, 200, 10):
        clock["seconds"] = seconds
        arrival = classify_checkpoint(handle, a_checkpoint)
        seen.append((seconds, arrival.state, arrival.database_modified))
        if seconds == 30:
            opened_by_settle = reads.opens
    assert {state for _, state, _ in seen} == {"arriving"}
    assert [modified for _, _, modified in seen] == [seconds >= 30 for seconds, _, _ in seen]
    assert reads.total == 2 * database.stat().st_size
    assert reads.opens == opened_by_settle

    origin_store.write_object(payload)
    clock["seconds"] = 200
    arrival = classify_checkpoint(handle, a_checkpoint)
    assert (arrival.state, arrival.database_modified) == ("complete", True)
    assert reads.opens == opened_by_settle


def test_a_new_handle_continues_a_databases_window_from_the_record(
    origin_store: OriginStore, a_checkpoint: str, clock: dict[str, int], tmp_path: Path
) -> None:
    """What a handle observed of a database that does not verify is kept with
    the verified-object record, so a handle opened later — a restore's, a new
    process's — dates the window from that first observation rather than its
    own (review B1)."""
    _recompressed(origin_store, a_checkpoint)
    record = tmp_path / "cache" / "verified-objects.jsonl"

    first = classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
    assert (first.state, first.database_modified) == ("arriving", False)

    clock["seconds"] = _ARRIVAL_SETTLE_SECONDS
    later = classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
    assert (later.state, later.database_modified) == ("complete", True)

    # A handle with no record of its own starts the window where it first looks.
    alone = classify_checkpoint(OriginStore(origin_store.root), a_checkpoint)
    assert (alone.state, alone.database_modified) == ("arriving", False)


def test_a_new_handle_classifies_a_settled_modified_database_from_the_record(
    origin_store: OriginStore,
    a_checkpoint: str,
    clock: dict[str, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once the database settled and read well-formed under another hash, the
    record names its objects, and a new handle answers `complete` with the
    warning without opening the database."""
    _recompressed(origin_store, a_checkpoint)
    record = tmp_path / "cache" / "verified-objects.jsonl"
    classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
    clock["seconds"] = _ARRIVAL_SETTLE_SECONDS
    settled = classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
    assert (settled.state, settled.database_modified) == ("complete", True)
    observed = json.loads((record.parent / f"{a_checkpoint}.unverified").read_text())
    assert sorted(observed["objects"]) == object_hashes(origin_store, a_checkpoint)
    assert observed["first_seen_at"] == _at(0)

    database = counting_reads(monkeypatch, origin_store.database_path(a_checkpoint))
    clock["seconds"] = 3600
    fresh = classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
    assert (fresh.state, fresh.database_modified) == ("complete", True)
    assert database.opens == 0


def test_a_record_of_a_database_whose_key_moved_answers_nothing(
    origin_store: OriginStore, a_checkpoint: str, clock: dict[str, int], tmp_path: Path
) -> None:
    """The observation answers only while the database file keeps the key it
    had: a database written again starts its window again, and one that then
    verifies leaves no observation behind."""
    path = origin_store.database_path(a_checkpoint)
    original = path.read_bytes()
    _recompressed(origin_store, a_checkpoint)
    record = tmp_path / "cache" / "verified-objects.jsonl"
    classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)

    clock["seconds"] = _ARRIVAL_SETTLE_SECONDS
    path.write_bytes(path.read_bytes())  # the same bytes, another key
    moved = classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
    assert (moved.state, moved.database_modified) == ("arriving", False)
    assert moved.unverified[-1].first_seen_at == _at(_ARRIVAL_SETTLE_SECONDS)

    path.write_bytes(original)
    clock["seconds"] = 2 * _ARRIVAL_SETTLE_SECONDS
    verified = classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
    assert (verified.state, verified.database_modified) == ("complete", False)
    assert not (record.parent / f"{a_checkpoint}.unverified").exists()


def test_a_record_answers_nothing_for_a_database_rewritten_in_place_under_its_size_and_time(
    origin_store: OriginStore,
    a_checkpoint: str,
    clock: dict[str, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The observation is keyed by the database file's inode and status-change
    time as well as its size and modification time: a settled record does not
    answer for bytes a sync tool rewrote in place at the same size with the
    modification time put back, which are read again and judged afresh (review
    r2 S-1)."""
    _recompressed(origin_store, a_checkpoint)
    record = tmp_path / "cache" / "verified-objects.jsonl"
    classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
    clock["seconds"] = _ARRIVAL_SETTLE_SECONDS
    settled = classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
    assert (settled.state, settled.database_modified) == ("complete", True)
    observed = json.loads((record.parent / f"{a_checkpoint}.unverified").read_text())
    assert observed["objects"] is not None

    path = origin_store.database_path(a_checkpoint)
    before = path.stat()
    with open(path, "r+b") as handle:
        handle.write(b"x" * before.st_size)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (after.st_size, after.st_mtime_ns, after.st_ino) == (
        before.st_size,
        before.st_mtime_ns,
        before.st_ino,
    )
    reads = counting_reads(monkeypatch, path)

    clock["seconds"] = 2 * _ARRIVAL_SETTLE_SECONDS
    rewritten = classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
    assert (rewritten.state, rewritten.database_modified) == ("arriving", False)
    assert reads.total == before.st_size

    clock["seconds"] = 3 * _ARRIVAL_SETTLE_SECONDS
    judged = classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
    assert judged.state == "invalid" and judged.database_modified is False
    assert "not well-formed" in judged.detail


def test_an_observation_naming_another_folder_or_not_decoding_answers_nothing(
    origin_store: OriginStore, a_checkpoint: str, clock: dict[str, int], tmp_path: Path
) -> None:
    _recompressed(origin_store, a_checkpoint)
    record = tmp_path / "cache" / "verified-objects.jsonl"
    classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
    observed = record.parent / f"{a_checkpoint}.unverified"
    payload = json.loads(observed.read_text())
    clock["seconds"] = _ARRIVAL_SETTLE_SECONDS

    for damaged in (
        {**payload, "folder": "0" * 64},
        {**payload, "first_seen_at": "yesterday"},
        {**payload, "key": payload["key"][:3]},
        {**payload, "objects": ["not a hash"]},
    ):
        observed.write_text(json.dumps(damaged))
        arrival = classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
        assert (arrival.state, arrival.database_modified) == ("arriving", False), damaged
        observed.write_text(json.dumps(payload))
    observed.write_bytes(b"{not json")
    arrival = classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
    assert arrival.state == "arriving"


# --- a local failure is not the checkpoint's (sharing.md § Arrival states) ----

#: The detail of a checkpoint whose read failed for a reason of this machine's.
_LOCAL = "the checkpoint could not be read on this machine: "

_UNPRIVILEGED = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="a directory's mode binds only an unprivileged user on POSIX",
)


#: The names SQLite gives the result codes these tests inject.
_CODE_NAMES = {
    sqlite3.SQLITE_CANTOPEN: "SQLITE_CANTOPEN",
    sqlite3.SQLITE_IOERR_READ: "SQLITE_IOERR_READ",
    sqlite3.SQLITE_IOERR_WRITE: "SQLITE_IOERR_WRITE",
}


def _coded(code: int, message: str) -> sqlite3.OperationalError:
    """An error as SQLite raises it, carrying its result code and its name."""
    error = sqlite3.OperationalError(message)
    error.sqlite_errorcode = code  # type: ignore[attr-defined]
    error.sqlite_errorname = _CODE_NAMES[code]  # type: ignore[attr-defined]
    return error


def _in(directory: Path | str) -> str:
    """How a local failure's detail ends: the directory the read used."""
    return f" (local copy in {directory})"


#: Where a handle that keeps no record makes its scratch copies.
_TEMPORARY = Path(tempfile.gettempdir())


def _full_writer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The local copy's writer finds no space left, as a full disk answers."""

    class Full(origin_module.Decompression):
        def feed(self, chunk: bytes) -> None:
            raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(origin_module, "Decompression", Full)


def _scratch_left(cache: Path) -> list[str]:
    return [entry.name for entry in cache.iterdir() if entry.name.startswith(".classify-")]


@_UNPRIVILEGED
def test_a_cache_directory_that_cannot_be_written_leaves_the_checkpoint_arriving(
    origin_store: OriginStore, a_checkpoint: str, tmp_path: Path
) -> None:
    """A handle with a persisted record makes its scratch copy in the
    workspace's cache: where that cannot be written, the checkpoint is
    `arriving` with the reason, the scan returns, and a pass after the
    permission is back finds it `complete`."""
    cache = tmp_path / "cache"
    cache.mkdir()
    handle = OriginStore(origin_store.root, verified=cache / "verified-objects.jsonl")
    cache.chmod(0o500)
    try:
        arrival = scan_origin(handle)[a_checkpoint]
    finally:
        cache.chmod(0o700)
    assert arrival.state == "arriving"
    assert arrival.detail.startswith(_LOCAL) and "Permission denied" in arrival.detail
    assert handle.database_fault(a_checkpoint) is None

    assert scan_origin(handle)[a_checkpoint].state == "complete"


def test_a_scratch_copy_that_finds_no_space_leaves_the_checkpoint_arriving(
    origin_store: OriginStore,
    a_checkpoint: str,
    tmp_path: Path,
    clock: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scratch copy's writer failing for want of space, at the first copy
    and at the second (a database settled at a key read wrong before), is a
    local failure, not a database that is not yet available, and the scratch
    directory is gone after it."""
    cache = tmp_path / "cache"
    record = cache / "verified-objects.jsonl"
    handle = OriginStore(origin_store.root, verified=record)
    with monkeypatch.context() as patch:
        _full_writer(patch)
        first = classify_checkpoint(handle, a_checkpoint)
    assert first.state == "arriving"
    assert first.detail == f"{_LOCAL}[Errno 28] No space left on device{_in(cache)}"
    assert _scratch_left(cache) == []
    assert classify_checkpoint(handle, a_checkpoint).state == "complete"

    _recompressed(origin_store, a_checkpoint)
    modified = OriginStore(origin_store.root, verified=record)
    assert classify_checkpoint(modified, a_checkpoint).state == "arriving"
    clock["seconds"] = _ARRIVAL_SETTLE_SECONDS
    with monkeypatch.context() as patch:
        _full_writer(patch)
        second = classify_checkpoint(modified, a_checkpoint)
    assert second.state == "arriving"
    assert second.detail == f"{_LOCAL}[Errno 28] No space left on device{_in(cache)}"
    assert _scratch_left(cache) == []
    clock["seconds"] = _ARRIVAL_SETTLE_SECONDS + 10
    settled = classify_checkpoint(modified, a_checkpoint)
    assert (settled.state, settled.database_modified) == ("complete", True)


def _failing_connect(monkeypatch: pytest.MonkeyPatch, at: int) -> list[str]:
    """SQLite's connect fails once, at the ``at``-th call, as a path it cannot
    open or descriptors exhausted answer: `SQLITE_CANTOPEN`."""
    real = sqlite3.connect
    calls: list[str] = []

    def connect(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        calls.append(os.fspath(database) if not isinstance(database, str) else database)
        if len(calls) == at:
            raise _coded(sqlite3.SQLITE_CANTOPEN, "unable to open database file")
        return real(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    return calls


@pytest.mark.parametrize(
    "at", [1, 2, 3], ids=["not_well_formed", "not_converted", "the rows' connection"]
)
def test_a_connection_to_the_scratch_copy_that_fails_locally_leaves_it_arriving(
    origin_store: OriginStore, a_checkpoint: str, monkeypatch: pytest.MonkeyPatch, at: int
) -> None:
    """Each connection a classification opens on its scratch copy, failing for
    a reason of the machine's once: `arriving` with the reason, no fault
    recorded, and the next pass through the same handle finds the checkpoint
    `complete`."""
    handle = OriginStore(origin_store.root)
    with monkeypatch.context() as patch:
        calls = _failing_connect(patch, at)
        arrival = classify_checkpoint(handle, a_checkpoint)
    assert len(calls) == at
    assert arrival.state == "arriving"
    assert arrival.detail == f"{_LOCAL}unable to open database file (SQLITE_CANTOPEN){_in(_TEMPORARY)}"
    assert handle.database_fault(a_checkpoint) is None

    assert classify_checkpoint(handle, a_checkpoint).state == "complete"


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


def test_an_integrity_check_that_fails_locally_leaves_the_checkpoint_arriving(
    origin_store: OriginStore, a_checkpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The integrity check of the scratch copy, its longest read, meeting an
    I/O error of the machine's after its connection opened: `arriving` with
    the reason, no fault recorded, and the next pass through the same handle
    finds the checkpoint `complete`."""
    handle = OriginStore(origin_store.root)
    real = sqlite3.connect
    opened: list[str] = []

    def connect(database: Any, *args: Any, **kwargs: Any) -> Any:
        opened.append(os.fspath(database))
        connection = real(database, *args, **kwargs)
        if len(opened) == 1:
            # The first connection is `not_well_formed`'s: its second
            # statement is the integrity check.
            return _FailingAt(
                connection, 2, _coded(sqlite3.SQLITE_IOERR_READ, "disk I/O error")
            )
        return connection

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", connect)
        arrival = classify_checkpoint(handle, a_checkpoint)
    assert (arrival.state, arrival.detail) == (
        "arriving", f"{_LOCAL}disk I/O error (SQLITE_IOERR_READ){_in(_TEMPORARY)}"
    )
    assert handle.database_fault(a_checkpoint) is None

    assert classify_checkpoint(handle, a_checkpoint).state == "complete"


def test_a_cache_directory_whose_path_sqlite_cannot_open_leaves_the_checkpoint_arriving(
    origin_store: OriginStore, a_checkpoint: str, tmp_path: Path
) -> None:
    """A handle whose cache for the origin lies at a path longer than SQLite
    opens makes its scratch copy there, which SQLite then cannot open: the
    checkpoint is `arriving` with the reason and the directory, no fault and
    no observation is recorded, and no scratch copy is left behind."""
    cache = tmp_path / ("a" * 200) / ("b" * 200) / ("c" * 150)
    try:
        cache.mkdir(parents=True)
    except OSError as exc:
        pytest.skip(f"this file system cannot make a path of {len(str(cache))} characters: {exc}")
    # SQLite's Unix file layer opens no path past 512 bytes.
    assert len(os.fsencode(cache / ".classify-0123456789abcdef" / "database.db")) > 512
    handle = OriginStore(origin_store.root, verified=cache / "verified-objects.jsonl")

    arrival = classify_checkpoint(handle, a_checkpoint)

    assert arrival.state == "arriving"
    assert arrival.detail == (
        f"{_LOCAL}unable to open database file (SQLITE_CANTOPEN){_in(cache)}"
    )
    assert handle.database_fault(a_checkpoint) is None
    assert [
        entry.name for entry in cache.iterdir() if entry.name != "verified-objects.jsonl"
    ] == []


def test_a_rows_read_that_fails_locally_leaves_the_checkpoint_arriving(
    origin_store: OriginStore, a_checkpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.sharing import database

    handle = OriginStore(origin_store.root)
    with monkeypatch.context() as patch:

        def failing(_conn: Any) -> Any:
            raise _coded(sqlite3.SQLITE_IOERR_READ, "disk I/O error")

        patch.setattr(database, "checkpoint_file_rows", failing)
        arrival = classify_checkpoint(handle, a_checkpoint)
    assert (arrival.state, arrival.detail) == (
        "arriving", f"{_LOCAL}disk I/O error (SQLITE_IOERR_READ){_in(_TEMPORARY)}"
    )
    assert handle.database_fault(a_checkpoint) is None

    assert classify_checkpoint(handle, a_checkpoint).state == "complete"


def test_a_read_of_what_stays_empty_that_fails_locally_leaves_the_checkpoint_arriving(
    origin_store: OriginStore, a_checkpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check of what a checkpoint leaves empty opens its own connection on
    the scratch copy once the rows have answered: SQLite failing to open it
    for a reason of the machine's is `arriving` with the reason and
    `local_failure`, nothing is recorded of the database, and the next pass
    through the same handle finds the checkpoint `complete`."""
    handle = OriginStore(origin_store.root)
    record = handle.read_checkpoint(a_checkpoint).manifest.database
    with monkeypatch.context() as patch:
        calls = _failing_connect(patch, 4)
        arrival = classify_checkpoint(handle, a_checkpoint)
    assert len(calls) == 4
    assert (arrival.state, arrival.local_failure, arrival.detail) == (
        "arriving", True, f"{_LOCAL}unable to open database file (SQLITE_CANTOPEN){_in(_TEMPORARY)}"
    )
    assert handle.database_fault(a_checkpoint) is None
    assert handle.database_objects(a_checkpoint, record) is None

    assert classify_checkpoint(handle, a_checkpoint).state == "complete"


_V3_SCHEMA = Path(__file__).parents[1] / "store" / "fixtures" / "schema_v3.sql"


def test_an_io_error_in_the_middle_of_the_conversion_leaves_the_checkpoint_arriving(
    origin_store: OriginStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database of an earlier schema version whose conversion meets an I/O
    error of the machine's is `arriving`, and converts at the next pass."""
    from openphysics.sharing import database

    path = tmp_path / "v3.db"
    conn = sqlite3.connect(path)
    conn.executescript(_V3_SCHEMA.read_text(encoding="utf-8"))
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    compressed = checkpoint_lab.compress(path.read_bytes())
    checkpoint_id = checkpoint_lab.put(
        origin_store,
        checkpoint_lab.a_manifest(
            checkpoint_lab.record(compressed, schema_version=3),
            origin=origin_store.identity().origin_id,
        ),
        database=compressed,
    )
    handle = OriginStore(origin_store.root)

    def interrupted(conn: sqlite3.Connection, stamped: int) -> None:
        conn.execute("CREATE TABLE half_way (x)")
        raise _coded(sqlite3.SQLITE_IOERR_WRITE, "disk I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(database, "upgrade_schema", interrupted)
        arrival = classify_checkpoint(handle, checkpoint_id)
    assert (arrival.state, arrival.detail) == (
        "arriving", f"{_LOCAL}disk I/O error (SQLITE_IOERR_WRITE){_in(_TEMPORARY)}"
    )
    assert handle.database_fault(checkpoint_id) is None

    assert classify_checkpoint(handle, checkpoint_id).state == "complete"


def test_a_local_arrival_carries_local_failure_and_no_other_arrival_does(
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The arrival a local failure answers carries `local_failure`; the
    `complete` one after the cause is gone does not, nor one missing an
    object, nor the one a classification answers in its place where the
    checkpoint's files changed while they were read."""
    handle = OriginStore(origin_store.root)
    with monkeypatch.context() as patch:
        _full_writer(patch)
        local = classify_checkpoint(handle, a_checkpoint)
    assert (local.state, local.local_failure) == ("arriving", True)
    assert local.detail.startswith(_LOCAL)

    complete = classify_checkpoint(handle, a_checkpoint)
    assert (complete.state, complete.local_failure) == ("complete", False)

    moving = OriginStore(origin_store.root)
    real = moving.checkpoint_source_key
    keys = {"n": 0}

    def source_key(checkpoint_id: str, **kwargs: Any) -> Any:
        keys["n"] += 1
        key = real(checkpoint_id, **kwargs)
        return key if keys["n"] == 1 else (*key[:-1], "moved")

    with monkeypatch.context() as patch:
        _full_writer(patch)
        patch.setattr(moving, "checkpoint_source_key", source_key)
        replaced = classify_checkpoint(moving, a_checkpoint)
    assert (replaced.state, replaced.detail) == (
        "arriving", "the checkpoint's files changed while they were being read"
    )
    assert replaced.local_failure is False

    origin_store.object_path(file_hash(origin_store, a_checkpoint)).unlink()
    missing = classify_checkpoint(OriginStore(origin_store.root), a_checkpoint)
    assert (missing.state, missing.local_failure) == ("arriving", False)


def test_a_pass_with_a_local_failure_carries_an_objects_window(
    origin_store: OriginStore,
    a_checkpoint: str,
    clock: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A wrong-digest object observed at 0 s, a pass at 10 s whose database
    read fails locally, a pass at 30 s: the object's window is dated from its
    first observation. Each pass goes through a fresh handle keeping no record,
    the earlier pass's arrival handed on, so each pass reads the database and
    the failure is met."""
    name = corrupt_one_object(origin_store, a_checkpoint)
    first = classify_checkpoint(OriginStore(origin_store.root), a_checkpoint)
    assert first.state == "arriving"

    clock["seconds"] = 10
    with monkeypatch.context() as patch:
        _full_writer(patch)
        failed = classify_checkpoint(OriginStore(origin_store.root), a_checkpoint, previous=first)
    assert failed.state == "arriving" and failed.detail.startswith(_LOCAL)
    assert [signature.object_hash for signature in failed.unverified] == [name]

    clock["seconds"] = _ARRIVAL_SETTLE_SECONDS
    settled = classify_checkpoint(OriginStore(origin_store.root), a_checkpoint, previous=failed)
    assert settled.state == "invalid"
    assert settled.unverified[0].first_seen_at == _at(0)


def test_a_database_replaced_across_a_pass_with_a_local_failure_starts_its_window_again(
    origin_store: OriginStore,
    a_checkpoint: str,
    clock: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A database well-formed under another hash, replaced by one of the same
    size and time under another inode, across a pass whose read fails locally,
    through one handle: the local arrival carries no signature of the
    database's, so the new file's window starts at the first pass that reads
    it."""
    _recompressed(origin_store, a_checkpoint)
    path = origin_store.database_path(a_checkpoint)
    assert path.stat().st_size >= origin_store.read_checkpoint(a_checkpoint).manifest.database.size
    handle = OriginStore(origin_store.root)
    assert classify_checkpoint(handle, a_checkpoint).state == "arriving"

    kept = path.stat()
    _put_back(path, path.read_bytes(), kept, how="replaced")
    assert path.stat().st_ino != kept.st_ino
    clock["seconds"] = 10
    with monkeypatch.context() as patch:
        _full_writer(patch)
        failed = classify_checkpoint(handle, a_checkpoint)
    assert failed.state == "arriving" and failed.detail.startswith(_LOCAL)
    assert failed.unverified == ()

    clock["seconds"] = 31
    again = classify_checkpoint(handle, a_checkpoint)
    assert (again.state, again.database_modified) == ("arriving", False)
    assert [signature.first_seen_at for signature in again.unverified] == [_at(31)]


def test_a_manifest_delivered_again_keeps_a_wrong_digest_objects_window(
    origin_store: OriginStore, a_checkpoint: str, clock: dict[str, int]
) -> None:
    """A sync service delivering the manifest again with the same bytes inside
    the window leaves the object's first observation where it was, so the
    checkpoint is `invalid` at the first pass 30 s after it."""
    corrupt_one_object(origin_store, a_checkpoint)
    handle = OriginStore(origin_store.root)
    assert classify_checkpoint(handle, a_checkpoint).state == "arriving"

    path = origin_store.checkpoint_path(a_checkpoint)
    _put_back(path, path.read_bytes(), path.stat(), how="replaced")
    clock["seconds"] = 20
    assert classify_checkpoint(handle, a_checkpoint).state == "arriving"

    clock["seconds"] = _ARRIVAL_SETTLE_SECONDS
    settled = classify_checkpoint(handle, a_checkpoint)
    assert settled.state == "invalid"
    assert settled.unverified[0].first_seen_at == _at(0)


def _counting_copies(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each `copy_database` call any handle makes, by checkpoint."""
    real = OriginStore.copy_database
    calls: list[str] = []

    def copy_database(self: OriginStore, checkpoint_id: str, *args: Any, **kwargs: Any) -> Any:
        calls.append(checkpoint_id)
        return real(self, checkpoint_id, *args, **kwargs)

    monkeypatch.setattr(OriginStore, "copy_database", copy_database)
    return calls


def _delivered_again(path: Path) -> None:
    """The same bytes written into place again, as a sync service rewrites a
    file it has already delivered: another inode and status-change time."""
    fresh = path.parent / f"{path.name}.fresh"
    fresh.write_bytes(path.read_bytes())
    os.replace(fresh, path)


def test_a_byte_identical_resync_records_the_databases_objects_at_its_new_version(
    origin_store: OriginStore,
    a_checkpoint: str,
    tmp_path: Path,
    clock: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every origin file written again with the same bytes: the same handle,
    and then a fresh handle over the same record, read no database. A handle
    whose database settled under another hash holds no names for it, and when
    the right bytes are delivered records none, so the next classification
    copies it once."""
    record = tmp_path / "cache" / "verified-objects.jsonl"
    handle = OriginStore(origin_store.root, verified=record)
    assert classify_checkpoint(handle, a_checkpoint).state == "complete"
    for path in [
        origin_store.checkpoint_path(a_checkpoint),
        origin_store.database_path(a_checkpoint),
        *(origin_store.object_path(name) for name in object_hashes(origin_store, a_checkpoint)),
    ]:
        _delivered_again(path)

    copies = _counting_copies(monkeypatch)
    assert classify_checkpoint(handle, a_checkpoint).state == "complete"
    assert copies == []
    fresh = OriginStore(origin_store.root, verified=record)
    assert classify_checkpoint(fresh, a_checkpoint).state == "complete"
    assert copies == []

    published = origin_store.database_path(a_checkpoint).read_bytes()
    _recompressed(origin_store, a_checkpoint)
    cache_record = tmp_path / "other" / "verified-objects.jsonl"
    modified = OriginStore(origin_store.root, verified=cache_record)
    classify_checkpoint(modified, a_checkpoint)
    clock["seconds"] = _ARRIVAL_SETTLE_SECONDS
    settled = classify_checkpoint(modified, a_checkpoint)
    assert (settled.state, settled.database_modified) == ("complete", True)
    origin_store.database_path(a_checkpoint).write_bytes(published)
    copies.clear()
    restored = classify_checkpoint(modified, a_checkpoint)
    assert (restored.state, restored.database_modified) == ("complete", False)
    assert copies == []
    assert not (cache_record.parent / f"{a_checkpoint}.objects").exists()
    later = OriginStore(origin_store.root, verified=cache_record)
    assert classify_checkpoint(later, a_checkpoint).state == "complete"
    assert copies == [a_checkpoint]


def test_a_handle_that_keeps_no_record_carries_the_names_to_a_database_delivered_again(
    origin_store: OriginStore, a_checkpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A handle with no persisted record holds the names a verified database
    gives in process; delivered again with the same bytes, the database's
    names follow it to its new file version, so a later classification
    through that handle copies no database."""
    handle = OriginStore(origin_store.root)
    first = classify_checkpoint(handle, a_checkpoint)
    assert first.state == "complete"
    database = origin_store.read_checkpoint(a_checkpoint).manifest.database
    _delivered_again(origin_store.database_path(a_checkpoint))

    copies = _counting_copies(monkeypatch)
    assert classify_checkpoint(handle, a_checkpoint).state == "complete"
    assert handle.database_objects(a_checkpoint, database) == tuple(
        object_hashes(origin_store, a_checkpoint)
    )
    # An earlier pass's arrival handed on, which the sticky `complete` does not
    # answer: the checkpoint is classified from the names.
    handed_on = replace(first, state="arriving")
    assert classify_checkpoint(handle, a_checkpoint, previous=handed_on).state == "complete"
    assert copies == []


def test_a_database_replaced_by_other_bytes_records_no_names(
    origin_store: OriginStore, a_checkpoint: str, tmp_path: Path
) -> None:
    """The names a database's verification records are those of bytes that
    hashed to `database.hash`: a database replaced by other well-formed bytes
    records none, and neither the handle nor a fresh one over its record reads
    the checkpoint `complete` as unmodified."""
    record = tmp_path / "cache" / "verified-objects.jsonl"
    handle = OriginStore(origin_store.root, verified=record)
    assert classify_checkpoint(handle, a_checkpoint).state == "complete"
    database = origin_store.read_checkpoint(a_checkpoint).manifest.database
    _recompressed(origin_store, a_checkpoint)

    assert handle.verify_database_bytes(a_checkpoint, database) is False
    assert handle.database_objects(a_checkpoint, database) is None
    again = classify_checkpoint(handle, a_checkpoint)
    assert (again.state, again.database_modified) == ("arriving", False)
    fresh = classify_checkpoint(OriginStore(origin_store.root, verified=record), a_checkpoint)
    assert (fresh.state, fresh.database_modified) == ("arriving", False)


def test_a_verification_records_the_names_at_the_version_of_the_file_it_hashed(
    origin_store: OriginStore,
    a_checkpoint: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A database replaced by other bytes while its verification hashes it:
    the bytes hashed verify, and the names are recorded at the version of the
    file they were read from, taken before the read, so the replacement is
    not answered from them."""
    record = tmp_path / "cache" / "verified-objects.jsonl"
    handle = OriginStore(origin_store.root, verified=record)
    assert classify_checkpoint(handle, a_checkpoint).state == "complete"
    database = origin_store.read_checkpoint(a_checkpoint).manifest.database
    path = origin_store.database_path(a_checkpoint)
    other = lzma.compress(
        checkpoint_lab.database_copy(origin_store, a_checkpoint, tmp_path / "copy.db").read_bytes(),
        preset=1,
    )
    real = origin_module.hashlib.file_digest

    def digest_then_replaced(source: Any, name: str) -> Any:
        digest = real(source, name)
        fresh = path.parent / f"{path.name}.fresh"
        fresh.write_bytes(other)
        os.replace(fresh, path)
        return digest

    with monkeypatch.context() as patch:
        patch.setattr(origin_module.hashlib, "file_digest", digest_then_replaced)
        assert handle.verify_database_bytes(a_checkpoint, database) is True
    assert path.read_bytes() == other
    assert handle.database_objects(a_checkpoint, database) is None


def test_a_database_naming_a_family_this_build_does_not_know_is_read_once_at_its_key(
    origin_store: OriginStore, a_checkpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A verified database whose file row names an unknown family is
    `unsupported`; the handle remembers it at its file's key, so the next pass
    copies nothing, and a pass after the key moved reads it again."""
    sketchbook = checkpoint_lab.rewrite(
        origin_store,
        a_checkpoint,
        mutate=lambda conn: conn.execute("UPDATE checkpoint_files SET family = 'sketchbook'"),
    )
    handle = OriginStore(origin_store.root)
    copies = _counting_copies(monkeypatch)

    first = classify_checkpoint(handle, sketchbook)
    assert (first.state, first.detail) == ("unsupported", "unknown family: 'sketchbook'")
    assert copies == [sketchbook]
    again = classify_checkpoint(handle, sketchbook)
    assert (again.state, again.detail) == ("unsupported", "unknown family: 'sketchbook'")
    assert copies == [sketchbook]

    _delivered_again(origin_store.database_path(sketchbook))
    assert classify_checkpoint(handle, sketchbook).state == "unsupported"
    assert copies == [sketchbook, sketchbook]


_PROCFS = Path("/proc/self/maps")


@pytest.mark.skipif(not _PROCFS.is_file(), reason="needs a procfs file")
@pytest.mark.parametrize("which", ["manifest", "database", "file", "member"])
def test_a_procfs_file_under_a_name_is_a_file_still_changing(
    origin_store: OriginStore,
    a_checkpoint: str,
    monkeypatch: pytest.MonkeyPatch,
    which: str,
) -> None:
    """A kernel file is a regular file that reports size 0 and yields more. A
    symlink to one under a checkpoint's, its database's or an object's name is
    read one byte past that size and no further, and keeps its checkpoint
    `arriving`, never settling (sharing.md § Arrival states; review r2 B1). A
    database reporting less than its size is read only once that settles. The
    small `/proc/self/maps` stands in for an endless one."""
    if which == "manifest":
        checkpoint_id = "e" * 64
        path = origin_store.checkpoint_path(checkpoint_id)
        path.parent.mkdir()
    else:
        checkpoint_id = a_checkpoint
        name, path = _named(origin_store, a_checkpoint, which)
        path.unlink()
    path.symlink_to(_PROCFS)
    reads = counting_reads(monkeypatch, path)
    handle = OriginStore(origin_store.root)

    first = classify_checkpoint(handle, checkpoint_id)
    later = classify_checkpoint(handle, checkpoint_id, previous=_aged(first, 31))

    assert first.state == later.state == "arriving"
    if which == "manifest":
        assert "other than the size it reports" in later.detail
    else:
        assert name in later.missing_objects
    assert reads.opens == (1 if which == "database" else 2) and reads.total <= 2
