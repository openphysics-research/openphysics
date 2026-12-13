"""Bounded regressions for coherent snapshots and origin history boundaries."""

from __future__ import annotations

import errno
import hashlib
import lzma
import os
import shutil
import sqlite3
import struct
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from openphysics.errors import CheckpointIncompleteError, CheckpointInvalidError, ConflictError
from openphysics.sharing import discovery, materialize as cache, operations
from openphysics.sharing import origin as origin_module
from openphysics.sharing.capture import workspace_signature
from openphysics.sharing.families import literature_entry, record_directory, restricted_literature_entry
from openphysics.sharing.materialize import materialization_store, materialize
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.types import CaptureContext

from install_lab import Share
from sharing_lab import Lab, goal


def _change_label(origin, checkpoint, scratch, label="Bravo"):
    path = origin.database_path(checkpoint)
    scratch.write_bytes(lzma.decompress(path.read_bytes()))
    with sqlite3.connect(scratch) as conn:
        conn.execute("UPDATE targets SET label=?, label_key=?", (label, label.lower()))
    path.write_bytes(lzma.compress(scratch.read_bytes(), preset=6))


def _label(materialization):
    with sqlite3.connect(materialization.db_path) as conn:
        return conn.execute("SELECT label FROM targets").fetchone()[0]


def _checkpoint(tmp_path):
    lab = Lab(tmp_path)
    project = lab.project("source")
    goal(project, "Alpha")
    checkpoint = lab.publish(project)
    return lab, project, checkpoint


@pytest.mark.parametrize("fresh_handle", [False, True])
def test_cached_database_changes_settle_and_rebuild_without_displacing_readers(
    tmp_path, monkeypatch, fresh_handle
):
    lab, project, checkpoint = _checkpoint(tmp_path)
    first = materialize(lab.origin, checkpoint, project.paths)
    old_reader = materialization_store(Path(first.root))
    old_reader.list_targets()
    original = lab.origin.database_path(checkpoint).read_bytes()
    _change_label(lab.origin, checkpoint, tmp_path / "changed.db")
    handle = OriginStore(lab.origin.root) if fresh_handle else lab.origin
    clock = {"seconds": 0}
    monkeypatch.setattr(discovery, "utc_now", lambda: f"2026-10-03T01:00:{clock['seconds']:02d}Z")
    with pytest.raises(CheckpointIncompleteError):
        materialize(handle, checkpoint, project.paths)
    clock["seconds"] = 31
    second = materialize(handle, checkpoint, project.paths)
    assert second.database_modified and _label(second) == "Bravo"
    assert first.root != second.root and _label(first) == "Alpha"
    assert old_reader.list_targets()[0]["label"] == "Alpha"
    cache.evict_materializations(project.paths, lab.origin.identity().origin_id, keep=0)
    assert Path(first.root).is_dir() and Path(second.root).is_dir()

    # A fresh process continues a settled source observation and uses the same
    # disk cache; restoring the original bytes clears its modified warning.
    record = project.paths.openphysics_dir / "sharing" / "verified.jsonl"
    persisted = OriginStore(lab.origin.root, verified=record)
    clock["seconds"] = 0
    assert discovery.classify_checkpoint(persisted, checkpoint).state == "arriving"
    clock["seconds"] = 31
    assert discovery.classify_checkpoint(persisted, checkpoint).database_modified
    fresh = materialize(OriginStore(lab.origin.root, verified=record), checkpoint, project.paths)
    assert fresh.root == second.root and fresh.database_modified
    lab.origin.database_path(checkpoint).write_bytes(original)
    restored = materialize(handle, checkpoint, project.paths)
    assert not restored.database_modified and _label(restored) == "Alpha"
    assert Path(second.root).is_dir()

    # Earlier generations become disposable only after their leases lapse.
    old = Path(first.root)
    age = cache.time.time() - cache._LEASE_SECONDS - 5
    os.utime(old, (age, age))
    cache.evict_materializations(project.paths, lab.origin.identity().origin_id, keep=0)
    assert not old.exists() and Path(second.root).is_dir()


def test_cached_verified_database_rewritten_at_same_size_and_mtime_is_rechecked(tmp_path, monkeypatch):
    lab, project, checkpoint = _checkpoint(tmp_path)
    first = materialize(lab.origin, checkpoint, project.paths)
    path = lab.origin.database_path(checkpoint)
    stat = path.stat()
    path.write_bytes(b"x" * stat.st_size)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    clock = {"seconds": 0}
    monkeypatch.setattr(discovery, "utc_now", lambda: f"2026-10-03T01:00:{clock['seconds']:02d}Z")
    with pytest.raises(CheckpointIncompleteError):
        materialize(lab.origin, checkpoint, project.paths)
    clock["seconds"] = 31
    with pytest.raises(CheckpointInvalidError):
        materialize(lab.origin, checkpoint, project.paths)
    assert _label(first) == "Alpha"


@pytest.mark.parametrize("header_format", ["<32s32sQq", "<32s32sQqQq"])
def test_legacy_database_verification_header_is_a_cache_miss(tmp_path, monkeypatch, header_format):
    lab, project, checkpoint = _checkpoint(tmp_path)
    record = tmp_path / "records" / "verified.jsonl"
    handle = OriginStore(lab.origin.root, verified=record)
    assert discovery.classify_checkpoint(handle, checkpoint).state == "complete"
    objects = record.parent / f"{checkpoint}.objects"
    held = objects.read_bytes()
    stat = lab.origin.database_path(checkpoint).stat()
    signature = [
        hashlib.sha256(str(lab.origin.root.absolute()).encode()).digest(),
        bytes.fromhex(lab.origin.read_checkpoint(checkpoint).manifest.database.hash),
        stat.st_size, stat.st_mtime_ns,
    ]
    if header_format == "<32s32sQqQq":
        signature.extend((stat.st_ino, stat.st_ctime_ns))
    objects.write_bytes(struct.pack(header_format, *signature) + held.partition(b"\n")[2])
    fresh = OriginStore(lab.origin.root, verified=record)
    real = fresh.copy_database
    copies = []

    def copy(*args, **kwargs):
        copies.append(True)
        return real(*args, **kwargs)

    monkeypatch.setattr(fresh, "copy_database", copy)
    assert discovery.classify_checkpoint(fresh, checkpoint).state == "complete"
    assert copies == [True]
    assert objects.read_bytes() == held


def test_fresh_handle_does_not_reuse_an_old_arrivals_database_settle_time(tmp_path, monkeypatch):
    lab, project, checkpoint = _checkpoint(tmp_path)
    path = lab.origin.database_path(checkpoint)
    stat = path.stat()
    path.write_bytes(b"x" * stat.st_size)
    clock = {"seconds": 0}
    monkeypatch.setattr(discovery, "utc_now", lambda: f"2026-10-03T01:00:{clock['seconds']:02d}Z")
    previous = discovery.classify_checkpoint(lab.origin, checkpoint)
    assert previous.state == "arriving"
    rewritten = path.stat()
    path.write_bytes(b"y" * rewritten.st_size)
    os.utime(path, ns=(rewritten.st_atime_ns, rewritten.st_mtime_ns))
    clock["seconds"] = 31
    fresh = OriginStore(lab.origin.root)
    current = discovery.classify_checkpoint(fresh, checkpoint, previous=previous)
    assert current.state == "arriving"
    assert current.unverified[0].first_seen_at == "2026-10-03T01:00:31Z"


@pytest.mark.parametrize("boundary", ["reuse", "copy", "place"])
def test_source_changes_during_materialization_cannot_return_a_stale_result(tmp_path, monkeypatch, boundary):
    lab, project, checkpoint = _checkpoint(tmp_path)
    if boundary == "reuse":
        materialize(lab.origin, checkpoint, project.paths)
        real = cache._reuse

        def reuse(*args):
            answer = real(*args)
            _change_label(lab.origin, checkpoint, tmp_path / "change.db")
            return answer

        monkeypatch.setattr(cache, "_reuse", reuse)
    elif boundary == "copy":
        real = lab.origin.copy_database

        def copy(*args, **kwargs):
            if not kwargs.get("remembered", True):
                _change_label(lab.origin, checkpoint, tmp_path / "change.db")
            return real(*args, **kwargs)

        monkeypatch.setattr(lab.origin, "copy_database", copy)
    else:
        real = cache._place

        def place(*args):
            result = real(*args)
            _change_label(lab.origin, checkpoint, tmp_path / "change.db")
            return result

        monkeypatch.setattr(cache, "_place", place)
    with pytest.raises(CheckpointIncompleteError):
        materialize(lab.origin, checkpoint, project.paths)
    cache_root = project.paths.openphysics_dir / "sharing" / "cache"
    assert not list(cache_root.rglob(".build-*"))


def test_two_builders_of_the_same_source_generation_return_one_complete_cache(tmp_path, monkeypatch):
    lab, project, checkpoint = _checkpoint(tmp_path)
    real = cache._build
    ready = threading.Barrier(2)

    def build(*args):
        result = real(*args)
        ready.wait(timeout=5)
        return result

    monkeypatch.setattr(cache, "_build", build)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(materialize, OriginStore(lab.origin.root), checkpoint, project.paths) for _ in range(2)]
        results = [future.result(timeout=10) for future in futures]
    assert results[0].root == results[1].root
    assert [_label(result) for result in results] == ["Alpha", "Alpha"]
    assert not list(Path(results[0].root).parent.glob(".build-*"))


@pytest.mark.parametrize("hard_links", [True, False], ids=["link", "exclusive-rename"])
def test_concurrent_origin_creation_publishes_exactly_one_immutable_identity(tmp_path, monkeypatch, hard_links):
    folder = tmp_path / "origin"
    ready = threading.Barrier(2)
    real = origin_module.os.link

    def publish(source, destination):
        if destination.name == origin_module.ORIGIN_FILE_NAME:
            ready.wait(timeout=5)
        if not hard_links:
            raise OSError(errno.EOPNOTSUPP, "links unavailable")
        return real(source, destination)

    monkeypatch.setattr(origin_module.os, "link", publish)

    def create(label):
        try:
            return OriginStore.create(folder, label=label, audience="collaborators").identity()
        except ConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(create, label) for label in ("Ada", "Grace")]
        outcomes = [future.result(timeout=10) for future in futures]
    winners = [outcome for outcome in outcomes if outcome is not None]
    assert len(winners) == 1 and OriginStore(folder).identity() == winners[0]
    assert not list(folder.glob(".*.tmp"))


def test_origin_creation_failure_cleans_temporary_file_and_never_replaces_identity(tmp_path, monkeypatch):
    folder = tmp_path / "origin"

    def unavailable(*args):
        raise OSError(errno.EOPNOTSUPP, "links unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(origin_module.os, "link", unavailable)
        patch.setattr(origin_module, "_rename_exclusive", unavailable)
        with pytest.raises(OSError):
            OriginStore.create(folder, label="Ada", audience="collaborators")
    assert not (folder / origin_module.ORIGIN_FILE_NAME).exists()
    assert not list(folder.glob(".*.tmp"))

    def failed_sync(directory):
        raise OSError(errno.EIO, "directory sync failed")

    with monkeypatch.context() as patch:
        patch.setattr(origin_module, "_fsync_directory", failed_sync)
        with pytest.raises(OSError):
            OriginStore.create(folder, label="Ada", audience="collaborators")
    identity = OriginStore(folder).identity()
    with pytest.raises(ConflictError):
        OriginStore.create(folder, label="Grace", audience="collaborators")
    assert OriginStore(folder).identity() == identity
    assert not list(folder.glob(".*.tmp"))


def test_foreign_checkpoint_is_refused_before_reads_or_history_participation(tmp_path):
    first = Share(tmp_path / "first")
    source = first.workspace("source")
    goal(source, "Alpha")
    checkpoint = first.push(source)
    second = Share(tmp_path / "second")
    receiver = second.workspace("receiver")
    shutil.copytree(first.origin.database_path(checkpoint).parent, second.origin.database_path(checkpoint).parent)
    shutil.copytree(first.origin.root / "objects", second.origin.root / "objects", dirs_exist_ok=True)
    manifest = first.origin.read_checkpoint(checkpoint).manifest
    assert discovery.classify_checkpoint(second.origin, checkpoint).state == "invalid"
    for read in (
        lambda: second.origin.read_checkpoint(checkpoint),
        lambda: materialize(second.origin, checkpoint, receiver.paths),
        lambda: second.preview_pull(receiver, checkpoint),
        lambda: second.origin.write_checkpoint(manifest),
    ):
        with pytest.raises(CheckpointInvalidError, match="containing origin"):
            read()
    assert not second.draft(receiver).pending_sources
    published = second.push(receiver)
    assert second.origin.read_checkpoint(published).manifest.provenance == ()


@pytest.mark.parametrize("policy,family", [("buildable", literature_entry.FAMILY), ("do_not_build", restricted_literature_entry.FAMILY)])
def test_snapshot_serializes_every_note_beyond_the_listing_page(workspace, origin_store, publish, policy, family):
    paper = workspace.upsert_paper_metadata({"doi": "10.1000/all-notes", "title": "Notes", "build_policy": policy}, actor="human")
    sample = workspace.insert_paper_note(paper_id=paper["paper_id"], author_role="digester", file_path="literature/notes/0.md", note_id="note-00000")
    with workspace._write_transaction() as conn:
        conn.executemany("INSERT INTO paper_notes (note_id,paper_id,author_role,author_user,file_path,target_id,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)", [
            (f"note-{i:05}", sample["paper_id"], sample["author_role"], sample["author_user"], f"literature/notes/{i}.md", None, sample["created_at"], sample["updated_at"])
            for i in range(1, 10001)
        ])
    payload = family.serialize(CaptureContext(store=workspace, paths=workspace.paths), "doi:10.1000/all-notes")
    assert len(payload["notes"]) == 10001
    assert payload["notes"][-1]["note_id"] == "note-10000"
    assert len(workspace.list_paper_notes(paper_id=paper["paper_id"])) == 100
    scope = () if policy == "buildable" else ("restricted_literature",)
    checkpoint = publish(CaptureContext(store=workspace, paths=workspace.paths, scope=scope))
    restored = materialize(origin_store, checkpoint, workspace.paths)
    reader = materialization_store(Path(restored.root))
    restored_payload = family.serialize(CaptureContext(store=reader, paths=reader.paths, scope=scope), "doi:10.1000/all-notes")
    assert restored_payload["notes"] == payload["notes"]


def test_empty_closed_directory_existence_changes_signature_and_refreshes_apply(tmp_path):
    share = Share(tmp_path)
    source = share.workspace("source")
    goal(source, "Alpha")
    checkpoint = share.push(source)
    receiver = share.workspace("receiver")
    relative = ".openphysics/record/calculations/round.0_R1"
    receiver.upsert_communication(kind="report", role_set="analyst", payload={"artifacts": [{"kind": "record_dir", "ref": relative}]})
    before = workspace_signature(receiver, receiver.paths, ())
    preview = share.preview_pull(receiver, checkpoint)
    directory = receiver.paths.root / relative
    directory.mkdir(parents=True)
    after = workspace_signature(receiver, receiver.paths, ())
    assert before != after
    assert len(record_directory.FAMILY.plans(CaptureContext(store=receiver, paths=receiver.paths))) == 1
    refreshed = operations.apply_preview(receiver, receiver.paths, preview)
    assert refreshed is not None and refreshed.preview_id != preview.preview_id
    assert not share.draft(receiver).pending_sources
    assert directory.is_dir()
    directory.rmdir()
    assert workspace_signature(receiver, receiver.paths, ()) == before
