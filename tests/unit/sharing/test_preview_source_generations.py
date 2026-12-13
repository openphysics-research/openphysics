"""A held proposal applies only the source generations its plan was read from."""

from __future__ import annotations

import errno
import json
import lzma
import shutil
import sqlite3
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from openphysics.errors import (
    CheckpointIncompleteError,
    CheckpointInvalidError,
    DatabaseModifiedError,
    OriginUnavailableError,
)
from openphysics.sharing import bookkeeping, diff, discovery, operations
from openphysics.sharing import origin as origin_module
from openphysics.sharing.canonical import canonical_json
from openphysics.sharing.materialize import materialize

from install_lab import Share, node_rows
from sharing_lab import goal, node, uid


@pytest.fixture()
def clock(monkeypatch):
    now = {"seconds": 0}
    start = datetime(2026, 10, 3, tzinfo=UTC)
    monkeypatch.setattr(
        discovery, "utc_now",
        lambda: (start + timedelta(seconds=now["seconds"])).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    return now


def _published(tmp_path):
    share = Share(tmp_path)
    publisher = share.workspace("publisher")
    g = goal(publisher, "G")
    node(publisher, "X", "x0", g)
    first = share.push(publisher)
    node(publisher, "X", "x1", g, update=True)
    second = share.push(publisher)
    return share, publisher, g, first, second


def _settle(share, receiver, checkpoint, clock):
    origin = bookkeeping.open_origin(receiver, share.origin_id)
    with pytest.raises(CheckpointIncompleteError, match="still arriving"):
        materialize(origin, checkpoint, receiver.paths)
    clock["seconds"] += discovery._ARRIVAL_SETTLE_SECONDS


@pytest.mark.parametrize("operation", ["pull", "move_base"])
@pytest.mark.parametrize("old_consent", [False, True])
def test_changed_target_refreshes_before_install_and_requires_fresh_consent(
    tmp_path, clock, operation, old_consent
):
    share, _, _, first, selected = _published(tmp_path)
    receiver = share.workspace("receiver")
    preview = getattr(share, f"preview_{operation}")(receiver, selected)
    draft = share.draft(receiver)
    shutil.copyfile(share.origin.database_path(first), share.origin.database_path(selected))
    _settle(share, receiver, selected, clock)

    refreshed = operations.apply_preview(
        receiver, receiver.paths, preview, load_modified=old_consent
    )

    assert refreshed is not None and refreshed.preview_id != preview.preview_id
    assert refreshed.database_modified and not preview.database_modified
    assert refreshed.materializations[selected].source_key != preview.materializations[selected].source_key
    assert node_rows(receiver) == {} and share.draft(receiver) == draft
    assert receiver.get_sharing_install_state() is None
    with pytest.raises(DatabaseModifiedError):
        operations.apply_preview(receiver, receiver.paths, refreshed)
    assert operations.apply_preview(receiver, receiver.paths, refreshed, load_modified=True) is None
    assert node_rows(receiver)["X"]["content"] == "x0"


@pytest.mark.parametrize("operation", ["pull", "move_base"])
def test_changed_comparison_or_base_refreshes_even_with_unchanged_target(
    tmp_path, clock, operation
):
    share, publisher, g, first, base = _published(tmp_path)
    receiver = share.workspace("receiver")
    getattr(share, operation)(receiver, base)
    node(publisher, "X", "x2", g, update=True)
    selected = share.push(publisher)
    preview = getattr(share, f"preview_{operation}")(receiver, selected)
    assert base in preview.materializations
    shutil.copyfile(share.origin.database_path(first), share.origin.database_path(base))
    _settle(share, receiver, base, clock)

    refreshed = operations.apply_preview(receiver, receiver.paths, preview)

    assert refreshed is not None and refreshed.preview_id != preview.preview_id
    assert refreshed.materializations[base].source_key != preview.materializations[base].source_key
    assert refreshed.materializations[selected].source_key == preview.materializations[selected].source_key
    assert refreshed.modified_reads == (base,) and not refreshed.database_modified
    assert node_rows(receiver)["X"]["content"] == "x1"
    assert receiver.get_sharing_install_state() is None


@pytest.mark.parametrize("source", ["target", "comparison"])
@pytest.mark.parametrize("answer", ["workspace", "keep_both"])
def test_source_refresh_keeps_only_answers_with_the_same_held_payloads(tmp_path, clock, monkeypatch, source, answer):
    share = Share(tmp_path)
    publisher = share.workspace("publisher")
    g = goal(publisher, "G")
    node(publisher, "X", "x0", g)
    node(publisher, "Y", "y0", g)
    first = share.push(publisher)
    receiver = share.workspace("receiver")
    share.pull(receiver, first)
    for label in ("X", "Y"):
        node(publisher, label, f"{label.lower()} theirs", g, update=True)
        node(receiver, label, f"{label.lower()} ours", g, update=True)
    selected = share.push(publisher)
    preview = share.preview_pull(receiver, selected)
    x, y = (f"unit:node:{uid(receiver, label)}" for label in ("X", "Y"))
    assert set(preview.plan.unresolved) == {x, y}
    kept = {x: answer}
    if answer == "keep_both":
        preview = operations.resolve_preview(receiver, receiver.paths, preview, {x: answer})
        label = f"label:node:{uid(receiver, 'X')}@{preview.plan.sources[0]}"
        kept[label] = "X_theirs"
        preview = operations.resolve_preview(receiver, receiver.paths, preview, kept)
        assert any(choice.unit.unit_id != uid(receiver, "X") for choice in preview.plan.choices.values() if choice.kind == "label")
    if source == "target":
        node(publisher, "Y", "y changed source", g, update=True)
        later = share.push(publisher)
        changed = selected
        shutil.copyfile(share.origin.database_path(later), share.origin.database_path(changed))
    else:
        changed = first
        path = share.origin.database_path(first)
        editing = tmp_path / "edited-comparison.db"
        editing.write_bytes(lzma.decompress(path.read_bytes()))
        with sqlite3.connect(editing) as connection:
            connection.execute("UPDATE nodes SET content = ? WHERE label = 'Y'", ("y changed source",))
        path.write_bytes(lzma.compress(editing.read_bytes()))
    _settle(share, receiver, changed, clock)
    reads = Counter()
    real_read = diff._state_payloads

    def reading(state):
        reads[(state.context.store.paths.db_path.resolve(), state.context.scope)] += 1
        return real_read(state)

    monkeypatch.setattr(diff, "_state_payloads", reading)

    refreshed = operations.apply_preview(
        receiver, receiver.paths, preview, {x: answer, y: "workspace"}, load_modified=True
    )

    assert refreshed is not None and refreshed.database_modified == (source == "target")
    assert dict(refreshed.choices) == kept
    assert refreshed.plan.unresolved == (y,)
    assert len(reads) == 3 and set(reads.values()) == {1}
    assert node_rows(receiver)["Y"]["content"] == "y ours"


@pytest.mark.parametrize("source", ["target", "comparison"])
@pytest.mark.parametrize("failure", ["unreadable", "invalid"])
def test_apply_refuses_named_bad_current_sources_without_installing(
    tmp_path, clock, monkeypatch, source, failure
):
    share, _, _, first, selected = _published(tmp_path)
    receiver = share.workspace("receiver")
    share.pull(receiver, first)
    preview = share.preview_pull(receiver, selected)
    path = share.origin.database_path(selected if source == "target" else first)
    draft = share.draft(receiver)
    if failure == "unreadable":
        path.write_bytes(path.read_bytes())
        real = origin_module.open_regular

        def unreadable(current):
            if Path(current) == path:
                raise PermissionError(errno.EACCES, "Permission denied", path)
            return real(current)

        monkeypatch.setattr(origin_module, "open_regular", unreadable)
        refusal = OriginUnavailableError
        message = "Permission denied"
    else:
        path.write_bytes(b"invalid compressed database")
        _settle(share, receiver, selected if source == "target" else first, clock)
        refusal = CheckpointInvalidError
        message = "database"

    with pytest.raises(refusal, match=message) as caught:
        operations.apply_preview(receiver, receiver.paths, preview, load_modified=True)

    if failure == "unreadable":
        assert str(path) in str(caught.value)
    assert node_rows(receiver)["X"]["content"] == "x0"
    assert share.draft(receiver) == draft and receiver.get_sharing_install_state() is None


def test_install_uses_the_exact_validated_copies_if_source_changes_after_validation(tmp_path, monkeypatch):
    share, _, _, first, selected = _published(tmp_path)
    receiver = share.workspace("receiver")
    share.pull(receiver, first)
    preview = share.preview_pull(receiver, selected)
    real_materialize = operations.materialize
    real_plan = operations._install_plan
    captured = {}

    def reading(origin, checkpoint, paths, **kwargs):
        assert checkpoint not in captured
        captured[checkpoint] = real_materialize(origin, checkpoint, paths, **kwargs)
        return captured[checkpoint]

    def after_validation(*args, **kwargs):
        assert set(captured) == set(preview.materializations)
        assert kwargs["materialization"] is captured[selected]
        assert args[2].materializations == captured
        share.origin.database_path(selected).write_bytes(b"changed after validation")
        share.origin.database_path(first).write_bytes(b"changed comparison after validation")
        return real_plan(*args, **kwargs)

    monkeypatch.setattr(operations, "materialize", reading)
    monkeypatch.setattr(operations, "_install_plan", after_validation)

    assert operations.apply_preview(receiver, receiver.paths, preview) is None
    assert node_rows(receiver)["X"]["content"] == "x1"


@pytest.mark.parametrize("change", ["identity", "folder"])
def test_origin_identity_fields_and_folder_binding_refresh_the_held_proposal(tmp_path, change):
    share, _, _, _, selected = _published(tmp_path)
    receiver = share.workspace("receiver")
    preview = share.preview_pull(receiver, selected)
    if change == "identity":
        path = share.origin.root / origin_module.ORIGIN_FILE_NAME
        payload = json.loads(path.read_bytes())
        payload["label"] = "Changed label"
        path.write_bytes(canonical_json(payload))
    else:
        folder = tmp_path / "rebound-origin"
        shutil.copytree(share.origin.root, folder)
        bookkeeping.attach_origin(receiver, share.origin.identity(), folder)

    refreshed = operations.apply_preview(receiver, receiver.paths, preview)

    assert refreshed is not None and refreshed.preview_id != preview.preview_id
    assert refreshed.materializations[selected].source_key != preview.materializations[selected].source_key
    assert refreshed.scope == preview.scope and refreshed.draft == preview.draft
    assert node_rows(receiver) == {} and receiver.get_sharing_install_state() is None
