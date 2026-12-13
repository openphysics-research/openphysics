"""Focused regressions for discovery economies and immutable identity recovery."""

from __future__ import annotations

import errno
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from openphysics.errors import ConflictError, OriginUnavailableError
from openphysics.oscompat import file_versions
from openphysics.sharing import discovery, operations
from openphysics.sharing import materialize as cache
from openphysics.sharing import origin as origin_module
from openphysics.sharing.canonical import canonical_json
from openphysics.sharing.materialize import materialize
from openphysics.sharing.origin import OriginStore
from openphysics.sharing_surface import SharingSurface

from install_lab import Share
from sharing_lab import goal


def _published(tmp_path, *, audience="collaborators"):
    share = Share(tmp_path, audience=audience)
    source = share.workspace("source")
    goal(source, "Alpha")
    return share, source, share.push(source)


@pytest.mark.parametrize("fallback", [False, True], ids=["native-token", "content-token"])
def test_a_warm_scan_checks_each_source_once_without_reopening_origin_json(tmp_path, monkeypatch, fallback):
    share, _, checkpoint = _published(tmp_path)
    manifest = share.origin.read_checkpoint(checkpoint).manifest
    for number in range(12):
        extra = replace(manifest, collaborator_name=f"Collaborator {number}")
        name = share.origin.write_checkpoint(extra)
        share.origin.write_database(name, share.origin.database_path(checkpoint), extra.database)
    if fallback:
        monkeypatch.setattr(file_versions, "_WINDOWS_CREATION_TIME", True)
        monkeypatch.setattr(file_versions, "_windows_change_time", lambda descriptor: 0)
    handle = OriginStore(share.origin.root)
    assert len(discovery.scan_origin(handle)) == 13
    opened = []
    versions = []
    real_open = origin_module.open_regular
    real_key = origin_module.file_key

    def open_file(path):
        if Path(path).name == origin_module.ORIGIN_FILE_NAME:
            opened.append(path)
        return real_open(path)

    def version(read, source=None):
        if isinstance(source, Path) and source.name in {
            origin_module.CHECKPOINT_FILE_NAME, origin_module.DATABASE_FILE_NAME,
        }:
            versions.append(source)
        return real_key(read, source)

    monkeypatch.setattr(origin_module, "open_regular", open_file)
    monkeypatch.setattr(origin_module, "file_key", version)
    assert all(arrival.state == "complete" for arrival in discovery.scan_origin(handle).values())
    assert opened == []
    assert len(versions) == 26 and len(set(versions)) == 26


@pytest.mark.parametrize("fallback", [False, True], ids=["native-token", "content-token"])
def test_restoring_containing_origin_invalidates_its_foreign_manifest_memo(tmp_path, monkeypatch, fallback):
    share, _, checkpoint = _published(tmp_path / "first")
    other = OriginStore.create(tmp_path / "other", label="Other", audience="collaborators")
    identity_path = share.origin.root / origin_module.ORIGIN_FILE_NAME
    original = identity_path.read_bytes()
    changed = json.loads(original)
    changed["origin_id"] = other.identity().origin_id
    foreign = canonical_json(changed)
    assert len(foreign) == len(original)
    before = identity_path.stat()
    if fallback:
        monkeypatch.setattr(file_versions, "_WINDOWS_CREATION_TIME", True)
        monkeypatch.setattr(file_versions, "_windows_change_time", lambda descriptor: 0)
    assert discovery.classify_checkpoint(share.origin, checkpoint).state == "complete"
    identity_path.write_bytes(foreign)
    os.utime(identity_path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert discovery.classify_checkpoint(share.origin, checkpoint).state == "invalid"
    identity_path.write_bytes(original)
    os.utime(identity_path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert discovery.classify_checkpoint(share.origin, checkpoint).state == "complete"


def test_a_database_read_permission_failure_is_named_while_discovery_keeps_arriving(tmp_path, monkeypatch):
    share, source, checkpoint = _published(tmp_path)
    handle = OriginStore(share.origin.root)
    path = handle.database_path(checkpoint)
    real = origin_module.open_regular

    def unreadable(current):
        if Path(current) == path:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real(current)

    monkeypatch.setattr(origin_module, "open_regular", unreadable)
    assert discovery.classify_checkpoint(handle, checkpoint).state == "arriving"
    with pytest.raises(OriginUnavailableError, match="Permission denied") as caught:
        materialize(handle, checkpoint, source.paths)
    assert str(path) in str(caught.value)


def test_restore_installs_the_snapshot_it_read_even_if_origin_changes_after_preview(tmp_path, monkeypatch):
    share, _, checkpoint = _published(tmp_path, audience="personal")
    destination = share.workspace("destination")
    real = operations.preview_move_base

    def then_changed(*args, **kwargs):
        preview = real(*args, **kwargs)
        share.origin.database_path(checkpoint).write_bytes(b"later invalid database")
        return preview

    monkeypatch.setattr(operations, "preview_move_base", then_changed)
    operations.restore_workspace(destination, destination.paths, share.origin.root, checkpoint)
    assert [row["label"] for row in destination.list_targets()] == ["Alpha"]


def test_a_cache_suffix_collision_preserves_a_leased_materialization(tmp_path, monkeypatch):
    share, source, checkpoint = _published(tmp_path)
    monkeypatch.setattr(cache, "object_hash", lambda raw: "a" * 64)
    first = materialize(share.origin, checkpoint, source.paths)
    path = share.origin.database_path(checkpoint)
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1))
    with pytest.raises(ConflictError, match="still reads its earlier version"):
        materialize(share.origin, checkpoint, source.paths)
    assert Path(first.db_path).is_file()


def test_malformed_identity_during_discovery_is_an_unavailable_origin(tmp_path, monkeypatch):
    share, source, _ = _published(tmp_path)
    surface = SharingSurface(source, source.paths)
    real = discovery.scan_origin

    def then_malformed(handle, **kwargs):
        (handle.root / origin_module.ORIGIN_FILE_NAME).write_bytes(b"malformed")
        return real(handle, **kwargs)

    monkeypatch.setattr("openphysics.sharing_surface.scan_origin", then_malformed)
    surface.discovery_pass()
