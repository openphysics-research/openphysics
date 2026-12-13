"""Checkpoint notes, per sharing.md §"Checkpoint notes", §`origin.py`,
§`discovery.py` and §`publish.py`.

A note is a label and a message beside a checkpoint in its origin, each with the
time it was last set and the collaborator name that set it. It is the user's
convenience: nothing hashes, classifies or plans on it, a damaged or missing
note reads as the empty note, and the Push writes its own once the checkpoint
file exists.
"""

from __future__ import annotations

import builtins
import json
import os
import pathlib
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

from openphysics.errors import NotFoundError, OriginUnavailableError, ValidationError
from openphysics.sharing import bookkeeping, publish
from openphysics.sharing.discovery import note_signatures, scan_origin
from openphysics.sharing.origin import (
    NOTES_DIRNAME,
    OriginStore,
    note_from_json,
    note_to_json,
)
from openphysics.sharing.publish import prepare_push, publish_attempt, recover_push
from openphysics.sharing.types import CheckpointNote
from openphysics.store import OpenPhysicsStore

import checkpoint_lab
from read_spies import counting_reads, named_pipe, returns_within


EMPTY = CheckpointNote()


@pytest.fixture()
def origin(tmp_path: Path) -> OriginStore:
    return OriginStore.create(tmp_path / "group", label="Group", audience="collaborators")


def _checkpoint(origin: OriginStore, token: str, *, created_at: str = "2026-09-27T10:00:00Z") -> str:
    """A complete checkpoint of one write-up file, written straight into the origin."""
    return checkpoint_lab.with_files(
        origin,
        {f"write-up/{token}.tex": token.encode()},
        origin=origin.identity().origin_id,
        created_at=created_at,
    )


# --- one handle, another, and a fresh process -----------------------------


def test_a_note_written_by_one_handle_is_read_by_another_and_a_fresh_process(
    origin: OriginStore,
) -> None:
    checkpoint = _checkpoint(origin, "c1")
    written = origin.set_note(
        checkpoint,
        collaborator_name="Ada",
        label="Two-loop check",
        message="Agrees to four digits.",
        at="2026-09-27T10:05:00Z",
    )

    other = OriginStore(origin.root)
    assert other.read_note(checkpoint) == written == CheckpointNote(
        label="Two-loop check",
        label_changed_at="2026-09-27T10:05:00Z",
        label_changed_by="Ada",
        message="Agrees to four digits.",
        message_changed_at="2026-09-27T10:05:00Z",
        message_changed_by="Ada",
    )

    script = (
        "import json, sys\n"
        "from dataclasses import asdict\n"
        "from pathlib import Path\n"
        "from openphysics.sharing.origin import OriginStore\n"
        "print(json.dumps(asdict(OriginStore(Path(sys.argv[1])).read_note(sys.argv[2]))))\n"
    )
    fresh = subprocess.run(
        [sys.executable, "-c", script, str(origin.root), checkpoint],
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(fresh.stdout) == asdict(written)


def test_the_last_write_wins(origin: OriginStore) -> None:
    checkpoint = _checkpoint(origin, "c1")
    origin.set_note(checkpoint, collaborator_name="Ada", label="First", at="2026-09-27T10:05:00Z")
    OriginStore(origin.root).set_note(
        checkpoint, collaborator_name="Grace", label="Second", at="2026-09-27T10:06:00Z"
    )

    note = origin.read_note(checkpoint)
    assert (note.label, note.label_changed_at, note.label_changed_by) == (
        "Second",
        "2026-09-27T10:06:00Z",
        "Grace",
    )


# --- the edit ---------------------------------------------------------------


def test_an_edit_of_one_field_leaves_the_other_as_it_stands(origin: OriginStore) -> None:
    checkpoint = _checkpoint(origin, "c1")
    origin.set_note(
        checkpoint,
        collaborator_name="Ada",
        label="Label",
        message="Message",
        at="2026-09-27T10:05:00Z",
    )

    edited = origin.set_note(
        checkpoint, collaborator_name="Grace", message="Revised", at="2026-09-28T08:00:00Z"
    )

    assert edited == CheckpointNote(
        label="Label",
        label_changed_at="2026-09-27T10:05:00Z",
        label_changed_by="Ada",
        message="Revised",
        message_changed_at="2026-09-28T08:00:00Z",
        message_changed_by="Grace",
    )
    assert origin.read_note(checkpoint) == edited


def test_an_empty_string_clears_a_field_and_records_the_clearing(origin: OriginStore) -> None:
    checkpoint = _checkpoint(origin, "c1")
    origin.set_note(checkpoint, collaborator_name="Ada", label="Label", at="2026-09-27T10:05:00Z")

    cleared = origin.set_note(
        checkpoint, collaborator_name="Grace", label="", at="2026-09-28T08:00:00Z"
    )

    assert (cleared.label, cleared.label_changed_at, cleared.label_changed_by) == (
        "",
        "2026-09-28T08:00:00Z",
        "Grace",
    )
    assert (cleared.message, cleared.message_changed_at, cleared.message_changed_by) == (
        "",
        None,
        None,
    )


def test_a_field_is_stripped_and_takes_the_time_now_by_default(origin: OriginStore) -> None:
    checkpoint = _checkpoint(origin, "c1")

    note = origin.set_note(checkpoint, collaborator_name="  Ada ", label="  Spaced\n")

    assert note.label == "Spaced"
    assert note.label_changed_by == "Ada"
    assert note.label_changed_at is not None
    assert note.label_changed_at.endswith("Z") and len(note.label_changed_at) == 20


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"collaborator_name": "Ada"}, ValidationError),
        ({"collaborator_name": "  ", "label": "x"}, ValidationError),
        ({"collaborator_name": "Ada", "label": 3}, ValidationError),
        ({"collaborator_name": "Ada", "message": ["x"]}, ValidationError),
    ],
)
def test_an_edit_that_names_nothing_or_no_one_is_refused(
    origin: OriginStore, kwargs: dict, error: type
) -> None:
    checkpoint = _checkpoint(origin, "c1")
    with pytest.raises(error):
        origin.set_note(checkpoint, **kwargs)
    assert not origin.note_path(checkpoint).exists()


def test_a_note_is_written_only_for_a_checkpoint_the_origin_holds(origin: OriginStore) -> None:
    with pytest.raises(NotFoundError):
        origin.set_note("a" * 64, collaborator_name="Ada", label="x")
    assert not (origin.root / NOTES_DIRNAME).exists()


def test_an_unavailable_origin_refuses_the_edit(origin: OriginStore, tmp_path: Path) -> None:
    checkpoint = _checkpoint(origin, "c1")
    os.rename(origin.root, tmp_path / "away")
    with pytest.raises(OriginUnavailableError):
        origin.set_note(checkpoint, collaborator_name="Ada", label="x")


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes through read-only modes")
def test_a_write_the_folder_refuses_is_an_unavailable_origin(origin: OriginStore) -> None:
    checkpoint = _checkpoint(origin, "c1")
    notes = origin.root / NOTES_DIRNAME
    notes.mkdir()
    notes.chmod(0o500)
    try:
        with pytest.raises(OriginUnavailableError):
            origin.set_note(checkpoint, collaborator_name="Ada", label="x")
    finally:
        notes.chmod(0o700)
    assert origin.read_note(checkpoint) == EMPTY


def test_the_note_is_written_whole_through_a_fsynced_temporary_sibling(
    origin: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkpoint = _checkpoint(origin, "c1")
    events: list[tuple] = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(descriptor: int) -> None:
        events.append(("fsync", os.readlink(f"/proc/self/fd/{descriptor}")))
        real_fsync(descriptor)

    def replace(source, destination) -> None:
        events.append(("replace", str(source), str(destination)))
        real_replace(source, destination)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    origin.set_note(checkpoint, collaborator_name="Ada", label="x")
    monkeypatch.undo()

    target = str(origin.note_path(checkpoint))
    (replaced,) = [event for event in events if event[0] == "replace"]
    temporary = replaced[1]
    assert replaced[2] == target
    assert Path(temporary).parent == Path(target).parent
    assert Path(temporary).name.startswith(f".{checkpoint}.json.")
    assert events.index(("fsync", temporary)) < events.index(replaced)
    assert events[-2:] == [("fsync", str(Path(target).parent)), ("fsync", str(origin.root))]
    assert sorted(path.name for path in Path(target).parent.iterdir()) == [f"{checkpoint}.json"]


# --- the empty note -----------------------------------------------------------


def test_a_checkpoint_with_no_note_reads_the_empty_note(origin: OriginStore) -> None:
    checkpoint = _checkpoint(origin, "c1")
    assert origin.read_note(checkpoint) == EMPTY
    assert asdict(EMPTY) == {
        "label": "",
        "label_changed_at": None,
        "label_changed_by": None,
        "message": "",
        "message_changed_at": None,
        "message_changed_by": None,
    }


def _written(**over) -> dict:
    payload = note_to_json(
        CheckpointNote(label="L", label_changed_at="2026-09-27T10:05:00Z", label_changed_by="Ada")
    )
    payload.update(over)
    return payload


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"{not json",
        b"\xff\xfe\x00",
        b"[1, 2]",
        b'"a string"',
        json.dumps(_written(format_version=2)).encode(),
        json.dumps(_written(format_version=True)).encode(),
        json.dumps(_written(format_version=1.0)).encode(),
        json.dumps({k: v for k, v in _written().items() if k != "format_version"}).encode(),
        json.dumps(_written(label=3)).encode(),
        json.dumps(_written(message=None)).encode(),
        json.dumps({k: v for k, v in _written().items() if k != "message_changed_by"}).encode(),
        json.dumps(_written(label_changed_at=20260927)).encode(),
        json.dumps(_written(label_changed_by=["Ada"])).encode(),
        b"[" * 100_000 + b"]" * 100_000,
        b'{"a":' * 50_000 + b"1" + b"}" * 50_000,
        b'{"format_version": ' + b"9" * 5_000 + b"}",
        json.dumps(_written(label="\ud800")).encode(),
        json.dumps(_written(label_changed_by="\udfff")).encode(),
    ],
    ids=[
        "empty",
        "unparseable",
        "not-utf8",
        "array",
        "string",
        "later-format",
        "boolean-format",
        "float-format",
        "no-format",
        "label-not-text",
        "message-null",
        "missing-key",
        "time-not-text",
        "name-not-text",
        "deep-array",
        "deep-object",
        "huge-number",
        "lone-surrogate-label",
        "lone-surrogate-name",
    ],
)
def test_a_note_file_that_does_not_decode_reads_as_the_empty_note(
    origin: OriginStore, raw: bytes
) -> None:
    checkpoint = _checkpoint(origin, "c1")
    path = origin.note_path(checkpoint)
    path.parent.mkdir()
    path.write_bytes(raw)

    assert origin.read_note(checkpoint) == EMPTY


@pytest.mark.parametrize(
    "time",
    [
        "yesterday",
        "2026-13-40T00:00:00Z",
        "2026-09-28 08:00:00Z",
        "2026-09-28T08:00:00Z\n",
        "2026-09-28T08:00:00+00:00",
        "2026-09-28T08:00:00.5Z",
        "٢٠٢٦-09-28T08:00:00Z",
        "",
    ],
)
def test_a_time_not_in_the_manifests_form_reads_as_its_field_never_set(
    origin: OriginStore, time: str
) -> None:
    """Only the field with the malformed time is unset, so a reader comparing
    a time with `created_at` compares timestamps only."""
    checkpoint = _checkpoint(origin, "c1")
    path = origin.note_path(checkpoint)
    path.parent.mkdir()
    path.write_text(
        json.dumps(
            _written(
                label_changed_at=time,
                message="M",
                message_changed_at="2026-09-28T08:00:00Z",
                message_changed_by="Grace",
            )
        ),
        encoding="utf-8",
    )

    assert origin.read_note(checkpoint) == CheckpointNote(
        message="M", message_changed_at="2026-09-28T08:00:00Z", message_changed_by="Grace"
    )


@pytest.mark.parametrize("field_name", ["label", "message", "collaborator_name"])
def test_text_that_does_not_encode_as_utf8_is_refused_at_the_edit(
    origin: OriginStore, field_name: str
) -> None:
    checkpoint = _checkpoint(origin, "c1")
    kwargs = {"collaborator_name": "Ada", "label": "L", field_name: "bad \ud800"}
    with pytest.raises(ValidationError):
        origin.set_note(checkpoint, **kwargs)
    assert not origin.note_path(checkpoint).exists()


def test_an_edit_over_a_damaged_note_starts_from_the_empty_note(origin: OriginStore) -> None:
    checkpoint = _checkpoint(origin, "c1")
    path = origin.note_path(checkpoint)
    path.parent.mkdir()
    path.write_bytes(b"{torn")

    note = origin.set_note(checkpoint, collaborator_name="Ada", message="m", at="2026-09-27T10:05:00Z")

    assert note == CheckpointNote(
        message="m", message_changed_at="2026-09-27T10:05:00Z", message_changed_by="Ada"
    )


def test_the_codec_round_trips_and_refuses_other_shapes() -> None:
    note = CheckpointNote(
        label="L",
        label_changed_at="2026-09-27T10:05:00Z",
        label_changed_by="Ada",
        message="",
        message_changed_at="2026-09-28T08:00:00Z",
        message_changed_by="Grace",
    )
    assert note_from_json(note_to_json(note)) == note
    assert note_to_json(note)["format_version"] == 1
    with pytest.raises(ValidationError):
        note_from_json(_written(format_version=2))


# --- conflict copies ----------------------------------------------------------


def test_a_conflict_copy_beside_a_note_is_ignored(origin: OriginStore) -> None:
    checkpoint = _checkpoint(origin, "c1")
    note = origin.set_note(checkpoint, collaborator_name="Ada", label="Ours", at="2026-09-27T10:05:00Z")
    notes = origin.root / NOTES_DIRNAME
    theirs = json.dumps(
        note_to_json(CheckpointNote(label="Theirs", label_changed_at="2026-09-27T11:00:00Z", label_changed_by="Grace"))
    )
    for name in (
        f"{checkpoint} (Grace's conflicted copy 2026-09-27).json",
        f"{checkpoint}.json.conflict",
        f"{checkpoint}-1.json",
        f".{checkpoint}.json.1a2b3c4d.tmp",
    ):
        (notes / name).write_text(theirs, encoding="utf-8")

    assert origin.read_note(checkpoint) == note
    assert set(note_signatures(origin)) == {checkpoint}


# --- discovery ----------------------------------------------------------------


def test_note_signatures_follow_the_note_files(origin: OriginStore) -> None:
    first = _checkpoint(origin, "c1")
    second = _checkpoint(origin, "c2", created_at="2026-09-27T11:00:00Z")
    assert note_signatures(origin) == {}

    origin.set_note(first, collaborator_name="Ada", label="one")
    before = note_signatures(origin)
    assert set(before) == {first}
    stat = origin.note_path(first).stat()
    assert before[first] == (stat.st_size, stat.st_mtime_ns)

    origin.set_note(second, collaborator_name="Ada", label="two")
    origin.set_note(first, collaborator_name="Grace", label="one, again")
    after = note_signatures(origin)
    assert set(after) == {first, second}
    assert after[first] != before[first]

    origin.note_path(second).unlink()
    assert set(note_signatures(origin)) == {first}


def test_note_signatures_are_none_where_notes_is_not_a_directory(origin: OriginStore) -> None:
    (origin.root / NOTES_DIRNAME).write_text("not a directory", encoding="utf-8")
    assert note_signatures(origin) is None


@pytest.mark.skipif(os.geteuid() == 0, reason="root lists and stats through any mode")
@pytest.mark.parametrize(
    "mode",
    [0o000, 0o600],
    ids=["cannot-be-listed", "entries-cannot-be-statted"],
)
def test_note_signatures_are_none_where_notes_cannot_be_read(
    origin: OriginStore, mode: int
) -> None:
    checkpoint = _checkpoint(origin, "c1")
    origin.set_note(checkpoint, collaborator_name="Ada", label="x")
    notes = origin.root / NOTES_DIRNAME
    notes.chmod(mode)
    try:
        assert note_signatures(origin) is None
    finally:
        notes.chmod(0o700)
    assert set(note_signatures(origin)) == {checkpoint}


def test_classification_reads_no_note(
    origin: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The arrival states are the same with notes of every kind beside the
    checkpoints, and a scan opens nothing under `notes/`."""
    complete = _checkpoint(origin, "c1")
    arriving = checkpoint_lab.put_database(
        origin,
        checkpoint_lab.file_rows(("write-up/c2.tex", "d" * 64)),
        origin=origin.identity().origin_id,
        collaborator_name="Grace",
        created_at="2026-09-27T11:00:00Z",
    )
    before = {name: arrival.state for name, arrival in scan_origin(OriginStore(origin.root)).items()}
    assert before == {complete: "complete", arriving: "arriving"}

    origin.set_note(complete, collaborator_name="Ada", label="note")
    notes = origin.root / NOTES_DIRNAME
    (notes / f"{arriving}.json").write_bytes(b"{torn")
    (notes / f"{'e' * 64}.json").write_text("{}", encoding="utf-8")
    (notes / f"{complete} (conflicted copy).json").write_text("[]", encoding="utf-8")

    def refuse(path: object) -> None:
        if NOTES_DIRNAME in Path(str(path)).parts:
            raise AssertionError(f"classification read a note: {path}")

    real_open, real_read_bytes = builtins.open, pathlib.Path.read_bytes

    def guarded_open(file, *args, **kwargs):
        refuse(file)
        return real_open(file, *args, **kwargs)

    def guarded_read_bytes(self):
        refuse(self)
        return real_read_bytes(self)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(pathlib.Path, "read_bytes", guarded_read_bytes)
    monkeypatch.setattr(OriginStore, "read_note", lambda self, checkpoint_id: pytest.fail("read_note"))

    after = {name: arrival.state for name, arrival in scan_origin(OriginStore(origin.root)).items()}
    assert after == before
    assert set(note_signatures(origin)) == {complete, arriving, "e" * 64}


# --- the Push's own note --------------------------------------------------------


@pytest.fixture()
def attached(workspace: OpenPhysicsStore, origin: OriginStore) -> OriginStore:
    bookkeeping.attach_origin(workspace, origin.identity(), origin.root)
    return origin


def _staged_note(store: OpenPhysicsStore, attempt_id: str) -> Path:
    return store.paths.openphysics_dir / "sharing" / "staging" / attempt_id / "note.json"


class _Stages:
    def __init__(self) -> None:
        self.names: list[str] = []

    def stage(self, name, *, done=None, total=None, detail=None) -> None:
        if not self.names or self.names[-1] != name:
            self.names.append(name)


def test_a_push_writes_its_label_and_message_as_the_note_at_its_created_at(
    workspace: OpenPhysicsStore, attached: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The preview is prepared well before its confirmation, and the note's
    fields take the manifest's time, not the confirmation's: a field later than
    `created_at` is one changed after the Push."""
    with monkeypatch.context() as patch:
        patch.setattr(publish, "utc_now", lambda: "2026-09-27T10:00:00Z")
        attempt = prepare_push(
            workspace,
            workspace.paths,
            attached,
            collaborator_name="Ada",
            scope=(),
            label="  Two-loop check ",
            message="Agrees to four digits.\n",
        )
    assert json.loads(_staged_note(workspace, attempt.attempt_id).read_bytes()) == {
        "label": "Two-loop check",
        "message": "Agrees to four digits.",
    }
    assert not attached.note_path(attempt.checkpoint_id).exists()

    stages = _Stages()
    checkpoint = publish_attempt(
        workspace, workspace.paths, attached, attempt.attempt_id, progress=stages
    )

    manifest = checkpoint.manifest
    assert manifest.created_at == "2026-09-27T10:00:00Z"
    note = OriginStore(attached.root).read_note(checkpoint.checkpoint_id)
    assert note == CheckpointNote(
        label="Two-loop check",
        label_changed_at=manifest.created_at,
        label_changed_by="Ada",
        message="Agrees to four digits.",
        message_changed_at=manifest.created_at,
        message_changed_by="Ada",
    )
    assert note.label_changed_at >= manifest.created_at
    assert note.message_changed_at >= manifest.created_at
    assert stages.names == [
        "confirming",
        "writing_objects",
        "verifying",
        "writing_checkpoint",
        "recording",
    ]
    assert workspace.get_sharing_publish_attempt(attempt.attempt_id)["state"] == "recorded"
    assert not _staged_note(workspace, attempt.attempt_id).parent.exists()


def test_a_push_with_only_a_label_leaves_the_message_unset(
    workspace: OpenPhysicsStore, attached: OriginStore
) -> None:
    attempt = prepare_push(
        workspace, workspace.paths, attached, collaborator_name="Ada", scope=(), label="L", message="  "
    )
    publish_attempt(workspace, workspace.paths, attached, attempt.attempt_id)

    note = attached.read_note(attempt.checkpoint_id)
    assert (note.label, note.label_changed_by) == ("L", "Ada")
    assert (note.message, note.message_changed_at, note.message_changed_by) == ("", None, None)


def test_a_push_without_a_label_or_message_writes_no_note(
    workspace: OpenPhysicsStore, attached: OriginStore
) -> None:
    attempt = prepare_push(
        workspace, workspace.paths, attached, collaborator_name="Ada", scope=(), label="", message=None
    )
    assert not _staged_note(workspace, attempt.attempt_id).exists()
    publish_attempt(workspace, workspace.paths, attached, attempt.attempt_id)

    assert not (attached.root / NOTES_DIRNAME).exists()
    assert attached.read_note(attempt.checkpoint_id) == EMPTY


def test_the_note_enters_no_hash(
    workspace: OpenPhysicsStore, attached: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two previews of one state at one moment, under different labels and
    messages, prepare the same checkpoint: the manifest carries neither."""
    monkeypatch.setattr(publish, "utc_now", lambda: "2026-09-27T10:00:00Z")
    labelled = prepare_push(
        workspace, workspace.paths, attached, collaborator_name="Ada", scope=(), label="A", message="one"
    )
    plain = prepare_push(workspace, workspace.paths, attached, collaborator_name="Ada", scope=())

    assert labelled.checkpoint_id == plain.checkpoint_id
    assert labelled.manifest == plain.manifest
    row = workspace.get_sharing_publish_attempt(labelled.attempt_id)
    assert '"A"' not in row["manifest_json"] and "one" not in row["manifest_json"]


@pytest.mark.parametrize("label", [3, "bad \ud800"], ids=["a-number", "lone-surrogate"])
def test_a_push_label_that_is_not_text_is_refused(
    workspace: OpenPhysicsStore, attached: OriginStore, label: object
) -> None:
    with pytest.raises(ValidationError):
        prepare_push(
            workspace, workspace.paths, attached, collaborator_name="Ada", scope=(), label=label  # type: ignore[arg-type]
        )
    assert workspace.list_sharing_publish_attempts() == []


def test_a_note_that_cannot_be_written_leaves_the_push_as_it_is(
    workspace: OpenPhysicsStore, attached: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempt = prepare_push(
        workspace, workspace.paths, attached, collaborator_name="Ada", scope=(), label="L"
    )

    def refuse(self, *args, **kwargs):
        raise OriginUnavailableError("the notes directory is read-only")

    monkeypatch.setattr(OriginStore, "set_note", refuse)
    checkpoint = publish_attempt(workspace, workspace.paths, attached, attempt.attempt_id)

    assert checkpoint.checkpoint_id in attached.list_checkpoint_ids()
    assert workspace.get_sharing_publish_attempt(attempt.attempt_id)["state"] == "recorded"
    assert bookkeeping.read_draft(workspace, attempt.origin_id).base_checkpoint == checkpoint.checkpoint_id
    monkeypatch.undo()
    assert attached.read_note(checkpoint.checkpoint_id) == EMPTY


class SimulatedCrash(BaseException):
    """A process dying mid-step: nothing catches it."""


def test_a_push_resumed_past_its_checkpoint_writes_its_note(
    workspace: OpenPhysicsStore, attached: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempt = prepare_push(
        workspace, workspace.paths, attached, collaborator_name="Ada", scope=(), label="L", message="M"
    )
    real = OriginStore.write_checkpoint

    def write_checkpoint(self, manifest, **kwargs):
        real(self, manifest, **kwargs)
        raise SimulatedCrash("after the checkpoint, before its note")

    with monkeypatch.context() as patch:
        patch.setattr(OriginStore, "write_checkpoint", write_checkpoint)
        with pytest.raises(SimulatedCrash):
            publish_attempt(workspace, workspace.paths, attached, attempt.attempt_id)
    assert workspace.get_sharing_publish_attempt(attempt.attempt_id)["state"] == "objects_written"
    assert not attached.note_path(attempt.checkpoint_id).exists()

    recover_push(workspace, workspace.paths, OriginStore(attached.root))

    note = attached.read_note(attempt.checkpoint_id)
    assert (note.label, note.message, note.label_changed_by) == ("L", "M", "Ada")
    assert note.label_changed_at == attempt.manifest.created_at
    assert workspace.get_sharing_publish_attempt(attempt.attempt_id)["state"] == "recorded"


def test_a_resumed_push_keeps_a_note_edited_since_its_first_run(
    workspace: OpenPhysicsStore, attached: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempt = prepare_push(
        workspace, workspace.paths, attached, collaborator_name="Ada", scope=(), label="L"
    )
    real = publish._advance

    def advance(store, current, state, **kwargs):
        if state == "published":
            raise SimulatedCrash("after the note, before `published`")
        return real(store, current, state, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(publish, "_advance", advance)
        with pytest.raises(SimulatedCrash):
            publish_attempt(workspace, workspace.paths, attached, attempt.attempt_id)
    assert attached.read_note(attempt.checkpoint_id).label == "L"
    edited = attached.set_note(
        attempt.checkpoint_id, collaborator_name="Grace", label="Edited", at="2099-01-01T00:00:00Z"
    )

    recover_push(workspace, workspace.paths, OriginStore(attached.root))

    assert workspace.get_sharing_publish_attempt(attempt.attempt_id)["state"] == "recorded"
    assert attached.read_note(attempt.checkpoint_id) == edited


# --- the fleet review's hostile inputs (F5) ---------------------------------


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads through any mode")
def test_an_edit_over_a_note_that_cannot_be_read_is_refused_and_writes_nothing(
    origin: OriginStore,
) -> None:
    """A note file present but unreadable for a moment still holds both fields:
    an edit of one refuses rather than writing the other away (library-033)."""
    checkpoint = _checkpoint(origin, "c1")
    origin.set_note(checkpoint, collaborator_name="Ada", label="Two-loop", at="2026-09-27T10:05:00Z")
    OriginStore(origin.root).set_note(
        checkpoint, collaborator_name="Grace", message="Agrees to four digits", at="2026-09-27T10:06:00Z"
    )
    path = origin.note_path(checkpoint)
    before = path.read_bytes()
    path.chmod(0)
    try:
        with pytest.raises(OriginUnavailableError):
            origin.set_note(checkpoint, collaborator_name="Ada", label="Two-loop v2")
    finally:
        path.chmod(0o600)
    assert path.read_bytes() == before
    assert OriginStore(origin.root).read_note(checkpoint).message == "Agrees to four digits"


@pytest.mark.skipif(os.geteuid() == 0, reason="root stats through any mode")
def test_an_edit_where_the_checkpoints_cannot_be_read_is_an_unavailable_origin(
    origin: OriginStore,
) -> None:
    """Whether the checkpoint is held cannot be told under a `checkpoints/`
    that cannot be searched: the folder cannot be read, which is an
    unavailable origin, not a raw permission error (library-034)."""
    checkpoint = _checkpoint(origin, "c1")
    checkpoints = origin.root / "checkpoints"
    checkpoints.chmod(0)
    try:
        with pytest.raises(OriginUnavailableError):
            origin.set_note(checkpoint, collaborator_name="Ada", label="x")
    finally:
        checkpoints.chmod(0o700)
    assert not origin.note_path(checkpoint).exists()


def test_a_note_is_read_again_only_once_its_file_has_moved(
    origin: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A listing reads each row's note; a handle reads a note file's bytes again
    only once the file has moved: its size, modification time, inode or
    status-change time (library-049)."""
    checkpoint = _checkpoint(origin, "c1")
    origin.set_note(checkpoint, collaborator_name="Ada", label="Two-loop", at="2026-09-27T10:05:00Z")
    path = origin.note_path(checkpoint)
    reads = counting_reads(monkeypatch, path)
    reader = OriginStore(origin.root)
    assert reader.read_note(checkpoint).label == "Two-loop"
    assert reader.read_note(checkpoint).label == "Two-loop"
    assert reads.opens == 2 and reads.total == path.stat().st_size

    OriginStore(origin.root).set_note(checkpoint, collaborator_name="Grace", message="m")
    opens, total = reads.opens, reads.total
    assert reader.read_note(checkpoint).message == "m"
    assert reads.opens == opens + 1 and reads.total == total + path.stat().st_size


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a named pipe needs POSIX")
def test_a_pipe_under_a_notes_name_reads_as_the_empty_note_at_once(
    origin: OriginStore,
) -> None:
    """A note file is read only where it is a regular file; a pipe is not
    waited on, and reads as a note that cannot be read (review S2)."""
    checkpoint = _checkpoint(origin, "c1")
    path = origin.note_path(checkpoint)
    path.parent.mkdir()
    named_pipe(path)

    assert returns_within(5, lambda: origin.read_note(checkpoint)) == EMPTY
    with pytest.raises(OriginUnavailableError):
        returns_within(
            5, lambda: origin.set_note(checkpoint, collaborator_name="Ada", label="x")
        )


def test_a_note_rewritten_in_place_with_its_size_and_time_kept_is_read_again(
    origin: OriginStore,
) -> None:
    """A note whose file keeps its size and has its modification time put back
    — as `cp -p` or `rsync -t` leave it — is still read again: the inode or the
    status-change time moved (library-049, review S1)."""
    checkpoint = _checkpoint(origin, "c1")
    origin.set_note(checkpoint, collaborator_name="Ada", label="aaaa", at="2026-09-27T10:05:00Z")
    path = origin.note_path(checkpoint)
    reader = OriginStore(origin.root)
    assert reader.read_note(checkpoint).label == "aaaa"
    before = os.stat(path)
    path.write_bytes(path.read_bytes().replace(b'"aaaa"', b'"bbbb"'))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert (os.stat(path).st_size, os.stat(path).st_mtime_ns) == (
        before.st_size,
        before.st_mtime_ns,
    )

    assert reader.read_note(checkpoint).label == "bbbb"


def test_an_edit_through_a_handle_is_what_that_handle_reads_next(
    origin: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever the file system's timestamps, the handle that edits a note
    reads the file again next, never the note it replaced (review N1): the
    memo's key is pinned here, as a file system too coarse to move it would."""
    from openphysics.sharing import origin as origin_module

    checkpoint = _checkpoint(origin, "c1")
    origin.set_note(checkpoint, collaborator_name="Ada", label="aaaa", at="2026-09-27T10:05:00Z")
    monkeypatch.setattr(origin_module, "file_key", lambda read, source=None: (0, 0, 0, "ctime_ns", 0))
    assert origin.read_note(checkpoint).label == "aaaa"

    origin.set_note(checkpoint, collaborator_name="Ada", label="bbbb", at="2026-09-27T10:06:00Z")

    assert origin.read_note(checkpoint).label == "bbbb"


_PROCFS = Path("/proc/self/maps")


@pytest.mark.skipif(not _PROCFS.is_file(), reason="needs a procfs file")
def test_a_procfs_file_under_a_notes_name_is_read_no_further_than_its_size(
    origin: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A kernel file reports size 0 and yields more: under a note's name it is
    read one byte past that size, reads as a note that cannot be read, and
    refuses an edit, which writes nothing (review r2 B1)."""
    checkpoint = _checkpoint(origin, "c1")
    path = origin.note_path(checkpoint)
    path.parent.mkdir()
    path.symlink_to(_PROCFS)
    reads = counting_reads(monkeypatch, path)

    assert origin.read_note(checkpoint) == EMPTY
    with pytest.raises(OriginUnavailableError, match="other than the size it reports"):
        origin.set_note(checkpoint, collaborator_name="Ada", label="x")

    assert reads.opens == 2 and reads.total <= 2
    assert path.is_symlink()
