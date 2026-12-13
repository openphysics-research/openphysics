"""Source-version and origin-bound history checks, with Windows stat emulation."""

from __future__ import annotations

import json
import lzma
import os
import shutil
import sqlite3
import zlib
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import pytest

from openphysics.errors import CheckpointIncompleteError
from openphysics.oscompat import file_versions
from openphysics.sharing import bookkeeping, discovery
from openphysics.sharing import SHARING_FORMAT_VERSION
from openphysics.sharing.canonical import canonical_json, object_hash
from openphysics.sharing import origin as origin_module
from openphysics.sharing.materialize import materialization_store, materialize
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.types import ProvenanceEntry
from openphysics.sharing_surface import SharingSurface

from install_lab import Share
from sharing_lab import goal


def _windows(monkeypatch, native):
    """Windows creation time stays fixed; mock kernel ChangeTime using ctime.

    The unavailable native path exercises the real full-content fallback.
    No global os.name/stat mutation changes the test filesystem's behavior.
    """
    monkeypatch.setattr(file_versions, "_WINDOWS_CREATION_TIME", True)
    monkeypatch.setattr(file_versions, "_windows_change_time", lambda fd: os.fstat(fd).st_ctime_ns if native else 0)
    real = origin_module.file_key

    def key(stat, source=None):
        creation = SimpleNamespace(
            st_dev=stat.st_dev, st_ino=stat.st_ino, st_size=stat.st_size,
            st_mtime_ns=stat.st_mtime_ns, st_ctime_ns=123456789,
        )
        return real(creation, source)

    monkeypatch.setattr(origin_module, "file_key", key)


def _stored_xz(raw):
    """One valid XZ stream whose length depends only on raw length.

    Uncompressed LZMA2 chunks avoid compressor-size luck without trailing
    padding or concatenated streams. Container layout follows the XZ spec:
    https://tukaani.org/xz/xz-file-format.txt (sections 2-4); LZMA2 controls
    1/2 store chunks, and 0 ends them. The standard decoder checks the result.
    """
    def crc(data):
        return zlib.crc32(data).to_bytes(4, "little")

    def variable(value):
        encoded = bytearray()
        while value >= 128:
            encoded.append((value & 127) | 128)
            value >>= 7
        encoded.append(value)
        return bytes(encoded)

    flags = b"\x00\x01"  # CRC32 check
    header = b"\xfd7zXZ\x00" + flags + crc(flags)
    block_header = b"\x02\x00\x21\x01\x00\x00\x00\x00"  # LZMA2, 4 KiB dictionary
    block_header += crc(block_header)
    chunks = bytearray()
    for offset in range(0, len(raw), 65536):
        chunk = raw[offset:offset + 65536]
        chunks.append(1 if offset == 0 else 2)
        chunks.extend((len(chunk) - 1).to_bytes(2, "big"))
        chunks.extend(chunk)
    chunks.append(0)
    unpadded_size = len(block_header) + len(chunks) + 4
    block = block_header + chunks + bytes(-len(chunks) % 4) + crc(raw)
    index = b"\x00\x01" + variable(unpadded_size) + variable(len(raw))
    index += bytes(-len(index) % 4)
    index += crc(index)
    footer = (len(index) // 4 - 1).to_bytes(4, "little") + flags
    stream = header + block + index + crc(footer) + footer + b"YZ"
    decoder = lzma.LZMADecompressor()
    assert decoder.decompress(stream) == raw and decoder.eof and decoder.unused_data == b""
    return stream


def _equal_length_checkpoint(share, checkpoint, scratch):
    """Publish the known old DB and return a valid equal-length changed DB."""
    original = lzma.decompress(share.origin.database_path(checkpoint).read_bytes())
    scratch.write_bytes(original)
    with closing(sqlite3.connect(scratch)) as conn:
        with conn:
            conn.execute("UPDATE targets SET label='Bravo', label_key='bravo'")
    modified = scratch.read_bytes()
    assert len(modified) == len(original)
    old, changed = _stored_xz(original), _stored_xz(modified)
    assert len(old) == len(changed) and old != changed
    old_file = scratch.with_suffix(".xz")
    old_file.write_bytes(old)
    manifest = share.origin.read_checkpoint(checkpoint).manifest
    manifest = replace(manifest, database=replace(manifest.database, hash=object_hash(old), size=len(old)))
    checkpoint = origin_module.checkpoint_id_for(manifest)
    share.origin.write_database(checkpoint, old_file, manifest.database)
    assert share.origin.write_checkpoint(manifest) == checkpoint
    return checkpoint, changed


def _replace_bytes_preserving_stat(path, contents):
    before = path.stat()
    path.write_bytes(contents)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (after.st_size, after.st_mtime_ns, after.st_ino) == (before.st_size, before.st_mtime_ns, before.st_ino)


def _label(materialization):
    with closing(sqlite3.connect(materialization.db_path)) as conn:
        return conn.execute("SELECT label FROM targets").fetchone()[0]


@pytest.mark.parametrize("native", [True, False], ids=["native-change-time", "content-fallback"])
def test_windows_same_size_and_mtime_rewrite_rebuilds_and_preserves_old_reader(tmp_path, monkeypatch, native):
    _windows(monkeypatch, native)
    share = Share(tmp_path)
    project = share.workspace("source")
    goal(project, "Alpha")
    checkpoint, changed = _equal_length_checkpoint(share, share.push(project), tmp_path / "change.db")
    record = tmp_path / "verified" / "verified.jsonl"
    handle = OriginStore(share.origin.root, verified=record)
    first = materialize(handle, checkpoint, project.paths)
    reader = materialization_store(first.root)
    assert reader.list_targets()[0]["label"] == "Alpha"
    path = handle.database_path(checkpoint)
    _replace_bytes_preserving_stat(path, changed)
    clock = {"seconds": 0}
    monkeypatch.setattr(discovery, "utc_now", lambda: f"2026-10-03T01:00:{clock['seconds']:02d}Z")

    # The long-lived complete classification and persisted verified database
    # record must both miss, and every reader starts a new settle window.
    with pytest.raises(CheckpointIncompleteError):
        materialize(handle, checkpoint, project.paths)
    with pytest.raises(CheckpointIncompleteError):
        materialize(OriginStore(handle.root, verified=record), checkpoint, project.paths)
    clock["seconds"] = 31
    second = materialize(OriginStore(handle.root, verified=record), checkpoint, project.paths)
    assert second.database_modified and _label(second) == "Bravo"
    assert first.root != second.root and _label(first) == "Alpha"
    assert reader.list_targets()[0]["label"] == "Alpha"
    assert materialize(handle, checkpoint, project.paths).root == second.root


@pytest.mark.parametrize("native", [True, False], ids=["native-change-time", "content-fallback"])
def test_windows_settle_records_and_failure_memos_restart_for_changed_bytes(tmp_path, monkeypatch, native):
    _windows(monkeypatch, native)
    share = Share(tmp_path)
    project = share.workspace("source")
    goal(project, "Alpha")
    checkpoint = share.push(project)
    path = share.origin.database_path(checkpoint)
    original = path.read_bytes()
    record = tmp_path / "verified" / "verified.jsonl"
    handle = OriginStore(share.origin.root, verified=record)
    _replace_bytes_preserving_stat(path, b"x" * len(original))
    clock = {"seconds": 0}
    monkeypatch.setattr(discovery, "utc_now", lambda: f"2026-10-03T01:{clock['seconds'] // 60:02d}:{clock['seconds'] % 60:02d}Z")
    assert discovery.classify_checkpoint(handle, checkpoint).state == "arriving"
    clock["seconds"] = 31
    assert discovery.classify_checkpoint(handle, checkpoint).state == "invalid"
    assert handle.database_fault(checkpoint) is not None
    previous_key = json.loads((record.parent / f"{checkpoint}.unverified").read_bytes())["key"]

    _replace_bytes_preserving_stat(path, b"y" * len(original))
    assert handle.database_fault(checkpoint) is None
    assert discovery.classify_checkpoint(handle, checkpoint).state == "arriving"
    renewed = discovery.classify_checkpoint(OriginStore(handle.root, verified=record), checkpoint)
    assert renewed.state == "arriving" and renewed.unverified[0].first_seen_at == "2026-10-03T01:00:31Z"
    observed = json.loads((record.parent / f"{checkpoint}.unverified").read_bytes())
    assert observed["version"] == 2 and observed["key"] != previous_key
    clock["seconds"] = 62
    assert discovery.classify_checkpoint(handle, checkpoint).state == "invalid"

    _replace_bytes_preserving_stat(path, original)
    assert discovery.classify_checkpoint(handle, checkpoint).state == "complete"

    manifest_path = handle.checkpoint_path(checkpoint)
    manifest = manifest_path.read_bytes()
    _replace_bytes_preserving_stat(manifest_path, b" " * len(manifest))
    assert discovery.classify_checkpoint(handle, checkpoint).state == "invalid"
    _replace_bytes_preserving_stat(manifest_path, manifest)
    assert discovery.classify_checkpoint(handle, checkpoint).state == "complete"


def test_verified_database_record_preserves_windows_128_bit_inode(tmp_path, monkeypatch):
    share = Share(tmp_path)
    project = share.workspace("source")
    goal(project, "Alpha")
    checkpoint = share.push(project)
    real = origin_module.file_key
    inode = 2**100 + 271

    def wide_key(stat, source=None):
        size, mtime, _, scheme, token = real(stat, source)
        return size, mtime, inode, scheme, token

    monkeypatch.setattr(origin_module, "file_key", wide_key)
    record = tmp_path / "verified" / "verified.jsonl"
    assert discovery.classify_checkpoint(OriginStore(share.origin.root, verified=record), checkpoint).state == "complete"
    header = json.loads((record.parent / f"{checkpoint}.objects").read_bytes().partition(b"\n")[0])
    assert header["version"] == 2 and header["signature"][3] == inode
    fresh = OriginStore(share.origin.root, verified=record)

    def no_copy(*args, **kwargs):
        pytest.fail("a matching wide-inode record should be reused")

    monkeypatch.setattr(fresh, "copy_database", no_copy)
    assert discovery.classify_checkpoint(fresh, checkpoint).state == "complete"


@pytest.mark.parametrize("native", [True, False], ids=["native-change-time", "content-fallback"])
@pytest.mark.parametrize("change", ["rewrite", "replace"])
def test_windows_copy_checks_open_file_and_current_path_versions(tmp_path, monkeypatch, native, change):
    _windows(monkeypatch, native)
    share = Share(tmp_path)
    project = share.workspace("source")
    goal(project, "Alpha")
    checkpoint = share.push(project)
    record = share.origin.read_checkpoint(checkpoint).manifest.database
    path = share.origin.database_path(checkpoint)
    before = path.stat()
    real = origin_module.Decompression.feed
    changed = False

    def feed(decompression, chunk):
        nonlocal changed
        real(decompression, chunk)
        if changed:
            return
        changed = True
        if change == "rewrite":
            _replace_bytes_preserving_stat(path, b"x" * before.st_size)
        else:
            replacement = path.with_suffix(".replacement")
            replacement.write_bytes(b"x" * before.st_size)
            os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
            os.replace(replacement, path)

    monkeypatch.setattr(origin_module.Decompression, "feed", feed)
    with pytest.raises(OSError):
        share.origin.copy_database(checkpoint, record, tmp_path / "copy.db", remembered=False)
    assert changed


@pytest.mark.parametrize("valid_first", [True, False], ids=["valid-primes-cache", "foreign-first"])
def test_one_surface_never_lists_foreign_ancestry_even_after_valid_cache(tmp_path, valid_first):
    first = Share(tmp_path / "first")
    source = first.workspace("source")
    goal(source, "Alpha")
    parent = first.push(source)
    child_manifest = replace(
        first.origin.read_checkpoint(parent).manifest,
        created_at="2026-10-03T00:00:01Z",
        provenance=(ProvenanceEntry(source=parent, kind="full", scope=()),),
    )
    child = first.origin.write_checkpoint(child_manifest)
    first.origin.write_database(child, first.origin.database_path(parent), child_manifest.database)
    foreign = Share(tmp_path / "foreign")
    shutil.copytree(first.origin.database_path(child).parent, foreign.origin.database_path(child).parent)
    shutil.copytree(first.origin.root / "objects", foreign.origin.root / "objects", dirs_exist_ok=True)
    bookkeeping.attach_origin(source, foreign.origin.identity(), foreign.origin.root)
    surface = SharingSurface(source, source.paths)
    order = (first, foreign) if valid_first else (foreign, first)
    for share in order:
        row = next(row for row in surface.checkpoints(share.origin_id)["checkpoints"] if row["checkpoint_id"] == child)
        if share is first:
            assert row["arrival"] == "complete" and row["parents"] == [parent]
        else:
            assert row["arrival"] == "invalid" and row["parents"] is None
            assert row["collaborator_name"] is None
    # Repeated reads preserve both the valid cache and the foreign refusal.
    assert surface.checkpoint(first.origin_id, child)["parents"] == [parent]
    assert surface.checkpoint(foreign.origin_id, child)["parents"] is None


@pytest.mark.parametrize("valid_first", [True, False], ids=["valid-primes-cache", "foreign-first"])
@pytest.mark.parametrize("envelope", ["valid", "missing", "unknown", "invalid-shape"])
def test_future_listing_metadata_requires_a_known_containing_origin(tmp_path, valid_first, envelope):
    first = Share(tmp_path / "first")
    source = first.workspace("source")
    goal(source, "Alpha")
    base = first.push(source)
    payload = json.loads(first.origin.checkpoint_path(base).read_bytes())
    payload["format_version"] = SHARING_FORMAT_VERSION + 1
    if envelope == "missing":
        del payload["origin"]
    elif envelope == "unknown":
        payload["origin"] = "origin-unknown"
    elif envelope == "invalid-shape":
        payload["origin"] = {"id": first.origin_id}
    raw = canonical_json(payload)
    checkpoint = object_hash(raw)
    foreign = Share(tmp_path / "foreign")
    for share in (first, foreign):
        path = share.origin.checkpoint_path(checkpoint)
        path.parent.mkdir(parents=True)
        path.write_bytes(raw)
    bookkeeping.attach_origin(source, foreign.origin.identity(), foreign.origin.root)
    surface = SharingSurface(source, source.paths)

    def check(share, row):
        # Future format remains unsupported; envelope validation restricts
        # listing metadata without changing classification priority.
        assert row["arrival"] == "unsupported" and row["parents"] is None
        if share is first and envelope == "valid":
            assert row["collaborator_name"] == payload["collaborator_name"]
            assert row["created_at"] == payload["created_at"]
            assert row["created_with"] == payload["created_with"]
        else:
            assert row["collaborator_name"] is None
            assert row["created_at"] is None and row["created_with"] is None

    for share in ((first, foreign) if valid_first else (foreign, first)):
        row = next(row for row in surface.checkpoints(share.origin_id)["checkpoints"] if row["checkpoint_id"] == checkpoint)
        check(share, row)
    for share in (first, foreign):
        check(share, surface.checkpoint(share.origin_id, checkpoint))
