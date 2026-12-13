"""Push, per sharing.md §"Publishing Push", §"Preview validity" and §`publish.py`.

Each test drives the library against a real project and a real origin folder.
A crash is a `SimulatedCrash` raised from a monkeypatched `origin.py` write (or,
for step 5, from the draft write inside its transaction): nothing catches it, so
the attempt is left exactly where a process that died there would leave it, and
recovery runs against a fresh origin handle as a restarted daemon would. An
unreachable origin is its folder renamed away.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import (
    ConflictError,
    OriginUnavailableError,
    PublicationInProgressError,
    PublicationUnverifiedError,
    ValidationError,
)
from openphysics.sharing import bookkeeping
from openphysics.sharing import origin as origin_module
from openphysics.sharing import publish
from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.discovery import classify_checkpoint
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.publish import (
    abandon_attempt,
    prepare_push,
    publish_attempt,
    recover_push,
)
from openphysics.sharing.types import (
    FileAnchor,
    IdentityEvent,
    PublishAttempt,
    UnitDisposition,
    UnitRef,
)
from openphysics.store import OpenPhysicsStore

import checkpoint_lab
import sharing_lab
from fake_families import FakeDirectoryFamily, FakeFileFamily, FakeUnitFamily


SOURCE_Q = "a" * 64
SOURCE_R = "b" * 64
SOURCE_P = "c" * 64


class SimulatedCrash(BaseException):
    """A process dying mid-step: no handler catches it and nothing after it runs."""


@pytest.fixture()
def store(workspace: OpenPhysicsStore) -> OpenPhysicsStore:
    intro = workspace.paths.root / "write-up" / "intro.tex"
    intro.parent.mkdir(parents=True, exist_ok=True)
    intro.write_text("\\section{Introduction}\n", encoding="utf-8")
    return workspace


@pytest.fixture()
def mine(store: OpenPhysicsStore, tmp_path: Path) -> OriginStore:
    origin = OriginStore.create(tmp_path / "mine", label="Mine", audience="personal")
    bookkeeping.attach_origin(store, origin.identity(), origin.root)
    return origin


@pytest.fixture()
def group(store: OpenPhysicsStore, tmp_path: Path) -> OriginStore:
    origin = OriginStore.create(
        tmp_path / "group", label="Group calculations", audience="collaborators"
    )
    bookkeeping.attach_origin(store, origin.identity(), origin.root)
    return origin


def _goal(unit_id: str, disposition: str = "retained", **kwargs) -> UnitDisposition:
    return UnitDisposition(
        unit=UnitRef(family="goal", unit_id=unit_id),
        disposition=disposition,  # type: ignore[arg-type]
        events=kwargs.get("events", ()),
    )


def _file_unit(family: str, path: str) -> UnitDisposition:
    return UnitDisposition(
        unit=UnitRef(family=family, unit_id=file_unit_id(FileAnchor(kind="project"), path)),
        disposition="retained",
    )


def _staging_root(store: OpenPhysicsStore) -> Path:
    return store.paths.openphysics_dir / "sharing" / "staging"


def _staged_objects(store: OpenPhysicsStore, attempt: PublishAttempt) -> list[Path]:
    root = _staging_root(store) / attempt.attempt_id / "objects"
    return [path for path in root.rglob("*") if path.is_file()]


def _origin_objects(origin: OriginStore) -> list[Path]:
    return [path for path in (origin.root / "objects").rglob("*") if path.is_file()]


def _state(store: OpenPhysicsStore, attempt: PublishAttempt) -> str:
    return store.get_sharing_publish_attempt(attempt.attempt_id)["state"]


def _origin_id(origin: OriginStore) -> str:
    return origin.identity().origin_id


def _named(store: OpenPhysicsStore, origin: OriginStore, attempt: PublishAttempt) -> set[str]:
    """The file objects the attempt's checkpoint database names."""
    return set(publish._database_objects(store.paths, origin, attempt) or ())


def _research_files(origin: OriginStore, checkpoint_id: str) -> list[tuple[str, str]]:
    """Each `research_file` row of a published checkpoint: its path and object."""
    return checkpoint_lab.rows(
        origin,
        checkpoint_id,
        "SELECT path, object_hash FROM checkpoint_files "
        "WHERE family = 'research_file' ORDER BY path",
    )


#: The magic number `statfs` reports for xfs, a file system whose `syncfs`
#: stands for an fsync of each file.
XFS = 0x58465342


def _preview(
    store: OpenPhysicsStore, origin: OriginStore, scope=(), *, name: str = "Ada"
) -> PublishAttempt:
    """Select the scope on the draft, as the scope route does, then preview."""
    bookkeeping.select_scope(store, _origin_id(origin), scope)
    return prepare_push(
        store, store.paths, origin, collaborator_name=name, scope=scope
    )


def _push(store: OpenPhysicsStore, origin: OriginStore, scope=()) -> str:
    attempt = _preview(store, origin, scope)
    return publish_attempt(store, store.paths, origin, attempt.attempt_id).checkpoint_id


def _assert_published_once(
    store: OpenPhysicsStore, origin: OriginStore, attempt: PublishAttempt
) -> None:
    """The one checkpoint the attempt prepared, complete, recorded as the base."""
    fresh = OriginStore(origin.root)
    assert fresh.list_checkpoint_ids() == (attempt.checkpoint_id,)
    assert classify_checkpoint(fresh, attempt.checkpoint_id).state == "complete"
    stored = fresh.checkpoint_path(attempt.checkpoint_id).read_bytes()
    assert hashlib.sha256(stored).hexdigest() == attempt.checkpoint_id
    assert stored == store.get_sharing_publish_attempt(attempt.attempt_id)[
        "manifest_json"
    ].encode("utf-8")
    assert _state(store, attempt) == "recorded"
    draft = bookkeeping.read_draft(store, attempt.origin_id)
    assert draft.base_checkpoint == attempt.checkpoint_id
    assert draft.base_scope == attempt.manifest.scope
    assert not (_staging_root(store) / attempt.attempt_id).exists()


def _leave_in_flight(
    store: OpenPhysicsStore,
    origin: OriginStore,
    attempt: PublishAttempt,
    monkeypatch: pytest.MonkeyPatch,
    away: Path,
) -> None:
    """Confirm the attempt and lose the origin while it writes objects.

    The attempt is left `prepared` and unverified, and the folder is put back,
    so the next call finds a reachable origin and a Push in flight.
    """
    with monkeypatch.context() as patch:
        _vanish_while_writing_objects(patch, origin, away)
        with pytest.raises(PublicationUnverifiedError):
            publish_attempt(store, store.paths, origin, attempt.attempt_id)
    assert _state(store, attempt) == "prepared"
    os.rename(away, origin.root)


# --- the preview and a whole Push -----------------------------------------


def test_a_push_publishes_a_checkpoint_that_rereads_complete(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    attempt = _preview(store, mine, ["user_notes"])
    assert attempt.state == "previewed"

    checkpoint = publish_attempt(store, store.paths, mine, attempt.attempt_id)

    assert checkpoint.checkpoint_id == attempt.checkpoint_id
    assert checkpoint.manifest == attempt.manifest
    assert checkpoint.manifest.collaborator_name == "Ada"
    assert checkpoint.manifest.scope == ("user_notes",)
    assert [path for path, _ in _research_files(mine, checkpoint.checkpoint_id)] == [
        "write-up/intro.tex"
    ]
    _assert_published_once(store, mine, attempt)


def test_the_preview_writes_nothing_into_the_origin_or_the_draft(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    """Scope is applied before any payload reaches the origin: a preview that is
    never confirmed leaves nothing there for the origin's recipients, and the
    scope route stays the one writer of the draft's selection."""
    draft_row = store.get_sharing_draft(_origin_id(mine))

    attempt = prepare_push(
        store, store.paths, mine, collaborator_name="Ada", scope=["user_notes"]
    )

    assert _origin_objects(mine) == []
    assert mine.list_checkpoint_ids() == ()
    assert store.get_sharing_draft(_origin_id(mine)) == draft_row
    assert attempt.manifest.scope == ("user_notes",)
    staged = {path.name for path in _staged_objects(store, attempt)}
    assert staged == _named(store, mine, attempt)
    row = store.get_sharing_publish_attempt(attempt.attempt_id)
    assert row["state"] == "previewed"
    assert row["manifest_json"].encode("utf-8") == origin_module.manifest_bytes(
        attempt.manifest
    )


def test_a_scope_key_outside_the_ceiling_is_refused(
    store: OpenPhysicsStore, group: OriginStore
) -> None:
    with pytest.raises(ValidationError):
        prepare_push(
            store, store.paths, group, collaborator_name="Ada", scope=["user_notes"]
        )
    assert store.list_sharing_publish_attempts() == []
    assert not _staging_root(store).exists() or not any(_staging_root(store).iterdir())


def test_a_push_names_its_collaborator(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    with pytest.raises(ValidationError):
        prepare_push(store, store.paths, mine, collaborator_name="  ", scope=())


# --- the gate: crashes after each step ------------------------------------


def _crash_after_the_last_object(monkeypatch, store, attempt) -> None:
    """Step 2: every object is in the origin; the state has not caught up."""
    expected = len(_staged_objects(store, attempt))
    real = OriginStore.write_objects

    def write_objects(self, payloads, **kwargs):
        names = real(self, payloads, **kwargs)
        assert len(set(names)) == expected
        raise SimulatedCrash("after the last object")

    monkeypatch.setattr(OriginStore, "write_objects", write_objects)


def _crash_before_the_checkpoint(monkeypatch, store, attempt) -> None:
    """Step 3: every object verified; the manifest not yet written."""

    def write_checkpoint(self, manifest, **kwargs):
        raise SimulatedCrash("before the checkpoint")

    monkeypatch.setattr(OriginStore, "write_checkpoint", write_checkpoint)


def _crash_after_the_checkpoint(monkeypatch, store, attempt) -> None:
    """Step 4: the manifest is published; the state still says otherwise."""
    real = OriginStore.write_checkpoint

    def write_checkpoint(self, manifest, **kwargs):
        real(self, manifest, **kwargs)
        raise SimulatedCrash("after the checkpoint")

    monkeypatch.setattr(OriginStore, "write_checkpoint", write_checkpoint)


def _crash_while_recording(monkeypatch, store, attempt) -> None:
    """Step 5: the draft write dies inside its transaction, which rolls back."""
    real = bookkeeping.consume_publication

    def consume_publication(*args, **kwargs):
        real(*args, **kwargs)
        raise SimulatedCrash("while recording")

    monkeypatch.setattr(bookkeeping, "consume_publication", consume_publication)


def _crash_after_recording(monkeypatch, store, attempt) -> None:
    """After step 5: recorded, with the staging directory still on disk."""
    real = shutil.rmtree
    staging = _staging_root(store) / attempt.attempt_id

    def rmtree(path, *args, **kwargs):
        if Path(path) == staging:
            raise SimulatedCrash("after recording")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(publish.shutil, "rmtree", rmtree)


CRASHES: dict[str, tuple[Callable[..., None], str]] = {
    "after step 2": (_crash_after_the_last_object, "prepared"),
    "after step 3": (_crash_before_the_checkpoint, "objects_written"),
    "after step 4": (_crash_after_the_checkpoint, "objects_written"),
    "during step 5": (_crash_while_recording, "published"),
    "after step 5": (_crash_after_recording, "recorded"),
}


@pytest.mark.parametrize("resume", ["recover_push", "publish_attempt"])
@pytest.mark.parametrize("crash", list(CRASHES))
def test_a_crash_after_each_step_recovers_to_the_same_checkpoint(
    store: OpenPhysicsStore,
    mine: OriginStore,
    monkeypatch: pytest.MonkeyPatch,
    crash: str,
    resume: str,
) -> None:
    inject, left_in = CRASHES[crash]
    attempt = _preview(store, mine, ["user_notes"])
    with monkeypatch.context() as patch:
        inject(patch, store, attempt)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert _state(store, attempt) == left_in
    if left_in != "recorded":
        assert bookkeeping.read_draft(store, _origin_id(mine)).base_checkpoint is None

    restarted = OriginStore(mine.root)
    if resume == "recover_push":
        acted = recover_push(store, store.paths, restarted)
        if left_in != "recorded":
            assert [(a.attempt_id, a.state) for a in acted] == [
                (attempt.attempt_id, "recorded")
            ]
    else:
        checkpoint = publish_attempt(store, store.paths, restarted, attempt.attempt_id)
        assert checkpoint.checkpoint_id == attempt.checkpoint_id

    if left_in == "recorded" and resume == "publish_attempt":
        # A retry of a recorded attempt writes nothing; its staging waits for
        # the recovery sweep.
        recover_push(store, store.paths, restarted)
    _assert_published_once(store, mine, attempt)


def test_a_record_directorys_members_are_written_and_verified(
    store: OpenPhysicsStore,
    mine: OriginStore,
    register_families,
    project_file,
    record_directory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A directory's members are objects of their own; a crash between them
    resumes."""
    register_families(
        FakeUnitFamily(units={"node-a": {"statement": "E = mc^2"}}),
        FakeFileFamily(file_plans=(project_file("write-up/intro.tex", "intro"),)),
        FakeDirectoryFamily(
            directory_plans=(
                record_directory(
                    ".openphysics/record/code/t.1_R1",
                    {"report.md": "done", "run/log.txt": "ok"},
                ),
            )
        ),
    )
    attempt = _preview(store, mine)
    real = OriginStore._place
    calls = {"count": 0}

    def _place(self, temporary, path):
        calls["count"] += 1
        if calls["count"] == 3:
            raise SimulatedCrash("between the directory's members")
        return real(self, temporary, path)

    with monkeypatch.context() as patch:
        patch.setattr(OriginStore, "_place", _place)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert _state(store, attempt) == "prepared"

    recover_push(store, store.paths, OriginStore(mine.root))

    _assert_published_once(store, mine, attempt)
    members = checkpoint_lab.rows(
        mine,
        attempt.checkpoint_id,
        "SELECT object_hash FROM checkpoint_directory_members WHERE path != ''",
    )
    assert len(members) == 2
    for (member,) in members:
        assert mine.verify_object(member)


# --- the gate: what a confirmation checks ---------------------------------


def _change_the_selected_scope(store: OpenPhysicsStore, origin: OriginStore) -> None:
    bookkeeping.select_scope(store, _origin_id(origin), ["preferences"])


def _consider_another_source(store: OpenPhysicsStore, origin: OriginStore) -> None:
    bookkeeping.record_consideration(
        store,
        _origin_id(origin),
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=False,
        units=[_goal("target-q1")],
    )


def _move_the_base(store: OpenPhysicsStore, origin: OriginStore) -> None:
    bookkeeping.adopt_base(store, _origin_id(origin), SOURCE_R, base_scope=())


DRAFT_CHANGES = {
    "the selected scope": _change_the_selected_scope,
    "a newly considered source": _consider_another_source,
    "a moved base": _move_the_base,
}


@pytest.mark.parametrize("change", list(DRAFT_CHANGES))
def test_a_changed_draft_refuses_the_confirmation_and_abandons(
    store: OpenPhysicsStore, mine: OriginStore, change: str
) -> None:
    attempt = _preview(store, mine, ["user_notes"])
    DRAFT_CHANGES[change](store, mine)

    with pytest.raises(ConflictError):
        publish_attempt(store, store.paths, mine, attempt.attempt_id)

    row = store.get_sharing_publish_attempt(attempt.attempt_id)
    assert row["state"] == "abandoned"
    assert row["detail"].startswith("refused at confirmation")
    assert mine.list_checkpoint_ids() == ()
    assert _origin_objects(mine) == []
    assert not (_staging_root(store) / attempt.attempt_id).exists()
    with pytest.raises(ConflictError):
        publish_attempt(store, store.paths, mine, attempt.attempt_id)


@pytest.mark.parametrize("decided", ["the same", "otherwise"])
def test_a_changed_disposition_in_a_pending_source_refuses_the_confirmation(
    store: OpenPhysicsStore, mine: OriginStore, decided: str
) -> None:
    """A pending source considered again with another disposition for one of its
    units changes the provenance the draft gives, and the confirmation refuses
    (ruling R15: base, pending sources, dispositions); considered again with
    the same decisions, the preview still confirms."""
    def consider(disposition: str) -> None:
        bookkeeping.record_consideration(
            store,
            _origin_id(mine),
            source_checkpoint=SOURCE_Q,
            kind="full",
            scope=(),
            revisit=False,
            units=[_goal("target-q1", disposition), _goal("target-q2")],
        )

    def pending() -> set[str]:
        draft = bookkeeping.read_draft(store, _origin_id(mine))
        return {row.source_checkpoint for row in draft.pending_sources}

    consider("retained")
    attempt = _preview(store, mine)
    assert pending() == {SOURCE_Q}

    consider("retained" if decided == "the same" else "rejected")

    assert pending() == {SOURCE_Q}
    if decided == "the same":
        publish_attempt(store, store.paths, mine, attempt.attempt_id)
        _assert_published_once(store, mine, attempt)
        return
    with pytest.raises(ConflictError, match="pending sources changed"):
        publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert _state(store, attempt) == "abandoned"
    assert mine.list_checkpoint_ids() == ()


def test_a_preview_under_another_scope_than_the_selection_is_refused(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    """The attempt's scope is its manifest's, and confirmation holds it to the
    draft's selection, which the preview does not write."""
    bookkeeping.select_scope(store, _origin_id(mine), ["user_notes", "preferences"])
    attempt = prepare_push(
        store, store.paths, mine, collaborator_name="Ada", scope=["user_notes"]
    )

    with pytest.raises(ConflictError):
        publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert _state(store, attempt) == "abandoned"
    assert bookkeeping.read_draft(store, _origin_id(mine)).scope == (
        "preferences",
        "user_notes",
    )


def test_a_workspace_edit_after_the_preview_is_later_work(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    """The captured candidate is what a confirmed Push publishes; edits after
    the capture wait for the next Push."""
    attempt = _preview(store, mine, ["user_notes"])
    intro = store.paths.root / "write-up" / "intro.tex"
    captured = intro.read_bytes()
    intro.write_text("\\section{Introduction, revised}\n", encoding="utf-8")
    store.update_project_guidance(
        [{"title": "A lesson", "content": "Keep the units honest."}]
    )

    checkpoint = publish_attempt(store, store.paths, mine, attempt.attempt_id)

    _assert_published_once(store, mine, attempt)
    [(_, captured_object)] = _research_files(mine, checkpoint.checkpoint_id)
    assert mine.read_object(captured_object) == captured
    assert checkpoint_lab.rows(
        mine, checkpoint.checkpoint_id, "SELECT COUNT(*) FROM project_guidance_entries"
    ) == [(0,)]


def test_a_preview_confirmed_as_it_stands_publishes(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    """The refusals above are the change's doing: an untouched preview confirms."""
    attempt = _preview(store, mine, ["user_notes"])
    publish_attempt(store, store.paths, mine, attempt.attempt_id)
    _assert_published_once(store, mine, attempt)


def test_a_second_preview_is_refused_once_the_first_is_published(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    first = _preview(store, mine)
    second = _preview(store, mine)
    publish_attempt(store, store.paths, mine, first.attempt_id)

    with pytest.raises(ConflictError):
        publish_attempt(store, store.paths, mine, second.attempt_id)
    assert mine.list_checkpoint_ids() == (first.checkpoint_id,)


def test_a_recorded_push_abandons_the_origins_other_previews(
    store: OpenPhysicsStore, mine: OriginStore, group: OriginStore
) -> None:
    """Recording a Push abandons every other preview of its origin and removes
    its staging (sharing.md § Publishing Push, step 5): the draft's provenance
    now names the new checkpoint as its base, which none of theirs does. Another
    origin's preview, and a preview of this origin prepared after the record,
    stay to be confirmed."""
    earlier = [_preview(store, mine) for _ in range(3)]
    elsewhere = prepare_push(store, store.paths, group, collaborator_name="Ada", scope=())
    confirmed = _preview(store, mine)

    publish_attempt(store, store.paths, mine, confirmed.attempt_id)

    for attempt in earlier:
        row = store.get_sharing_publish_attempt(attempt.attempt_id)
        assert row["state"] == "abandoned"
        assert confirmed.attempt_id in row["detail"]
        assert not (_staging_root(store) / attempt.attempt_id).exists()
    assert sorted(path.name for path in _staging_root(store).iterdir()) == [
        elsewhere.attempt_id
    ]
    assert _state(store, elsewhere) == "previewed"
    with pytest.raises(ConflictError, match="abandoned"):
        publish_attempt(store, store.paths, mine, earlier[0].attempt_id)

    later = _preview(store, mine)
    publish_attempt(store, store.paths, mine, later.attempt_id)
    assert _state(store, later) == "recorded"
    publish_attempt(store, store.paths, group, elsewhere.attempt_id)
    assert _state(store, elsewhere) == "recorded"


def test_a_crash_before_the_superseded_staging_goes_is_swept_at_the_next_start(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process dying after step 5's commit and before the superseded previews'
    staging is removed leaves them abandoned, and the daemon-start recovery
    removes what nothing in flight needs."""
    earlier = [_preview(store, mine) for _ in range(2)]
    confirmed = _preview(store, mine)
    real = shutil.rmtree

    def rmtree(path, *args, **kwargs):
        if Path(path).name in {attempt.attempt_id for attempt in earlier}:
            raise SimulatedCrash("before the superseded staging goes")
        return real(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(publish.shutil, "rmtree", rmtree)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, confirmed.attempt_id)

    assert [_state(store, attempt) for attempt in earlier] == ["abandoned", "abandoned"]
    assert _state(store, confirmed) == "recorded"
    assert any((_staging_root(store) / attempt.attempt_id).exists() for attempt in earlier)

    assert recover_push(store, store.paths, OriginStore(mine.root)) == ()

    assert not _staging_root(store).exists() or not any(_staging_root(store).iterdir())


def test_a_torn_staged_object_is_refused_before_anything_reaches_the_origin(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    attempt = _preview(store, mine)
    staged = sorted(_staged_objects(store, attempt))[0]
    staged.write_bytes(staged.read_bytes()[:-1])

    with pytest.raises(ConflictError):
        publish_attempt(store, store.paths, mine, attempt.attempt_id)

    row = store.get_sharing_publish_attempt(attempt.attempt_id)
    assert row["state"] == "abandoned"
    assert row["detail"] == (
        "refused at confirmation: the staged copy of object "
        f"{staged.name} is missing or torn"
    )
    assert _origin_objects(mine) == []


def test_a_present_object_that_does_not_verify_is_written_over(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    """R18: a file under an object's name that does not hash to it is not the
    object; step 2 writes the object over it and the Push completes."""
    attempt = _preview(store, mine)
    name = sorted(_named(store, mine, attempt))[0]
    held = mine.object_path(name)
    held.parent.mkdir(parents=True, exist_ok=True)
    held.write_bytes(b"not the object")

    publish_attempt(store, store.paths, mine, attempt.attempt_id)

    _assert_published_once(store, mine, attempt)
    assert OriginStore(mine.root).verify_object(name)


def test_an_object_torn_after_its_write_stops_before_the_manifest(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Step 3: an object that no longer verifies once written keeps the
    manifest from being published."""
    attempt = _preview(store, mine)
    real = OriginStore._place

    def _place(self, temporary, path):
        payload = temporary.read_bytes()
        real(self, temporary, path)
        path.write_bytes(payload[:-1] + b"#")

    with monkeypatch.context() as patch:
        patch.setattr(OriginStore, "_place", _place)
        with pytest.raises(PublicationUnverifiedError):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)

    row = store.get_sharing_publish_attempt(attempt.attempt_id)
    assert row["state"] == "objects_written"
    assert "do not verify" in row["detail"]
    assert mine.list_checkpoint_ids() == ()
    assert bookkeeping.read_draft(store, _origin_id(mine)).base_checkpoint is None

    publish_attempt(store, store.paths, OriginStore(mine.root), attempt.attempt_id)
    _assert_published_once(store, mine, attempt)


def test_a_replace_the_origin_refuses_keeps_the_attempt_for_a_retry(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Writing over a file another program holds open can fail; the attempt
    keeps its state as unverified and a retry writes the object."""
    attempt = _preview(store, mine)
    name = sorted(_named(store, mine, attempt))[0]
    held = mine.object_path(name)
    held.parent.mkdir(parents=True, exist_ok=True)
    held.write_bytes(b"not the object")
    real_replace = os.replace

    def replace(source, target, *args, **kwargs):
        if Path(target) == held:
            raise PermissionError(13, "held open by another program", str(target))
        return real_replace(source, target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(origin_module.os, "replace", replace)
        with pytest.raises(PublicationUnverifiedError):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    row = store.get_sharing_publish_attempt(attempt.attempt_id)
    assert row["state"] == "prepared"
    assert "could not be reached" in row["detail"]

    publish_attempt(store, store.paths, OriginStore(mine.root), attempt.attempt_id)
    _assert_published_once(store, mine, attempt)


# --- the gate: the draft --------------------------------------------------


def test_a_push_to_one_origin_leaves_another_origins_draft_untouched(
    store: OpenPhysicsStore, mine: OriginStore, group: OriginStore
) -> None:
    group_id = _origin_id(group)
    bookkeeping.adopt_base(store, group_id, SOURCE_P, base_scope=())
    bookkeeping.record_consideration(
        store,
        group_id,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=False,
        units=[
            _goal(
                "target-q1",
                events=(
                    IdentityEvent(
                        kind="substitution",
                        member_family="node",
                        source_ref="node-aa11",
                        local_ref="node-bb22",
                    ),
                ),
            )
        ],
    )
    before = bookkeeping.read_draft(store, group_id)
    group_row = store.get_sharing_draft(group_id)

    checkpoint_id = _push(store, mine, bookkeeping.scope_ceiling("personal"))

    assert bookkeeping.read_draft(store, group_id) == before
    assert store.get_sharing_draft(group_id) == group_row
    # The personal checkpoint carries the other origin's draft as bookkeeping,
    # which is reading it, not consuming it.
    assert checkpoint_lab.rows(
        OriginStore(mine.root), checkpoint_id, "SELECT origin_id FROM sharing_drafts"
    ) == [(group_id,)]
    assert bookkeeping.read_draft(store, _origin_id(mine)).base_checkpoint == (
        checkpoint_id
    )


def test_the_published_parents_are_the_base_plus_the_pending_full_sources(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    mine_id = _origin_id(mine)
    base = _push(store, mine, ["user_notes"])
    for source, kind, goal in (
        (SOURCE_Q, "full", "target-q1"),
        (SOURCE_R, "full", "target-r1"),
        (SOURCE_P, "units", "target-p1"),
    ):
        bookkeeping.record_consideration(
            store,
            mine_id,
            source_checkpoint=source,
            kind=kind,
            scope=["user_notes"],
            revisit=False,
            units=[_goal(goal)],
        )

    attempt = _preview(store, mine, ["user_notes"])
    checkpoint = publish_attempt(store, store.paths, mine, attempt.attempt_id)

    provenance = OriginStore(mine.root).read_checkpoint(
        checkpoint.checkpoint_id
    ).manifest.provenance
    assert [entry.source for entry in provenance if entry.kind == "full"] == sorted(
        [base, SOURCE_Q, SOURCE_R]
    )
    assert {entry.source: entry.kind for entry in provenance} == {
        base: "full",
        SOURCE_Q: "full",
        SOURCE_R: "full",
        SOURCE_P: "units",
    }
    base_entry = next(entry for entry in provenance if entry.source == base)
    assert base_entry.scope == ("user_notes",)
    assert base_entry.units == ()
    draft = bookkeeping.read_draft(store, mine_id)
    assert draft.base_checkpoint == checkpoint.checkpoint_id
    assert draft.pending_sources == ()


def test_a_source_considered_under_a_wider_scope_keeps_what_was_not_published(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    mine_id = _origin_id(mine)
    pending = bookkeeping.record_consideration(
        store,
        mine_id,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=["user_notes", "main_agent"],
        revisit=False,
        units=[
            _goal("target-q1"),
            _file_unit("user_note_file", "user-notes/a.md"),
            _file_unit("main_agent_file", ".openphysics/main_agent/b.md"),
        ],
    )

    checkpoint_id = _push(store, mine, ["user_notes"])

    entry = next(
        entry
        for entry in OriginStore(mine.root).read_checkpoint(checkpoint_id).manifest.provenance
        if entry.source == SOURCE_Q
    )
    assert entry.scope == ("user_notes",)
    assert [unit.unit.family for unit in entry.units] == ["goal", "user_note_file"]
    draft = bookkeeping.read_draft(store, mine_id)
    assert draft.base_checkpoint == checkpoint_id
    assert draft.base_scope == ("user_notes",)
    [kept] = draft.pending_sources
    assert kept.pending_source_id == pending.pending_source_id
    assert kept.scope == ("main_agent",)
    assert [unit.unit.family for unit in kept.units] == ["main_agent_file"]


# --- the fence ------------------------------------------------------------


def test_a_second_confirmation_waits_for_the_push_in_flight(
    store: OpenPhysicsStore,
    mine: OriginStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two previews, the first confirmed and left unverified: the second is not
    confirmed while the first is in flight, and recovery publishes one."""
    first = _preview(store, mine)
    second = _preview(store, mine, name="Ada Lovelace")
    assert first.checkpoint_id != second.checkpoint_id
    _leave_in_flight(store, mine, first, monkeypatch, tmp_path / "mine-away")

    with pytest.raises(PublicationInProgressError):
        publish_attempt(store, store.paths, mine, second.attempt_id)
    assert _state(store, second) == "previewed"

    acted = recover_push(store, store.paths, OriginStore(mine.root))

    assert {(a.attempt_id, a.state) for a in acted} == {
        (first.attempt_id, "recorded"),
        (second.attempt_id, "abandoned"),
    }
    _assert_published_once(store, mine, first)


def test_a_revisit_waits_for_the_push_in_flight(
    store: OpenPhysicsStore,
    mine: OriginStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Revisit inside the window would be consumed by the Push's step 5
    without being published; it is refused until the Push is recorded."""
    mine_id = _origin_id(mine)
    bookkeeping.record_consideration(
        store,
        mine_id,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=False,
        units=[_goal("target-q1")],
    )
    attempt = _preview(store, mine)
    _leave_in_flight(store, mine, attempt, monkeypatch, tmp_path / "mine-away")

    with pytest.raises(PublicationInProgressError):
        bookkeeping.record_consideration(
            store,
            mine_id,
            source_checkpoint=SOURCE_Q,
            kind="full",
            scope=(),
            revisit=True,
            units=[_goal("target-q2", "rejected")],
        )
    [pending] = bookkeeping.read_draft(store, mine_id).pending_sources
    assert [(u.unit.unit_id, u.disposition) for u in pending.units] == [
        ("target-q1", "retained")
    ]

    checkpoint = publish_attempt(store, store.paths, mine, attempt.attempt_id)
    [entry] = [e for e in checkpoint.manifest.provenance if e.source == SOURCE_Q]
    assert [(u.unit.unit_id, u.disposition) for u in entry.units] == [
        ("target-q1", "retained")
    ]
    assert bookkeeping.read_draft(store, mine_id).pending_sources == ()
    # Recorded, the fence lifts and the Revisit is taken.
    bookkeeping.record_consideration(
        store,
        mine_id,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=True,
        units=[_goal("target-q2", "rejected")],
    )


def test_a_move_base_waits_for_the_push_in_flight(
    store: OpenPhysicsStore,
    mine: OriginStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Move Base inside the window would be overwritten by the Push's late
    step 5; it is refused, and so is a new scope selection."""
    mine_id = _origin_id(mine)
    attempt = _preview(store, mine)
    _leave_in_flight(store, mine, attempt, monkeypatch, tmp_path / "mine-away")

    with pytest.raises(PublicationInProgressError):
        bookkeeping.adopt_base(store, mine_id, SOURCE_R, base_scope=())
    with pytest.raises(PublicationInProgressError):
        bookkeeping.select_scope(store, mine_id, ["preferences"])
    assert bookkeeping.read_draft(store, mine_id).base_checkpoint is None

    publish_attempt(store, store.paths, mine, attempt.attempt_id)
    _assert_published_once(store, mine, attempt)
    bookkeeping.adopt_base(store, mine_id, SOURCE_R, base_scope=())
    assert bookkeeping.read_draft(store, mine_id).base_checkpoint == SOURCE_R


def test_the_fence_is_the_origins_own(
    store: OpenPhysicsStore,
    mine: OriginStore,
    group: OriginStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempt = _preview(store, mine)
    _leave_in_flight(store, mine, attempt, monkeypatch, tmp_path / "mine-away")

    bookkeeping.adopt_base(store, _origin_id(group), SOURCE_R, base_scope=())
    checkpoint_id = _push(store, group)

    assert bookkeeping.read_draft(store, _origin_id(group)).base_checkpoint == (
        checkpoint_id
    )
    assert _state(store, attempt) == "prepared"


def test_abandoning_the_push_in_flight_lifts_the_fence(
    store: OpenPhysicsStore,
    mine: OriginStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempt = _preview(store, mine)
    _leave_in_flight(store, mine, attempt, monkeypatch, tmp_path / "mine-away")

    abandon_attempt(store, attempt.attempt_id)

    bookkeeping.select_scope(store, _origin_id(mine), ["preferences"])
    assert bookkeeping.read_draft(store, _origin_id(mine)).scope == ("preferences",)


def _consider_q(store: OpenPhysicsStore, origin_id: str, **kwargs) -> None:
    bookkeeping.record_consideration(
        store,
        origin_id,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=kwargs.get("revisit", False),
        units=kwargs.get("units", [_goal("target-q1")]),
    )


def _run(target) -> tuple[threading.Thread, dict]:
    outcome: dict = {}

    def run() -> None:
        try:
            outcome["value"] = target()
        except BaseException as exc:  # noqa: BLE001 - reported to the test
            outcome["error"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    return thread, outcome


def test_a_revisit_holding_the_fence_orders_a_concurrent_confirmation_after_it(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2-S1: a Revisit that has passed the fence keeps the write lock until it
    writes, so a confirmation on another thread waits for it and then finds the
    draft changed, rather than being confirmed between the check and the write."""
    mine_id = _origin_id(mine)
    _consider_q(store, mine_id)
    attempt = _preview(store, mine)
    inside, release = threading.Event(), threading.Event()
    real = OpenPhysicsStore.upsert_sharing_pending_source

    def upsert(self, *args, **kwargs):
        inside.set()
        assert release.wait(10)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(OpenPhysicsStore, "upsert_sharing_pending_source", upsert)
    revisit, revisit_outcome = _run(
        lambda: _consider_q(
            store, mine_id, revisit=True, units=[_goal("target-q2", "rejected")]
        )
    )
    assert inside.wait(10)
    push, push_outcome = _run(
        lambda: publish_attempt(store, store.paths, mine, attempt.attempt_id)
    )
    time.sleep(0.3)  # the confirmation reaches the write lock and waits there
    release.set()
    revisit.join(10)
    push.join(10)

    assert "error" not in revisit_outcome
    assert isinstance(push_outcome.get("error"), ConflictError)
    assert _state(store, attempt) == "abandoned"
    assert mine.list_checkpoint_ids() == ()
    [pending] = bookkeeping.read_draft(store, mine_id).pending_sources
    assert sorted((u.unit.unit_id, u.disposition) for u in pending.units) == [
        ("target-q1", "retained"),
        ("target-q2", "rejected"),
    ]


def test_a_confirmation_holding_the_fence_refuses_a_concurrent_revisit(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2-S1, the other order: a confirmation holds the write lock from its
    fence check to `prepared`, so a Revisit on another thread waits for it and
    then meets the fence."""
    mine_id = _origin_id(mine)
    _consider_q(store, mine_id)
    attempt = _preview(store, mine)
    in_confirm, go = threading.Event(), threading.Event()
    in_flight, finish = threading.Event(), threading.Event()
    real_state = OpenPhysicsStore.set_sharing_publish_attempt_state
    real_write = OriginStore.write_objects

    def set_state(self, attempt_id, state, **kwargs):
        if state == "prepared":
            in_confirm.set()
            assert go.wait(10)
        return real_state(self, attempt_id, state, **kwargs)

    def write_objects(self, payloads, **kwargs):
        in_flight.set()
        assert finish.wait(10)
        return real_write(self, payloads, **kwargs)

    monkeypatch.setattr(OpenPhysicsStore, "set_sharing_publish_attempt_state", set_state)
    monkeypatch.setattr(OriginStore, "write_objects", write_objects)
    push, push_outcome = _run(
        lambda: publish_attempt(store, store.paths, mine, attempt.attempt_id)
    )
    assert in_confirm.wait(10)
    revisit, revisit_outcome = _run(
        lambda: _consider_q(
            store, mine_id, revisit=True, units=[_goal("target-q2", "rejected")]
        )
    )
    time.sleep(0.3)  # the Revisit reaches the write lock and waits there
    go.set()
    assert in_flight.wait(10)
    revisit.join(10)
    finish.set()
    push.join(10)

    assert isinstance(revisit_outcome.get("error"), PublicationInProgressError)
    assert "error" not in push_outcome
    checkpoint = push_outcome["value"]
    [entry] = [e for e in checkpoint.manifest.provenance if e.source == SOURCE_Q]
    assert [(u.unit.unit_id, u.disposition) for u in entry.units] == [
        ("target-q1", "retained")
    ]
    assert bookkeeping.read_draft(store, mine_id).pending_sources == ()


def test_a_units_source_publishes_once_and_leaves_no_empty_entry(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    """R2-S2, the reviewer's five Pushes: a `units` source holding one user note
    is published once, under a scope that carries it, and is then gone."""
    mine_id = _origin_id(mine)
    bookkeeping.record_consideration(
        store,
        mine_id,
        source_checkpoint=SOURCE_P,
        kind="units",
        scope=["user_notes", "main_agent"],
        revisit=False,
        units=[_file_unit("user_note_file", "user-notes/only.md")],
    )
    seen = []
    for scope in (
        ["main_agent"],
        ["user_notes"],
        ["user_notes"],
        ["user_notes"],
        ["main_agent"],
    ):
        checkpoint_id = _push(store, mine, scope)
        manifest = OriginStore(mine.root).read_checkpoint(checkpoint_id).manifest
        entry = next((e for e in manifest.provenance if e.source == SOURCE_P), None)
        row = next(
            (
                p
                for p in bookkeeping.read_draft(store, mine_id).pending_sources
                if p.source_checkpoint == SOURCE_P
            ),
            None,
        )
        seen.append(
            (
                None if entry is None else (entry.kind, entry.scope, len(entry.units)),
                None if row is None else (row.scope, len(row.units)),
            )
        )

    assert seen == [
        (None, (("main_agent", "user_notes"), 1)),
        (("units", ("user_notes",), 1), None),
        (None, None),
        (None, None),
        (None, None),
    ]


def test_a_narrowed_source_is_no_parent_until_a_push_carries_a_remaining_key(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    """The addendum: once a narrower Push published a source's research state,
    a second Push under the same scope publishes no repeated parent and no empty
    entry, and a Push carrying a remaining key publishes the remainder once."""
    mine_id = _origin_id(mine)
    bookkeeping.record_consideration(
        store,
        mine_id,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=["user_notes", "main_agent"],
        revisit=False,
        units=[
            _goal("target-q1"),
            _file_unit("main_agent_file", ".openphysics/main_agent/b.md"),
        ],
    )

    def q_entry(checkpoint_id: str):
        manifest = OriginStore(mine.root).read_checkpoint(checkpoint_id).manifest
        return next((e for e in manifest.provenance if e.source == SOURCE_Q), None)

    first = _push(store, mine, ["user_notes"])
    entry = q_entry(first)
    assert (entry.kind, entry.scope, [u.unit.family for u in entry.units]) == (
        "full",
        ("user_notes",),
        ["goal"],
    )
    [kept] = bookkeeping.read_draft(store, mine_id).pending_sources
    assert (kept.scope, kept.research_published) == (("main_agent",), True)

    second = _push(store, mine, ["user_notes"])
    assert q_entry(second) is None
    assert bookkeeping.read_draft(store, mine_id).pending_sources == (kept,)

    third = _push(store, mine, ["user_notes", "main_agent"])
    entry = q_entry(third)
    assert (entry.kind, entry.scope, [u.unit.family for u in entry.units]) == (
        "full",
        ("main_agent",),
        ["main_agent_file"],
    )
    assert bookkeeping.read_draft(store, mine_id).pending_sources == ()


def test_a_fresh_source_under_keys_the_push_omits_is_still_a_parent(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    """A row whose research state is unpublished is published as a parent with
    scope () under a Push that carries none of its keys, and only once."""
    mine_id = _origin_id(mine)
    bookkeeping.record_consideration(
        store,
        mine_id,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=["main_agent"],
        revisit=False,
        units=[_goal("target-q1")],
    )

    first = _push(store, mine, ["user_notes"])
    manifest = OriginStore(mine.root).read_checkpoint(first).manifest
    [entry] = [e for e in manifest.provenance if e.source == SOURCE_Q]
    assert (entry.kind, entry.scope, [u.unit.unit_id for u in entry.units]) == (
        "full",
        (),
        ["target-q1"],
    )

    second = _push(store, mine, ["user_notes"])
    manifest = OriginStore(mine.root).read_checkpoint(second).manifest
    assert [e.source for e in manifest.provenance] == [first]


# --- the gate: an unreachable origin --------------------------------------


def _vanish_while_writing_objects(monkeypatch, origin: OriginStore, away: Path) -> None:
    """The folder goes away after the first object is in place."""
    real = OriginStore._place
    calls = {"count": 0}

    def _place(self, temporary, path):
        calls["count"] += 1
        if calls["count"] == 2:
            os.rename(origin.root, away)
        return real(self, temporary, path)

    monkeypatch.setattr(OriginStore, "_place", _place)


def _vanish_before_the_checkpoint(monkeypatch, origin: OriginStore, away: Path) -> None:
    real = OriginStore.write_checkpoint

    def write_checkpoint(self, manifest, **kwargs):
        os.rename(origin.root, away)
        return real(self, manifest, **kwargs)

    monkeypatch.setattr(OriginStore, "write_checkpoint", write_checkpoint)


@pytest.mark.parametrize(
    ("vanish", "kept"),
    [
        (_vanish_while_writing_objects, "prepared"),
        (_vanish_before_the_checkpoint, "objects_written"),
    ],
)
def test_an_unreachable_origin_keeps_the_state_and_a_retry_verifies(
    store: OpenPhysicsStore,
    mine: OriginStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    vanish,
    kept: str,
) -> None:
    away = tmp_path / "mine-away"
    mine_id = _origin_id(mine)
    attempt = _preview(store, mine, ["user_notes"])
    with monkeypatch.context() as patch:
        vanish(patch, mine, away)
        with pytest.raises(PublicationUnverifiedError):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)

    row = store.get_sharing_publish_attempt(attempt.attempt_id)
    assert row["state"] == kept
    assert "could not be reached" in row["detail"]
    assert bookkeeping.read_draft(store, mine_id).base_checkpoint is None
    written_before = {path.name for path in _origin_objects(OriginStore(away))}

    os.rename(away, mine.root)
    durable: list[Path] = []
    real_write = origin_module.write_durably
    real_place = OriginStore._place

    def stand_in_write_durably(path, payload, **kwargs):
        durable.append(Path(path))
        return real_write(path, payload, **kwargs)

    def _place(self, temporary, path):
        durable.append(Path(path))
        return real_place(self, temporary, path)

    monkeypatch.setattr(origin_module, "write_durably", stand_in_write_durably)
    monkeypatch.setattr(OriginStore, "_place", _place)
    publish_attempt(store, store.paths, OriginStore(mine.root), attempt.attempt_id)

    # The retry wrote only what the interrupted run had not: no object twice,
    # and the one checkpoint.
    assert not written_before & {path.name for path in durable}
    assert durable[-1] == mine.checkpoint_path(attempt.checkpoint_id)
    _assert_published_once(store, mine, attempt)


def test_an_origin_unreachable_at_confirmation_leaves_the_preview(
    store: OpenPhysicsStore, mine: OriginStore, tmp_path: Path
) -> None:
    attempt = _preview(store, mine)
    away = tmp_path / "mine-away"
    os.rename(mine.root, away)

    with pytest.raises(PublicationUnverifiedError):
        publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert _state(store, attempt) == "previewed"
    assert list((away / "objects").rglob("*")) == []

    os.rename(away, mine.root)
    publish_attempt(store, store.paths, OriginStore(mine.root), attempt.attempt_id)
    _assert_published_once(store, mine, attempt)


def test_recovery_keeps_an_attempt_whose_origin_stops_answering(
    store: OpenPhysicsStore,
    mine: OriginStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempt = _preview(store, mine)
    with monkeypatch.context() as patch:
        _crash_before_the_checkpoint(patch, store, attempt)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    with monkeypatch.context() as patch:
        _vanish_before_the_checkpoint(patch, mine, tmp_path / "mine-away")
        acted = recover_push(store, store.paths, OriginStore(mine.root))

    [kept] = acted
    assert (kept.attempt_id, kept.state) == (attempt.attempt_id, "objects_written")
    assert "could not be reached" in kept.detail


def test_recovery_records_a_published_attempt_without_its_origin(
    store: OpenPhysicsStore,
    mine: OriginStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Step 5 is local: a crash after publication is recorded at the next
    daemon start even while the origin's folder is away."""
    attempt = _preview(store, mine)
    with monkeypatch.context() as patch:
        _crash_while_recording(patch, store, attempt)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    os.rename(mine.root, tmp_path / "mine-away")

    with pytest.raises(OriginUnavailableError):
        recover_push(store, store.paths, OriginStore(mine.root))

    assert _state(store, attempt) == "recorded"
    draft = bookkeeping.read_draft(store, attempt.origin_id)
    assert draft.base_checkpoint == attempt.checkpoint_id


def test_a_published_attempt_is_recorded_without_reading_its_origin(
    store: OpenPhysicsStore,
    mine: OriginStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`publish_attempt` checks the handle only for an attempt yet to publish
    its checkpoint: step 5 is local, so a retry records a `published` attempt
    while its origin's folder is away, and answers it once recorded."""
    attempt = _preview(store, mine)
    with monkeypatch.context() as patch:
        _crash_while_recording(patch, store, attempt)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert _state(store, attempt) == "published"
    os.rename(mine.root, tmp_path / "mine-away")
    away = OriginStore(mine.root)

    checkpoint = publish_attempt(store, store.paths, away, attempt.attempt_id)

    assert checkpoint.checkpoint_id == attempt.checkpoint_id
    assert _state(store, attempt) == "recorded"
    assert bookkeeping.read_draft(store, attempt.origin_id).base_checkpoint == attempt.checkpoint_id
    assert publish_attempt(store, store.paths, away, attempt.attempt_id) == checkpoint


def test_the_handle_must_be_the_attempts_origin(
    store: OpenPhysicsStore, mine: OriginStore, group: OriginStore
) -> None:
    """A refused call leaves the attempt previewed, so the next daemon start
    abandons it rather than publishing it."""
    attempt = _preview(store, mine)
    with pytest.raises(ValidationError):
        publish_attempt(store, store.paths, group, attempt.attempt_id)
    assert _state(store, attempt) == "previewed"

    recover_push(store, store.paths, OriginStore(mine.root))

    assert _state(store, attempt) == "abandoned"
    assert mine.list_checkpoint_ids() == ()
    assert group.list_checkpoint_ids() == ()
    assert _origin_objects(group) == []


# --- staging after confirmation -------------------------------------------


def _crash_at_the_first_object(monkeypatch) -> None:
    def _place(self, temporary, path):
        raise SimulatedCrash("at the first object")

    monkeypatch.setattr(OriginStore, "_place", _place)


@pytest.mark.parametrize("damage", ["lost", "torn"])
def test_recovery_abandons_a_prepared_attempt_whose_staging_is_damaged(
    store: OpenPhysicsStore,
    mine: OriginStore,
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    """Before the irreversible boundary a lost or torn staged object leaves
    nothing to publish: the attempt is abandoned with a sentence, and recovery
    carries on rather than raising."""
    attempt = _preview(store, mine)
    with monkeypatch.context() as patch:
        _crash_at_the_first_object(patch)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    lost = sorted(_staged_objects(store, attempt))[0]
    if damage == "lost":
        lost.unlink()
    else:
        lost.write_bytes(b"")

    acted = recover_push(store, store.paths, OriginStore(mine.root))

    [abandoned] = acted
    assert (abandoned.attempt_id, abandoned.state) == (attempt.attempt_id, "abandoned")
    assert abandoned.detail == (
        f"abandoned: the staged copy of object {lost.name} is missing or torn, "
        "and the origin does not hold it"
    )
    assert mine.list_checkpoint_ids() == ()
    assert bookkeeping.read_draft(store, attempt.origin_id).base_checkpoint is None


def test_an_attempt_past_objects_written_needs_no_staging(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From `objects_written` on, every object is in the origin and is verified
    there."""
    attempt = _preview(store, mine)
    with monkeypatch.context() as patch:
        _crash_before_the_checkpoint(patch, store, attempt)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    shutil.rmtree(_staging_root(store) / attempt.attempt_id)

    recover_push(store, store.paths, OriginStore(mine.root))

    _assert_published_once(store, mine, attempt)


def _resume(route: str, store: OpenPhysicsStore, origin: OriginStore, attempt: PublishAttempt) -> None:
    """The attempt's retry, or its recovery at a daemon's start."""
    if route == "retry":
        publish_attempt(store, store.paths, OriginStore(origin.root), attempt.attempt_id)
    else:
        recover_push(store, store.paths, OriginStore(origin.root))


@pytest.mark.parametrize("route", ["retry", "recovery"])
@pytest.mark.parametrize("stop", ["checkpoints", "objects", "notes"])
def test_a_resumed_push_makes_durable_every_directory_a_stopped_run_entered(
    store: OpenPhysicsStore,
    mine: OriginStore,
    monkeypatch: pytest.MonkeyPatch,
    stop: str,
    route: str,
) -> None:
    """A run stopped at the fsync of `checkpoints/` inside `write_database`, at
    the fsync of the origin's `objects/`, or at the fsync of `notes/` after the
    note's replace, is resumed: before the manifest is written, `checkpoints/`,
    the checkpoint's directory, `objects/` and the origin's folder are each
    fsynced, those that stand before the database is written too, and a
    `notes/` the note was placed in is fsynced by the resumed run
    (library-031)."""
    bookkeeping.select_scope(store, _origin_id(mine), ())
    attempt = prepare_push(
        store, store.paths, mine, collaborator_name="Ada", scope=(), label="Two-loop check"
    )
    stopped_at = mine.root / stop
    real_fsync = origin_module._fsync_directory
    stops: list[Path] = []

    def stop_there(directory: Path) -> None:
        if Path(directory) == stopped_at and not stops:
            stops.append(Path(directory))
            raise SimulatedCrash(f"at the fsync of {stop}/")
        real_fsync(directory)

    with monkeypatch.context() as patch:
        patch.setattr(origin_module, "_fsync_directory", stop_there)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert stops == [stopped_at]

    timeline: list[tuple[str, Path]] = []
    real_replace = os.replace

    def fsync(directory: Path) -> None:
        timeline.append(("fsync", Path(directory)))
        real_fsync(directory)

    def replace(source, destination) -> None:
        timeline.append(("replace", Path(destination)))
        real_replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(origin_module, "_fsync_directory", fsync)
        patch.setattr(origin_module.os, "replace", replace)
        _resume(route, store, mine, attempt)

    _assert_published_once(store, mine, attempt)
    fsynced = [path for kind, path in timeline if kind == "fsync"]
    if stop == "notes":
        assert mine.root / "notes" in fsynced
        return
    database = ("replace", mine.database_path(attempt.checkpoint_id))
    if database in timeline:
        before_database = {
            path for kind, path in timeline[: timeline.index(database)] if kind == "fsync"
        }
        for directory in (mine.root / "checkpoints", mine.root / "objects", mine.root):
            assert directory in before_database, directory
    manifest = timeline.index(("replace", mine.checkpoint_path(attempt.checkpoint_id)))
    before = {path for kind, path in timeline[:manifest] if kind == "fsync"}
    for directory in (
        mine.root / "checkpoints",
        mine.checkpoint_path(attempt.checkpoint_id).parent,
        mine.root / "objects",
        mine.root,
    ):
        assert directory in before, directory


def test_a_prepared_attempt_whose_origin_lost_its_empty_objects_is_recorded(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder a transport delivered without its empty `objects/` resumes:
    a directory that does not stand is not fsynced, and the write makes it
    (library-031)."""
    attempt = _preview(store, mine)
    with monkeypatch.context() as patch:
        _crash_at_the_first_object(patch)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert _state(store, attempt) == "prepared"
    shutil.rmtree(mine.root / "objects")

    recover_push(store, store.paths, OriginStore(mine.root))

    _assert_published_once(store, mine, attempt)


def test_a_prepared_attempt_whose_notes_cannot_be_opened_is_recorded(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch, unreadable
) -> None:
    """A `notes/` this user cannot open is passed over, as a note that cannot
    be written is: the resumed Push is recorded (library-031)."""
    bookkeeping.select_scope(store, _origin_id(mine), ())
    attempt = prepare_push(
        store, store.paths, mine, collaborator_name="Ada", scope=(), label="Two-loop check"
    )
    with monkeypatch.context() as patch:
        _crash_at_the_first_object(patch)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert _state(store, attempt) == "prepared"
    notes = mine.root / "notes"
    notes.mkdir()
    unreadable(notes, 0o300)

    recover_push(store, store.paths, OriginStore(mine.root))

    assert _state(store, attempt) == "recorded"
    assert bookkeeping.read_draft(store, attempt.origin_id).base_checkpoint == attempt.checkpoint_id


def test_a_push_after_an_abandoned_one_makes_durable_what_that_one_entered(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Push stopped after its step 2 placed objects into `<aa>` directories
    it made, before it fsynced them, and then abandoned: the next Push, which
    finds those objects held whole, fsyncs each such `<aa>` and `objects/`
    before it writes its manifest."""
    first = _preview(store, mine)
    objects = mine.root / "objects"
    real_fsync = origin_module._fsync_directory

    def stop_at_an_aa(directory: Path) -> None:
        if Path(directory).parent == objects:
            raise SimulatedCrash("before the fsync of an objects/<aa>/")
        real_fsync(directory)

    with monkeypatch.context() as patch:
        patch.setattr(origin_module, "_fsync_directory", stop_at_an_aa)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, first.attempt_id)
    placed = {path.parent for path in _origin_objects(mine)}
    assert placed
    abandon_attempt(store, first.attempt_id)
    assert _state(store, first) == "abandoned"

    second = _preview(store, mine)
    timeline: list[tuple[str, Path]] = []
    real_replace = os.replace

    def fsync(directory: Path) -> None:
        timeline.append(("fsync", Path(directory)))
        real_fsync(directory)

    def replace(source, destination) -> None:
        timeline.append(("replace", Path(destination)))
        real_replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(origin_module, "_fsync_directory", fsync)
        patch.setattr(origin_module.os, "replace", replace)
        publish_attempt(store, store.paths, mine, second.attempt_id)

    assert _state(store, second) == "recorded"
    manifest = timeline.index(("replace", mine.checkpoint_path(second.checkpoint_id)))
    before = {path for kind, path in timeline[:manifest] if kind == "fsync"}
    assert placed | {objects} <= before


def test_an_abandonment_stopped_inside_its_removal_leaves_the_attempt_as_it_was(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An abandonment removes the attempt's copies from its origin before it
    records `abandoned`: one stopped inside the removal leaves the attempt in
    the state it had, and the next abandonment removes every copy and records
    it."""
    attempt = _preview(store, mine)
    with monkeypatch.context() as patch:
        _crash_at_the_first_object(patch)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert _state(store, attempt) == "prepared"
    name = sorted(_named(store, mine, attempt))[0]
    copies = [
        mine.object_path(name).parent / f".{name}.{attempt.attempt_id}.tmp",
        mine.checkpoint_path(attempt.checkpoint_id).parent
        / f".checkpoint.json.{attempt.attempt_id}.tmp",
    ]
    for copy in copies:
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(b"left by a stopped run")

    def stopped(self, *args, **kwargs) -> None:
        raise SimulatedCrash("inside the removal")

    with monkeypatch.context() as patch:
        patch.setattr(OriginStore, "remove_temporaries", stopped)
        with pytest.raises(SimulatedCrash):
            abandon_attempt(store, attempt.attempt_id)
    assert _state(store, attempt) == "prepared"
    assert all(copy.is_file() for copy in copies)

    abandon_attempt(store, attempt.attempt_id)

    assert _state(store, attempt) == "abandoned"
    assert not any(copy.exists() for copy in copies)


# --- abandonment and recovery ---------------------------------------------


def test_recovery_abandons_every_preview_and_sweeps_what_nothing_needs(
    store: OpenPhysicsStore, mine: OriginStore, group: OriginStore
) -> None:
    ours = _preview(store, mine)
    theirs = _preview(store, group)
    orphan = _staging_root(store) / "push-capture-0123456789abcdef"
    orphan.mkdir(parents=True)
    install = _staging_root(store) / "install-0123456789abcdef"
    install.mkdir(parents=True)

    acted = recover_push(store, store.paths, OriginStore(mine.root))

    assert {(a.attempt_id, a.state) for a in acted} == {
        (ours.attempt_id, "abandoned"),
        (theirs.attempt_id, "abandoned"),
    }
    assert sorted(path.name for path in _staging_root(store).iterdir()) == [
        install.name
    ]
    assert mine.list_checkpoint_ids() == ()
    with pytest.raises(ConflictError):
        publish_attempt(store, store.paths, mine, ours.attempt_id)


def _recorded_temporary_removals(monkeypatch: pytest.MonkeyPatch) -> list[tuple[set[str], str]]:
    """Record each call of the origin handle's `remove_temporaries` (sharing.md
    § `origin.py`) in place of its removal."""
    calls: list[tuple[set[str], str]] = []

    def remove_temporaries(self, object_hashes, *, owner, checkpoint_id=None):
        calls.append((set(object_hashes), owner))

    monkeypatch.setattr(OriginStore, "remove_temporaries", remove_temporaries, raising=False)
    return calls


def test_abandoning_an_attempt_that_reached_prepared_removes_its_temporaries(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An attempt a process left inside step 2 and then abandoned has the copies
    it named for itself removed from its origin, one for every object it needs;
    a preview, which wrote nothing into the origin, has none to remove."""
    calls = _recorded_temporary_removals(monkeypatch)
    previewed = _preview(store, mine)
    abandon_attempt(store, previewed.attempt_id)
    assert calls == []

    attempt = _preview(store, mine)
    with monkeypatch.context() as patch:
        _crash_at_the_first_object(patch)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert _state(store, attempt) == "prepared"

    abandon_attempt(store, attempt.attempt_id)

    assert _state(store, attempt) == "abandoned"
    ((names, owner),) = calls
    assert owner == attempt.attempt_id
    assert names >= _named(store, mine, attempt)


def test_an_origin_that_cannot_answer_does_not_hold_up_an_abandonment(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The removal is made where the origin answers: a `prepared` attempt is
    abandoned without its origin (sharing.md § `publish.py`)."""

    def remove_temporaries(self, object_hashes, *, owner, checkpoint_id=None):
        raise OSError("the origin's folder does not answer")

    monkeypatch.setattr(OriginStore, "remove_temporaries", remove_temporaries, raising=False)
    attempt = _preview(store, mine)
    with monkeypatch.context() as patch:
        _crash_at_the_first_object(patch)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)

    abandon_attempt(store, attempt.attempt_id)

    assert _state(store, attempt) == "abandoned"
    assert not (_staging_root(store) / attempt.attempt_id).exists()


def test_a_push_whose_staged_rows_cannot_be_read_locally_keeps_its_attempt(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rows' read of the Push's scratch copy failing for a reason of the
    machine's: a retry keeps the attempt and reports its origin as not
    reached, a recovery keeps it, and an abandonment passes over it."""
    import sqlite3

    from openphysics.sharing import database

    attempt = _preview(store, mine)
    with monkeypatch.context() as patch:
        _crash_at_the_first_object(patch)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert _state(store, attempt) == "prepared"

    def failing(_conn: object) -> object:
        error = sqlite3.OperationalError("disk I/O error")
        error.sqlite_errorcode = sqlite3.SQLITE_IOERR_READ  # type: ignore[attr-defined]
        raise error

    monkeypatch.setattr(database, "checkpoint_file_rows", failing)

    with pytest.raises(PublicationUnverifiedError):
        publish_attempt(store, store.paths, mine, attempt.attempt_id)
    row = store.get_sharing_publish_attempt(attempt.attempt_id)
    assert row["state"] == "prepared"
    assert "could not be reached while reading the checkpoint's database" in row["detail"]
    assert "disk I/O error" in row["detail"]

    acted = recover_push(store, store.paths, OriginStore(mine.root))
    assert [(kept.attempt_id, kept.state) for kept in acted] == [(attempt.attempt_id, "prepared")]

    abandon_attempt(store, attempt.attempt_id)
    assert _state(store, attempt) == "abandoned"
    assert not (_staging_root(store) / attempt.attempt_id).exists()
    assert mine.list_checkpoint_ids() == ()


def test_an_unpublished_attempt_can_be_abandoned(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    previewed = _preview(store, mine)
    abandon_attempt(store, previewed.attempt_id)
    assert _state(store, previewed) == "abandoned"
    assert not (_staging_root(store) / previewed.attempt_id).exists()
    abandon_attempt(store, previewed.attempt_id)

    written = _preview(store, mine)
    with monkeypatch.context() as patch:
        _crash_before_the_checkpoint(patch, store, written)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, written.attempt_id)
    abandon_attempt(store, written.attempt_id)
    assert _state(store, written) == "abandoned"
    assert mine.list_checkpoint_ids() == ()


@pytest.mark.parametrize("crash", ["after step 4", "during step 5"])
def test_a_published_attempt_cannot_be_abandoned(
    store: OpenPhysicsStore,
    mine: OriginStore,
    monkeypatch: pytest.MonkeyPatch,
    crash: str,
) -> None:
    """After publication the checkpoint stays, and recovery records it — even
    when the manifest landed before the state that says so."""
    inject, left_in = CRASHES[crash]
    attempt = _preview(store, mine)
    with monkeypatch.context() as patch:
        inject(patch, store, attempt)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)

    with pytest.raises(ConflictError):
        abandon_attempt(store, attempt.attempt_id)
    assert _state(store, attempt) == left_in

    publish_attempt(store, store.paths, mine, attempt.attempt_id)
    _assert_published_once(store, mine, attempt)


def test_abandoning_waits_for_an_origin_that_cannot_answer(
    store: OpenPhysicsStore,
    mine: OriginStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempt = _preview(store, mine)
    with monkeypatch.context() as patch:
        _crash_after_the_checkpoint(patch, store, attempt)
        with pytest.raises(SimulatedCrash):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    os.rename(mine.root, tmp_path / "mine-away")

    with pytest.raises(PublicationUnverifiedError):
        abandon_attempt(store, attempt.attempt_id)
    assert _state(store, attempt) == "objects_written"


# --- durability, made in batches (§ Write order) ----------------------------


def _many_files(project_file, count: int) -> FakeFileFamily:
    """A file family of ``count`` files, each its own object."""
    return FakeFileFamily(
        file_plans=tuple(
            project_file(f"write-up/part{index:04d}.tex", f"S{index}\n")
            for index in range(count)
        )
    )


def test_a_first_push_makes_its_copies_durable_together_and_each_directory_once(
    store: OpenPhysicsStore,
    mine: OriginStore,
    register_families,
    project_file,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Past 64 files one `syncfs` per file system stands for an fsync of each:
    once for the staged copies at confirmation and once for the origin's
    temporary copies at step 2; each objects/<aa>/ directory is fsynced once."""
    register_families(_many_files(project_file, 150))
    attempt = _preview(store, mine)
    synced: list[int] = []
    fsynced_files: list[Path] = []
    fsynced_directories: list[Path] = []
    real_directory = origin_module._fsync_directory
    monkeypatch.setattr(origin_module, "_syncfs", lambda: lambda fd: synced.append(fd) or 0)
    monkeypatch.setattr(origin_module, "_file_system_type", lambda directory: XFS)
    monkeypatch.setattr(origin_module, "_fsync_file", lambda path: fsynced_files.append(path))

    def fsync_directory(directory):
        fsynced_directories.append(Path(directory))
        return real_directory(directory)

    monkeypatch.setattr(origin_module, "_fsync_directory", fsync_directory)

    publish_attempt(store, store.paths, mine, attempt.attempt_id)

    _assert_published_once(store, mine, attempt)
    assert len(synced) == 2 and fsynced_files == []
    object_directories = {path.parent for path in _origin_objects(mine)}
    counted = [d for d in fsynced_directories if d in object_directories]
    assert sorted(counted) == sorted(object_directories)


def test_a_push_confirmation_reads_only_the_staged_copies_the_origin_lacks(
    store: OpenPhysicsStore,
    mine: OriginStore,
    register_families,
    project_file,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later Push revising one unit makes durable only the staged copies of
    the objects the origin does not hold; a torn staged copy of an object the
    origin already holds whole is not needed and does not refuse the Push."""
    register_families(_many_files(project_file, 20))
    _push(store, mine)
    project_file("write-up/part0003.tex", "S3, revised\n")
    attempt = _preview(store, mine)
    staged = _staged_objects(store, attempt)
    absent = {path.name for path in staged if not mine.verify_object(path.name)}
    held = sorted(path for path in staged if path.name not in absent)
    assert absent and held
    held[0].write_bytes(b"")
    durable: list[set[str]] = []
    real = publish.make_durable

    def make_durable(paths):
        paths = list(paths)
        durable.append({Path(path).name for path in paths})
        return real(paths)

    monkeypatch.setattr(publish, "make_durable", make_durable)

    publish_attempt(store, store.paths, mine, attempt.attempt_id)

    assert durable == [absent | {"database.db.xz"}]
    assert _state(store, attempt) == "recorded"
    assert all(mine.verify_object(name) for name in _named(store, mine, attempt))


@pytest.mark.parametrize("label", ["Two-loop check", None])
def test_confirmation_makes_the_staged_note_durable_with_the_staged_files(
    store: OpenPhysicsStore,
    mine: OriginStore,
    monkeypatch: pytest.MonkeyPatch,
    label: str | None,
) -> None:
    """The label and message a preview staged as `note.json` are made durable
    with the staged database and objects, before the attempt is `prepared`; an
    attempt with no note makes the staged files alone durable (library-032)."""
    bookkeeping.select_scope(store, _origin_id(mine), ())
    attempt = prepare_push(
        store, store.paths, mine, collaborator_name="Ada", scope=(), label=label
    )
    staging = _staging_root(store) / attempt.attempt_id
    note = staging / "note.json"
    assert note.is_file() == (label is not None)
    staged = {staging / "database.db.xz", *_staged_objects(store, attempt)}
    assert len(staged) > 1
    durable: list[tuple[set[Path], str]] = []
    real = publish.make_durable

    def make_durable(paths):
        paths = list(paths)
        durable.append(({Path(path) for path in paths}, _state(store, attempt)))
        return real(paths)

    monkeypatch.setattr(publish, "make_durable", make_durable)

    publish_attempt(store, store.paths, mine, attempt.attempt_id)

    [(made, state)] = durable
    assert state == "previewed"
    assert made == (staged | {note} if label is not None else staged)
    assert _state(store, attempt) == "recorded"


def test_confirmation_makes_the_staging_durable_up_to_the_directory_holding_it(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before the attempt is `prepared`, the confirmation fsyncs the attempt's
    staging directory, `staging/` and the directory holding `staging/`
    (library-018)."""
    attempt = _preview(store, mine)
    staging = _staging_root(store)
    fsynced: list[tuple[Path, str]] = []
    real = origin_module._fsync_directory

    def recording(directory: Path) -> None:
        fsynced.append((Path(directory), _state(store, attempt)))
        real(directory)

    monkeypatch.setattr(origin_module, "_fsync_directory", recording)

    publish_attempt(store, store.paths, mine, attempt.attempt_id)

    at_confirmation = {directory for directory, state in fsynced if state == "previewed"}
    assert {staging / attempt.attempt_id, staging, staging.parent} <= at_confirmation


def test_a_torn_staged_copy_of_an_object_the_origin_lacks_refuses_the_confirmation(
    store: OpenPhysicsStore, mine: OriginStore, register_families, project_file
) -> None:
    register_families(_many_files(project_file, 5))
    _push(store, mine)
    project_file("write-up/part0001.tex", "S1, revised\n")
    attempt = _preview(store, mine)
    (absent,) = [path for path in _staged_objects(store, attempt) if not mine.verify_object(path.name)]
    absent.write_bytes(b"")

    with pytest.raises(ConflictError, match="missing or torn"):
        publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert _state(store, attempt) == "abandoned"


def test_files_are_made_durable_by_one_syncfs_per_file_system_past_the_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    few = [tmp_path / "few" / f"{index}" for index in range(3)]
    many = [tmp_path / "many" / str(index % 7) / f"{index}" for index in range(100)]
    for path in (*few, *many):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    synced: list[int] = []
    fsynced: list[Path] = []
    monkeypatch.setattr(origin_module, "_syncfs", lambda: lambda fd: synced.append(fd) or 0)
    monkeypatch.setattr(origin_module, "_file_system_type", lambda directory: XFS)
    real = origin_module._fsync_file
    monkeypatch.setattr(origin_module, "_fsync_file", lambda path: fsynced.append(path) or real(path))

    origin_module.make_durable(few)
    assert fsynced == few and synced == []

    fsynced.clear()
    origin_module.make_durable(many)
    assert fsynced == [] and len(synced) == 1

    monkeypatch.setattr(origin_module, "_syncfs", lambda: None)
    origin_module.make_durable(many)
    assert sorted(fsynced) == sorted(many)


def _fsynced_alone(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    fsynced: list[Path] = []
    real = origin_module._fsync_file
    monkeypatch.setattr(origin_module, "_fsync_file", lambda path: fsynced.append(path) or real(path))
    return fsynced


def test_a_failing_syncfs_fsyncs_each_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import errno

    files = [tmp_path / f"{index}" for index in range(100)]
    for path in files:
        path.write_bytes(b"x")
    calls: list[int] = []

    def failing(descriptor):
        calls.append(descriptor)
        origin_module.ctypes.set_errno(errno.EIO)
        return -1

    monkeypatch.setattr(origin_module, "_syncfs", lambda: failing)
    monkeypatch.setattr(origin_module, "_file_system_type", lambda directory: XFS)
    fsynced = _fsynced_alone(monkeypatch)

    origin_module.make_durable(files)

    assert len(calls) == 1 and sorted(fsynced) == sorted(files)


@pytest.mark.parametrize(
    ("file_system", "mount", "by_syncfs"),
    [
        (0xEF53, "ext4", True),
        (0xEF53, "ext3", False),
        (0xEF53, "ext2", False),
        (0xEF53, None, False),
        (0x58465342, "xfs", True),
        (0x9123683E, "btrfs", True),
        (0x9123683E, None, True),
        (0x01021994, "tmpfs", True),
        (0x65735546, "fuse.sshfs", False),
        (0x6969, "nfs", False),
        (None, None, False),
    ],
    ids=[
        "ext4", "ext3", "ext2", "ext-no-mount", "xfs", "btrfs", "btrfs-subvolume",
        "tmpfs", "fuse", "nfs", "no-statfs",
    ],
)
def test_syncfs_stands_for_the_fsyncs_only_on_a_file_system_known_to_honour_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_system: int | None,
    mount: str | None,
    by_syncfs: bool,
) -> None:
    files = [tmp_path / f"{index}" for index in range(100)]
    for path in files:
        path.write_bytes(b"x")
    synced: list[int] = []
    monkeypatch.setattr(origin_module, "_syncfs", lambda: lambda fd: synced.append(fd) or 0)
    monkeypatch.setattr(origin_module, "_file_system_type", lambda directory: file_system)
    monkeypatch.setattr(origin_module, "_mount_type", lambda directory: mount)
    fsynced = _fsynced_alone(monkeypatch)

    origin_module.make_durable(files)

    if by_syncfs:
        assert len(synced) == 1 and fsynced == []
    else:
        assert synced == [] and sorted(fsynced) == sorted(files)


#: The types the mount table names for the file systems `statfs` tells by
#: their magic number: ext's three, which share one, and the three whose
#: `syncfs` stands for the fsyncs.
_MOUNT_TYPES = {
    0xEF53: {"ext2", "ext3", "ext4"},
    0x58465342: {"xfs"},
    0x9123683E: {"btrfs"},
    0x01021994: {"tmpfs"},
}


def test_statfs_names_the_file_system_holding_a_directory(tmp_path: Path) -> None:
    """On Linux the magic number `statfs` reports and the type the mount table
    names: on ext, whose three types share one number, a type always; on any
    other file system, the name the mount table gives where it names the
    directory's device, the one `statfs`'s number stands for, and `None`
    allowed where it names no line, as for a directory on a btrfs subvolume.
    Elsewhere neither."""
    import sys

    kind = origin_module._file_system_type(tmp_path)
    mount = origin_module._mount_type(tmp_path)
    if sys.platform.startswith("linux"):
        assert isinstance(kind, int) and kind > 0
        if kind == 0xEF53:
            assert mount in _MOUNT_TYPES[kind]
        elif mount is not None:
            assert isinstance(mount, str) and mount
            assert mount in _MOUNT_TYPES.get(kind, {mount})
    else:
        assert kind is None and mount is None


def _mount_table(text: str) -> type:
    """A stand-in for `Path` that reads ``text`` as `/proc/self/mountinfo`."""

    class _MountTable:
        def __init__(self, path: str) -> None:
            assert str(path) == "/proc/self/mountinfo"

        def read_text(self, encoding: str = "utf-8") -> str:
            return text

    return _MountTable


def _mount_line(device: str, file_system: str, optional: str = "") -> str:
    """One mount table line: its id, its parent's, `major:minor`, root, mount
    point, options, the optional fields, ` - `, the type, the source and the
    super block's options."""
    return f"36 35 {device} / /mnt rw,relatime {optional}- {file_system} /dev/sdz1 rw\n"


@pytest.mark.skipif(not hasattr(os, "major"), reason="device numbers are read with os.major")
@pytest.mark.parametrize(
    ("named", "file_system", "optional", "mount"),
    [
        (True, "ext4", "", "ext4"),
        (True, "vfat", "", "vfat"),
        (True, "btrfs", "shared:29 master:4 ", "btrfs"),
        (False, "ext4", "", None),
    ],
    ids=["ext4", "vfat", "btrfs-after-optional-fields", "no-line"],
)
def test_the_mount_type_is_the_one_the_mount_table_names_for_the_directorys_device(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    named: bool,
    file_system: str,
    optional: str,
    mount: str | None,
) -> None:
    """The line whose `major:minor` is the directory's device names the type,
    after the ` - ` that ends its optional fields; a line whose device only
    begins with the same digits names none, and where no line names the
    device there is no type."""
    device = os.stat(tmp_path).st_dev
    major, minor = os.major(device), os.minor(device)
    listed = f"{major}:{minor}" if named else f"{major}:{minor + 1}"
    table = _mount_line(f"{major}:{minor}1", "nfs") + _mount_line(listed, file_system, optional)
    monkeypatch.setattr(origin_module, "Path", _mount_table(table))

    assert origin_module._mount_type(tmp_path) == mount


def test_each_temporary_copy_is_made_durable_before_it_is_placed(
    mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§ Write order: a temporary sibling is made durable and then moved into
    place, and the directories are made durable after the objects are placed."""
    durable: set[Path] = set()
    events: list[str] = []
    real_durable = origin_module.make_durable
    real_place = OriginStore._place
    real_directories = origin_module.fsync_directories

    def make_durable(paths):
        paths = [Path(path) for path in paths]
        durable.update(paths)
        events.append("durable")
        return real_durable(paths)

    def _place(self, temporary, path):
        assert Path(temporary) in durable, f"{temporary} placed before it was made durable"
        events.append("place")
        return real_place(self, temporary, path)

    def fsync_directories(directories):
        events.append("directories")
        return real_directories(directories)

    monkeypatch.setattr(origin_module, "make_durable", make_durable)
    monkeypatch.setattr(OriginStore, "_place", _place)
    monkeypatch.setattr(origin_module, "fsync_directories", fsync_directories)

    OriginStore(mine.root).write_objects([b"one", b"two", b"three"])

    assert events == ["durable", "place", "place", "place", "directories"]


def test_write_objects_takes_its_payloads_as_they_come_and_places_them_in_batches(
    mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The payloads stream: each is written to its temporary copy as it comes,
    and at most a batch of copies waits to be made durable and placed."""
    monkeypatch.setattr(origin_module, "_WRITE_BATCH", 4)
    placed: list[Path] = []
    batches: list[int] = []
    real_place = OriginStore._place
    real_durable = origin_module.make_durable

    def make_durable(paths):
        paths = list(paths)
        batches.append(len(paths))
        return real_durable(paths)

    def _place(self, temporary, path):
        placed.append(Path(path))
        return real_place(self, temporary, path)

    monkeypatch.setattr(origin_module, "make_durable", make_durable)
    monkeypatch.setattr(OriginStore, "_place", _place)
    seen_placed: list[int] = []

    def payloads():
        for index in range(10):
            seen_placed.append(len(placed))
            yield f"object {index}".encode()

    names = OriginStore(mine.root).write_objects(payloads())

    assert batches == [4, 4, 2]
    assert seen_placed == [0, 0, 0, 0, 4, 4, 4, 4, 8, 8]
    assert all(mine.verify_object(name) for name in names)


def test_a_push_reads_each_staged_copy_as_the_origin_takes_it(
    store: OpenPhysicsStore,
    mine: OriginStore,
    register_families,
    project_file,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Step 2 streams: a staged copy is read when the origin asks for the next
    payload, so a batch is placed before the copies after it are read."""
    monkeypatch.setattr(origin_module, "_WRITE_BATCH", 4)
    register_families(_many_files(project_file, 12))
    attempt = _preview(store, mine)
    placed: list[Path] = []
    placed_at_read: list[int] = []
    real_place = OriginStore._place
    real_read = publish._read_staged

    def _place(self, temporary, path):
        placed.append(Path(path))
        return real_place(self, temporary, path)

    def _read_staged(paths, attempt, name):
        placed_at_read.append(len(placed))
        return real_read(paths, attempt, name)

    monkeypatch.setattr(OriginStore, "_place", _place)
    monkeypatch.setattr(publish, "_read_staged", _read_staged)

    publish_attempt(store, store.paths, mine, attempt.attempt_id)

    _assert_published_once(store, mine, attempt)
    assert len(placed) > 8
    assert {count for count in placed_at_read if 0 < count < len(placed)} == {4, 8}


def test_a_resumed_push_fsyncs_the_directories_of_the_objects_already_placed(
    store: OpenPhysicsStore,
    mine: OriginStore,
    register_families,
    project_file,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run stopped after placing its objects and before fsyncing their
    directories leaves them held whole; the resumed step 2 fsyncs those
    directories once each."""
    import errno

    register_families(_many_files(project_file, 20))
    attempt = _preview(store, mine)

    def stopped(directories):
        raise OSError(errno.EIO, "the process stopped")

    with monkeypatch.context() as patch:
        patch.setattr(origin_module, "fsync_directories", stopped)
        with pytest.raises(PublicationUnverifiedError):
            publish_attempt(store, store.paths, mine, attempt.attempt_id)
    assert _state(store, attempt) == "prepared"
    placed = {path.parent for path in _origin_objects(mine)}
    assert placed
    fsynced: list[Path] = []
    real = origin_module._fsync_directory
    monkeypatch.setattr(
        origin_module, "_fsync_directory", lambda directory: fsynced.append(Path(directory)) or real(directory)
    )

    publish_attempt(store, store.paths, OriginStore(mine.root), attempt.attempt_id)

    _assert_published_once(store, mine, attempt)
    assert sorted(d for d in fsynced if d in placed) == sorted(placed)


def test_a_new_processs_push_writes_over_an_object_rewritten_with_its_signature_kept(
    store: OpenPhysicsStore, mine: OriginStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ruling R40: the persisted record answers classification, never a Push.
    An object rewritten in place with its size and modification time restored
    still reads as verified from the record; the next process's Push hashes it,
    writes it over from staging, and completes."""
    origin_id = _origin_id(mine)
    monkeypatch.setattr(bookkeeping, "_HANDLES", {})
    first = _push(store, bookkeeping.open_origin(store, origin_id))
    (intro,) = [
        name for path, name in _research_files(mine, first) if path == "write-up/intro.tex"
    ]
    path = mine.object_path(intro)
    body, signature = path.read_bytes(), path.stat()
    path.write_bytes(body[:-2] + b"X\n")
    os.utime(path, ns=(signature.st_atime_ns, signature.st_mtime_ns))
    (store.paths.root / "write-up" / "other.tex").write_text("another file\n", encoding="utf-8")
    monkeypatch.setattr(bookkeeping, "_HANDLES", {})
    handle = bookkeeping.open_origin(store, origin_id)
    assert handle.verify_object(intro)

    second = _push(store, handle)

    assert path.read_bytes() == body
    assert intro in {name for _, name in _research_files(OriginStore(mine.root), second)}
    assert classify_checkpoint(OriginStore(mine.root), second).state == "complete"


def test_write_objects_leaves_a_whole_object_and_writes_over_one_that_does_not_verify(
    mine: OriginStore,
) -> None:
    kept = mine.write_object(b"kept")
    before = mine.object_path(kept).stat().st_mtime_ns
    torn_name = hashlib.sha256(b"torn").hexdigest()
    mine.object_path(torn_name).parent.mkdir(parents=True, exist_ok=True)
    mine.object_path(torn_name).write_bytes(b"not it")

    names = OriginStore(mine.root).write_objects([b"kept", b"torn", b"new", b"new"])

    assert names == (kept, torn_name, hashlib.sha256(b"new").hexdigest(), hashlib.sha256(b"new").hexdigest())
    assert mine.object_path(kept).stat().st_mtime_ns == before
    assert mine.object_path(torn_name).read_bytes() == b"torn"
    fresh = OriginStore(mine.root)
    assert all(fresh.verify_object(name) for name in names)
    assert not any(path.name.endswith(".tmp") for path in (mine.root / "objects").rglob("*"))


# --- a path a checkpoint cannot carry ----------------------------------------


#: The two refusals of a planned path that is not a stored path (sharing.md
#: §"Capture"), each naming the file from the project's root.
NOT_UTF8 = (
    "A Push cannot carry {name}: a checkpoint stores a path as UTF-8 text, and this "
    "name is not UTF-8 (each byte that is not is shown as \\xNN). Rename it and "
    "preview the Push again."
)
NOT_STORABLE = (
    "A Push cannot carry {name}: a backslash in it leaves a part of its path empty "
    "or as `.` or `..`, which a checkpoint cannot store. Rename it and preview the "
    "Push again."
)


def _nothing_left(store: OpenPhysicsStore) -> None:
    """The refused preview left no attempt and no staging."""
    assert store.list_sharing_publish_attempts() == []
    staging = _staging_root(store)
    assert not staging.exists() or list(staging.iterdir()) == []


def _not_utf8_project_file(store: OpenPhysicsStore) -> tuple[tuple[str, ...], str, Path]:
    sharing_lab.write(store, "write-up/bad\udcff.tex", "bad\n")
    return (), "write-up/bad\\xff.tex", store.paths.root / "write-up/bad\udcff.tex"


def _not_utf8_user_note(store: OpenPhysicsStore) -> tuple[tuple[str, ...], str, Path]:
    sharing_lab.write(store, "user-notes/bad\udcff.md", "bad\n")
    return ("user_notes",), "user-notes/bad\\xff.md", store.paths.root / "user-notes/bad\udcff.md"


def _not_utf8_record_directory(store: OpenPhysicsStore) -> tuple[tuple[str, ...], str, Path]:
    reference = sharing_lab.record_directory(store, "bad\udcff", {"report.md": "done\n"})
    return (), ".openphysics/record/code/bad\\xff", store.paths.root / reference


@pytest.mark.parametrize(
    "plant", [_not_utf8_project_file, _not_utf8_user_note, _not_utf8_record_directory]
)
def test_a_name_that_is_not_utf8_refuses_the_push_preview_naming_it(
    store: OpenPhysicsStore, mine: OriginStore, plant: Callable[..., Any]
) -> None:
    """A file whose name is not UTF-8, under any family the scope carries, or a
    closed record directory so named, refuses the Push at its preview, named
    as the file system holds it; once it is gone the preview succeeds
    (library-021)."""
    try:
        scope, name, planted = plant(store)
    except OSError:
        pytest.skip("this file system refuses a name that is not UTF-8")

    with pytest.raises(ValidationError) as refused:
        _preview(store, mine, scope)

    assert str(refused.value) == NOT_UTF8.format(name=name)
    _nothing_left(store)
    if planted.is_dir():
        shutil.rmtree(planted)
    else:
        planted.unlink()
    assert _preview(store, mine, scope).state == "previewed"


def _working_directory(store: OpenPhysicsStore) -> Path:
    """A Goal's stamped working directory under `calculations/`."""
    target = sharing_lab.goal(store, "Horizon")
    directory = store.paths.root / "calculations" / "horizon.0"
    directory.mkdir(parents=True)
    (directory / ".openphysics-target").write_text(
        json.dumps({"target_id": target, "revision": 0}), encoding="utf-8"
    )
    return directory


def _paper_folder(store: OpenPhysicsStore, build_policy: str) -> str:
    row = sharing_lab.paper(store, {"doi": "10.1000/xyz"}, build_policy=build_policy, note="read\n")
    return f"literature/{row['folder']}"


def _backslash_project_file(store):
    sharing_lab.write(store, "write-up/\\x.tex", "x\n")
    return (), "write-up/\\x.tex"


def _backslash_dot_dot_project_file(store):
    sharing_lab.write(store, "write-up/a\\..\\b.tex", "x\n")
    return (), "write-up/a\\..\\b.tex"


def _backslash_working_directory_file(store):
    (_working_directory(store) / "a\\..\\b.py").write_text("x = 1\n", encoding="utf-8")
    return (), "calculations/horizon.0/a\\..\\b.py"


def _backslash_record_member(store):
    reference = sharing_lab.record_directory(store, "r1", {"a\\..\\b.txt": "x\n"})
    return (), f"{reference}/a\\..\\b.txt"


def _backslash_import_member(store):
    sharing_lab.imported(store, "imp-00000000000000a1", "openphysics-imports/data", {"a\\..\\b.txt": "x\n"})
    return (), "openphysics-imports/data/a\\..\\b.txt"


def _backslash_import_directory_root(store):
    sharing_lab.imported(store, "imp-00000000000000a2", "openphysics-imports/a\\..\\b", {"x.txt": "x\n"})
    return (), "openphysics-imports/a\\..\\b"


def _backslash_import_file_root(store):
    sharing_lab.file_import(store, "imp-00000000000000a3", "openphysics-imports/a\\..\\b.pdf", b"%PDF")
    return (), "openphysics-imports/a\\..\\b.pdf"


def _backslash_paper_note(store):
    folder = _paper_folder(store, "buildable")
    sharing_lab.write(store, f"{folder}/a\\..\\b.md", "x\n")
    return (), f"{folder}/a\\..\\b.md"


def _backslash_restricted_paper_note(store):
    folder = _paper_folder(store, "do_not_build")
    sharing_lab.write(store, f"{folder}/a\\..\\b.md", "x\n")
    return ("restricted_literature",), f"{folder}/a\\..\\b.md"


@pytest.mark.parametrize(
    "plant",
    [
        _backslash_project_file,
        _backslash_dot_dot_project_file,
        _backslash_working_directory_file,
        _backslash_record_member,
        _backslash_import_member,
        _backslash_import_directory_root,
        _backslash_import_file_root,
        _backslash_paper_note,
        _backslash_restricted_paper_note,
    ],
)
def test_a_name_whose_backslash_a_checkpoint_cannot_store_refuses_the_push_preview(
    store: OpenPhysicsStore, mine: OriginStore, plant: Callable[..., Any]
) -> None:
    """A planned file, a member of a planned directory, or an import's root,
    whose backslash leaves a part of its stored path empty, `.` or `..`,
    refuses the Push at its preview, named by its path from the project's
    root, and leaves no attempt."""
    scope, name = plant(store)

    with pytest.raises(ValidationError) as refused:
        _preview(store, mine, scope)

    assert str(refused.value) == NOT_STORABLE.format(name=name)
    _nothing_left(store)


@pytest.mark.parametrize("root", ["openphysics-imports/../outside", "openphysics-imports/../a\\b"])
def test_an_import_root_refused_for_no_backslash_is_refused_by_its_family(
    store: OpenPhysicsStore, mine: OriginStore, root: str
) -> None:
    """An import's root that is no stored path for another cause than a name
    that is not UTF-8 or a backslash is refused at the preview by its family,
    in its words, and leaves no attempt."""
    sharing_lab.imported(store, "imp-00000000000000c1", root, {"x.txt": "x\n"})

    with pytest.raises(ValidationError) as refused:
        _preview(store, mine)

    assert str(refused.value) == (
        "The imported_material unit 'imp-00000000000000c1' cannot be pushed as it "
        "stands: imported_material: the copy import 'imp-00000000000000c1' names the root "
        f"{root!r}, which is not an import root."
    )
    _nothing_left(store)


def test_a_backslash_a_trailing_space_and_dots_a_checkpoint_stores_are_carried(
    store: OpenPhysicsStore, mine: OriginStore
) -> None:
    """A backslash that leaves no part of the path empty, `.` or `..`, a name
    ending in a space, one ending in a dot, and a name of three dots are
    stored paths: the Push carries them."""
    carried = ["write-up/a\\b.tex", "write-up/x.tex ", "write-up/y.", "write-up/..."]
    for relative in carried:
        sharing_lab.write(store, relative, f"{relative}\n")

    checkpoint_id = _push(store, mine)

    paths = {path for path, _ in _research_files(OriginStore(mine.root), checkpoint_id)}
    assert set(carried) <= paths
