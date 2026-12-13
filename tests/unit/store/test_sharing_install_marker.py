"""The install-in-progress marker, per sharing.md §"The marker".

`store/_internal.py` checks the marker at the transaction boundary, while
SQLite serializes writers and supplies readers' database snapshots.
While the phase is `committing` or `finishing` and the caller does not hold
`holder_token`, the connection polls every `_INSTALL_POLL_SECONDS` for up to
`_INSTALL_WAIT_SECONDS` and then raises `InstallInProgressError`. While the
phase is `staging`, connections proceed.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import pytest

from openphysics.errors import (
    ConflictError,
    InstallInProgressError,
    NotFoundError,
)
from openphysics.project import ProjectPaths
from openphysics.store import OpenPhysicsStore, ensure_project
from openphysics.store import _internal


CHECKPOINT = "c" * 64
ORIGIN_ID = "origin-5555eeee6666ffff"


@dataclass(frozen=True)
class _SettingsWrite:
    """One settings write, the revision keys it moves, and how its value reads in the file.

    ``landed`` takes the raw ``config.json`` after the write and the effective
    config before it. ``prepare`` runs ahead of the write, outside what a test
    observes.
    """

    call: Callable[[OpenPhysicsStore], Any]
    moves: tuple[str, ...]
    landed: Callable[[dict[str, Any], dict[str, Any]], bool]
    prepare: Callable[[OpenPhysicsStore], Any] | None = None


#: The seven dedicated settings writers. Each is called with a value off its
#: setting's default: `config.json` holds the project's deviations alone, and a
#: write whose bytes would be the file's leaves the file as it was.
_SETTINGS_WRITERS: dict[str, _SettingsWrite] = {
    "update_provider_setting": _SettingsWrite(
        lambda store: store.update_provider_setting("codex"),
        ("settings",),
        lambda raw, before: raw.get("provider") == "codex",
    ),
    "update_staff_roster": _SettingsWrite(
        lambda store: store.update_staff_roster(lambda roster: list(roster)[:-1]),
        ("settings", "staffing"),
        lambda raw, before: raw.get("staff") == before["staff"][:-1],
    ),
    "update_flag_repair_mode": _SettingsWrite(
        lambda store: store.update_flag_repair_mode(True),
        ("settings",),
        lambda raw, before: raw.get("workflow", {}).get("flag_repair_mode") is True,
    ),
    "update_agent_flag_clearing": _SettingsWrite(
        lambda store: store.update_agent_flag_clearing(True),
        ("settings",),
        lambda raw, before: raw.get("workflow", {}).get("auto_flag_clearing") is True,
    ),
    "update_labels_locked": _SettingsWrite(
        lambda store: store.update_labels_locked(False),
        ("settings",),
        lambda raw, before: raw.get("workflow", {}).get("labels_locked") is False,
    ),
    "update_workflow_settings": _SettingsWrite(
        lambda store: store.update_workflow_settings(max_rounds=7),
        ("settings",),
        lambda raw, before: raw.get("workflow", {}).get("max_rounds") == 7,
    ),
    "update_workflow_feature_settings": _SettingsWrite(
        lambda store: store.update_workflow_feature_settings(
            **{"digester.notes_enabled": False}
        ),
        ("settings",),
        lambda raw, before: raw.get("digester", {}).get("notes_enabled") is False,
    ),
}

#: The scoped config writes, which the dedicated writers follow. Each also
#: moves `changes` for the one audit row it logs.
_CONFIG_WRITES: dict[str, _SettingsWrite] = {
    "patch_config": _SettingsWrite(
        lambda store: store.patch_config("workflow.auto_guidance", True),
        ("changes", "settings"),
        lambda raw, before: raw.get("workflow", {}).get("auto_guidance") is True,
    ),
    "reset_config": _SettingsWrite(
        lambda store: store.reset_config("workflow.max_rounds"),
        ("changes", "settings"),
        lambda raw, before: "max_rounds" not in raw.get("workflow", {}),
        prepare=lambda store: store.patch_config("workflow.max_rounds", 7),
    ),
}


def _writer_slot_answer(db_path: Path) -> str:
    """Ask for SQLite's writer slot on a connection of its own, and give it back at once.

    ``"refused"`` where another connection holds the slot, which is where an
    install's publication of a phase would wait too; ``"let in"`` where the
    slot was free.
    """
    other = sqlite3.connect(db_path, timeout=0, isolation_level=None)
    try:
        try:
            other.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if "database is locked" not in str(exc):
                raise
            return "refused"
        other.execute("ROLLBACK")
        return "let in"
    finally:
        other.close()


@pytest.fixture()
def installer(project_root: Path) -> OpenPhysicsStore:
    store = ensure_project(project_root)
    store.attach_sharing_origin(
        ORIGIN_ID,
        label="Group",
        audience="collaborators",
        format_version=1,
        folder_path="/shared/group",
    )
    store.ensure_sharing_draft(ORIGIN_ID, scope=())
    return store


@pytest.fixture()
def brief_wait(monkeypatch: pytest.MonkeyPatch) -> float:
    """Shorten the wait so the refusal is observable in a unit test."""
    monkeypatch.setattr(_internal, "_INSTALL_WAIT_SECONDS", 0.5)
    monkeypatch.setattr(_internal, "_INSTALL_POLL_SECONDS", 0.05)
    return 0.5


def _begin(store: OpenPhysicsStore, token: str = "tok-installer") -> dict:
    return store.begin_sharing_install(
        operation="pull",
        origin_id=ORIGIN_ID,
        checkpoint_id=CHECKPOINT,
        holder_token=token,
        staging_dir=".openphysics/sharing/staging/inst-1",
        journal_path=".openphysics/sharing/staging/inst-1/journal.jsonl",
    )


def test_a_staging_marker_lets_every_connection_through(
    installer: OpenPhysicsStore, project_root: Path
) -> None:
    marker = _begin(installer)
    assert marker["phase"] == "staging"
    other = OpenPhysicsStore(project_root)
    assert len(other.list_sharing_origins()) == 1


def test_a_second_connection_waits_and_then_refuses(
    installer: OpenPhysicsStore, project_root: Path, brief_wait: float
) -> None:
    _begin(installer)
    installer.set_sharing_install_phase("committing", holder_token="tok-installer")
    other = OpenPhysicsStore(project_root)

    started = time.monotonic()
    with pytest.raises(InstallInProgressError) as refusal:
        other.list_sharing_origins()
    waited = time.monotonic() - started

    assert waited >= brief_wait
    assert "committing" in str(refusal.value)
    assert CHECKPOINT[:12] in str(refusal.value)


def test_the_holder_proceeds_while_the_marker_is_held(
    installer: OpenPhysicsStore, brief_wait: float
) -> None:
    _begin(installer)
    installer.set_sharing_install_phase("finishing", holder_token="tok-installer")
    # The installing thread carries the transition through its phases and must
    # not wait for itself.
    assert len(installer.list_sharing_origins()) == 1
    installer.set_sharing_draft_scope(ORIGIN_ID, ["preferences"])


def test_another_thread_of_the_holding_store_waits(
    installer: OpenPhysicsStore, brief_wait: float
) -> None:
    """The claim is per thread, as `atomic_write_batch`'s connection is: the
    daemon shares one store object across its request threads."""
    _begin(installer)
    installer.set_sharing_install_phase("committing", holder_token="tok-installer")
    failures: list[BaseException] = []

    def read() -> None:
        try:
            installer.list_sharing_origins()
        except BaseException as exc:  # noqa: BLE001 - recorded for the assert
            failures.append(exc)

    thread = threading.Thread(target=read)
    thread.start()
    thread.join(timeout=10)
    assert len(failures) == 1
    assert isinstance(failures[0], InstallInProgressError)


def test_a_waiting_connection_proceeds_once_the_marker_clears(
    installer: OpenPhysicsStore, project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_internal, "_INSTALL_WAIT_SECONDS", 10.0)
    monkeypatch.setattr(_internal, "_INSTALL_POLL_SECONDS", 0.05)
    _begin(installer)
    installer.set_sharing_install_phase("finishing", holder_token="tok-installer")
    other = OpenPhysicsStore(project_root)

    def release() -> None:
        time.sleep(0.3)
        installer.clear_sharing_install(holder_token="tok-installer")

    releaser = threading.Thread(target=release)
    releaser.start()
    started = time.monotonic()
    assert len(other.list_sharing_origins()) == 1
    waited = time.monotonic() - started
    releaser.join(timeout=10)
    assert waited >= 0.25, "the connection should have polled, not raced through"


def test_the_marker_stays_readable_while_it_is_held(
    installer: OpenPhysicsStore, project_root: Path, brief_wait: float
) -> None:
    _begin(installer)
    installer.set_sharing_install_phase("committing", holder_token="tok-installer")
    other = OpenPhysicsStore(project_root)
    marker = other.get_sharing_install_state()
    assert marker["phase"] == "committing"
    assert marker["holder_token"] == "tok-installer"
    assert marker["staging_dir"] == ".openphysics/sharing/staging/inst-1"


def test_recovery_takes_over_a_marker_an_earlier_process_left(
    installer: OpenPhysicsStore, project_root: Path, brief_wait: float
) -> None:
    """A daemon whose predecessor died in `finishing` replays the journal, so
    its store rebinds the marker to its own token first."""
    _begin(installer, token="tok-dead-process")
    installer.set_sharing_install_phase("finishing", holder_token="tok-dead-process")

    successor = OpenPhysicsStore(project_root)
    resumed = successor.resume_sharing_install("tok-successor")
    assert resumed["holder_token"] == "tok-successor"
    assert resumed["phase"] == "finishing"
    assert len(successor.list_sharing_origins()) == 1
    successor.clear_sharing_install(holder_token="tok-successor")
    assert successor.get_sharing_install_state() is None


def test_resuming_with_no_marker_is_none(installer: OpenPhysicsStore) -> None:
    assert installer.resume_sharing_install("tok-successor") is None


def test_a_second_install_is_refused(installer: OpenPhysicsStore) -> None:
    _begin(installer)
    with pytest.raises(ConflictError):
        _begin(installer, token="tok-other")


def test_only_the_holder_moves_or_clears_the_marker(
    installer: OpenPhysicsStore,
) -> None:
    _begin(installer)
    with pytest.raises(ConflictError):
        installer.set_sharing_install_phase("committing", holder_token="tok-other")
    with pytest.raises(ConflictError):
        installer.clear_sharing_install(holder_token="tok-other")
    installer.clear_sharing_install(holder_token="tok-installer")
    # Clearing a marker that is already gone is a no-op, so a recovery replay
    # converges.
    installer.clear_sharing_install(holder_token="tok-installer")
    with pytest.raises(NotFoundError):
        installer.set_sharing_install_phase("committing", holder_token="tok-installer")


@pytest.mark.parametrize("config_missing", (False, True))
def test_the_schema_bootstrap_is_exempt_from_a_held_marker(
    installer: OpenPhysicsStore, project_root: Path, brief_wait: float,
    config_missing: bool,
) -> None:
    """`ensure_project` runs before recovery, so a marker left by a dead
    process must not keep the next daemon from starting."""
    _begin(installer, token="tok-dead-process")
    installer.set_sharing_install_phase("finishing", holder_token="tok-dead-process")
    if config_missing:
        installer.paths.config_path.unlink()
    successor = OpenPhysicsStore(project_root)
    successor.ensure_project()
    assert successor.paths.config_path.is_file()
    assert successor.get_sharing_install_state()["phase"] == "finishing"


@pytest.mark.parametrize("operation", ("pull", "move_base", "restore"))
def test_each_install_operation_may_hold_the_marker(
    installer: OpenPhysicsStore, operation: str
) -> None:
    """`restore` holds the marker too: `POST /sharing/restore-workspace`
    recreates a workspace and is an install like the other two."""
    marker = installer.begin_sharing_install(
        operation=operation,
        origin_id=ORIGIN_ID,
        checkpoint_id=CHECKPOINT,
        holder_token="tok-installer",
        staging_dir=".openphysics/sharing/staging/inst-1",
        journal_path=".openphysics/sharing/staging/inst-1/journal.jsonl",
    )
    assert marker["operation"] == operation


def test_an_unknown_operation_or_phase_is_refused(
    installer: OpenPhysicsStore,
) -> None:
    from openphysics.errors import ValidationError

    with pytest.raises(ValidationError):
        installer.begin_sharing_install(
            operation="push",
            origin_id=ORIGIN_ID,
            checkpoint_id=CHECKPOINT,
            holder_token="tok-installer",
            staging_dir="s",
            journal_path="j",
        )
    _begin(installer)
    with pytest.raises(ValidationError):
        installer.set_sharing_install_phase("landing", holder_token="tok-installer")


@pytest.mark.parametrize("operation", ["read", "write"])
def test_a_staging_connection_rechecks_the_marker_at_transaction_start(
    installer: OpenPhysicsStore, project_root: Path, brief_wait: float,
    monkeypatch: pytest.MonkeyPatch, operation: str,
) -> None:
    _begin(installer)
    outside = OpenPhysicsStore(project_root)
    opened, resume = threading.Event(), threading.Event()
    connect = outside._connect
    failures: list[BaseException] = []
    refusals: list[str] = []
    refuse = outside._raise_install_in_progress

    def refused(row):
        refusals.append(row["phase"])
        refuse(row)

    monkeypatch.setattr(outside, "_raise_install_in_progress", refused)

    def paused_connect(**kwargs):
        conn = connect(**kwargs)
        opened.set()
        if not resume.wait(5):
            conn.close()
            raise RuntimeError("transaction barrier expired")
        return conn

    monkeypatch.setattr(outside, "_connect", paused_connect)

    def run() -> None:
        try:
            if operation == "write":
                outside.set_state_value("outside-write", "intervening")
            else:
                with outside.read_transaction() as conn:
                    conn.execute("SELECT 1")
        except BaseException as exc:
            failures.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert opened.wait(5)
        # Opening the connection does not retain SQLite's writer slot.
        installer.set_sharing_install_phase("finishing", holder_token="tok-installer")
        resume.set()
        thread.join(5)
        assert not thread.is_alive()
        assert len(failures) == 1 and isinstance(failures[0], InstallInProgressError)
        assert refusals == ["finishing"], "rollback must not wait for admission again"
        assert installer.get_state_value("outside-write") is None
    finally:
        resume.set()
        thread.join(5)
        installer.clear_sharing_install(holder_token="tok-installer")


def test_a_writer_asks_for_the_marker_once_it_holds_the_writer_slot(
    installer: OpenPhysicsStore, project_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A writer's admission is ordered with a phase's publication, which needs
    the writer slot: the slot is the writer's when it reads the marker, so no
    phase can be published between its check and its write."""
    _begin(installer)
    outside = OpenPhysicsStore(project_root)
    writing: list[bool] = []
    answers: list[str] = []
    begin = outside._begin_transaction
    ask = outside._blocking_install_marker

    def noted_begin(conn, *, write=False, check_install_marker=True):
        writing.append(write)
        try:
            return begin(conn, write=write, check_install_marker=check_install_marker)
        finally:
            writing.pop()

    def asked(conn):
        if writing and writing[-1]:
            answers.append(_writer_slot_answer(outside.paths.db_path))
        return ask(conn)

    monkeypatch.setattr(outside, "_begin_transaction", noted_begin)
    monkeypatch.setattr(outside, "_blocking_install_marker", asked)
    try:
        outside.set_state_value("outside-write", "intervening")
        assert answers == ["refused"]
        assert installer.get_state_value("outside-write") == "intervening"
    finally:
        installer.clear_sharing_install(holder_token="tok-installer")


def test_a_refused_transaction_can_retry_after_finishing(
    installer: OpenPhysicsStore, project_root: Path, brief_wait: float,
) -> None:
    _begin(installer)
    outside = OpenPhysicsStore(project_root)
    installer.set_sharing_install_phase("finishing", holder_token="tok-installer")
    with pytest.raises(InstallInProgressError):
        with outside.read_transaction() as conn:
            conn.execute("SELECT 1")
    installer.clear_sharing_install(holder_token="tok-installer")
    with outside.read_transaction() as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1


@pytest.mark.parametrize("access", [
    "patch", "patch_user", "reset", "reset_user", "save", "update",
    "paths_save", "paths_update", *_SETTINGS_WRITERS,
])
def test_config_writes_wait_before_mutating_authoritative_settings(
    installer: OpenPhysicsStore, project_root: Path, brief_wait: float, access: str,
) -> None:
    config = installer.load_config()
    before = installer.paths.config_path.read_bytes()
    _begin(installer)
    installer.set_sharing_install_phase("finishing", holder_token="tok-installer")
    # Read through the holder: a read through the refused store waits too.
    revisions = installer.get_project_state_revision_snapshot()
    outside = OpenPhysicsStore(project_root)
    actions = {
        "patch": lambda: outside.patch_config("research_question", "intervening human edit"),
        "patch_user": lambda: outside.patch_config("research_question", "intervening human edit", scope="user"),
        "reset": lambda: outside.reset_config("research_question"),
        "reset_user": lambda: outside.reset_config("research_question", scope="user"),
        "save": lambda: outside.save_config({**config, "research_question": "intervening"}),
        "update": lambda: outside.update_config(lambda cfg: {**cfg, "research_question": "intervening"}),
        "paths_save": lambda: outside.paths.save_config({**config, "research_question": "intervening"}),
        "paths_update": lambda: outside.paths.update_config(lambda cfg: {**cfg, "research_question": "intervening"}),
        **{
            name: (lambda write=write: write.call(outside))
            for name, write in _SETTINGS_WRITERS.items()
        },
    }
    with pytest.raises(InstallInProgressError):
        actions[access]()
    assert installer.paths.config_path.read_bytes() == before
    assert installer.get_project_state_revision_snapshot() == revisions
    installer.clear_sharing_install(holder_token="tok-installer")


@pytest.mark.parametrize("name", list(_SETTINGS_WRITERS))
def test_each_settings_writer_changes_the_file_where_no_marker_is_held(
    installer: OpenPhysicsStore, name: str,
) -> None:
    """The refused writers above leave bytes their write would have changed."""
    before = installer.paths.config_path.read_bytes()
    _SETTINGS_WRITERS[name].call(installer)
    assert installer.paths.config_path.read_bytes() != before


@pytest.mark.parametrize("name", [*_SETTINGS_WRITERS, *_CONFIG_WRITES])
def test_a_settings_write_holds_the_writer_slot_until_its_revision_moves(
    installer: OpenPhysicsStore, monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    """`config.json` and the revision keys move in one write transaction.

    The slot is still the writer's as the file's write returns, and the call
    begins no other write transaction, so an install cannot publish
    `committing` between the file's change and the revision's: its commit
    sees the moved revision, or the writer meets the marker before it touches
    the file.
    """
    case = {**_SETTINGS_WRITERS, **_CONFIG_WRITES}[name]
    if case.prepare is not None:
        case.prepare(installer)
    config = installer.load_config()
    revisions = installer.get_project_state_revision_snapshot()
    answers: list[str] = []
    begun: list[None] = []
    write_file = ProjectPaths._write_config_unlocked
    begin = installer._begin_transaction

    def answered_write(self, written):
        write_file(self, written)
        if self is installer.paths:
            answers.append(_writer_slot_answer(installer.paths.db_path))

    def counted_begin(conn, *, write=False, check_install_marker=True):
        if write:
            begun.append(None)
        return begin(conn, write=write, check_install_marker=check_install_marker)

    with monkeypatch.context() as patch:
        patch.setattr(ProjectPaths, "_write_config_unlocked", answered_write)
        patch.setattr(installer, "_begin_transaction", counted_begin)
        case.call(installer)

    assert answers == ["refused"]
    assert len(begun) == 1
    after = installer.get_project_state_revision_snapshot()
    assert {key: row for key, row in after.items() if key not in case.moves} == {
        key: row for key, row in revisions.items() if key not in case.moves
    }
    for key in case.moves:
        assert after[key]["revision"] == revisions[key]["revision"] + 1
        assert after[key]["updated_by"] == "human"
    raw = json.loads(installer.paths.config_path.read_text(encoding="utf-8"))
    assert case.landed(raw, config)


def test_config_callbacks_join_batches_and_exception_paths_release_transactions(
    installer: OpenPhysicsStore,
) -> None:
    def update(config):
        installer.set_state_value("callback", "joined")
        return {**config, "research_question": "context"}

    with installer.atomic_write_batch():
        installer.update_config(update)
        installer.patch_config("workflow.auto_guidance", True)
        assert installer.load_config()["research_question"] == "context"
    assert installer.get_state_value("callback") == "joined"
    with pytest.raises(RuntimeError, match="interrupt"):
        with installer.read_transaction() as conn:
            conn.execute("SELECT 1")
            raise RuntimeError("interrupt")
    with pytest.raises(RuntimeError, match="interrupt"):
        with installer.atomic_write_batch():
            installer.set_state_value("rolled-back", "discard")
            raise RuntimeError("interrupt")
    assert installer.get_state_value("rolled-back") is None
    _begin(installer)
    installer.set_sharing_install_phase("committing", holder_token="tok-installer")
    installer.clear_sharing_install(holder_token="tok-installer")


def test_legacy_transcript_cursors_remain_readable_when_config_cleanup_is_refused(
    installer: OpenPhysicsStore, brief_wait: float,
) -> None:
    offsets = {"session-1": 42}
    raw = {"transcript_watcher": {"offsets": offsets}}
    installer.paths.config_path.write_text(json.dumps(raw), encoding="utf-8")
    before = installer.paths.config_path.read_bytes()
    _begin(installer)
    installer.set_sharing_install_phase("finishing", holder_token="tok-installer")

    assert installer.paths.load_transcript_cursors() == offsets
    assert installer.paths.load_transcript_cursors() == offsets
    assert installer.paths.config_path.read_bytes() == before
    assert installer.get_sharing_install_state()["phase"] == "finishing"


def test_config_reads_and_logging_do_not_consult_a_held_install_marker(
    installer: OpenPhysicsStore, project_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openphysics.logging import ProjectLogger

    config = installer.load_config()
    _begin(installer)
    installer.set_sharing_install_phase("finishing", holder_token="tok-installer")
    outside = OpenPhysicsStore(project_root)
    checked: list[None] = []

    def forbidden(self, conn):
        checked.append(None)
        raise AssertionError("a config read attempted install admission")

    monkeypatch.setattr(_internal._InternalMixin, "_blocking_install_marker", forbidden)
    assert outside.load_config() == config
    assert outside.paths.load_config() == config
    assert outside.paths.settings_with_provenance()["effective"] == config
    logger = ProjectLogger(outside.paths, process="daemon")
    assert logger.info("daemon", "held_install_log", "Startup may reach recovery.")
    assert checked == [], "logging must not swallow a refused config lookup"
    assert not (outside.paths.openphysics_dir / "install.lock").exists()


@pytest.mark.parametrize("read_kind", ("transaction", "ordinary"))
def test_a_database_reader_keeps_its_snapshot_without_holding_committing(
    installer: OpenPhysicsStore, project_root: Path, read_kind: str,
) -> None:
    _begin(installer)
    outside = OpenPhysicsStore(project_root)
    reading = outside.read_transaction() if read_kind == "transaction" else outside._connect()
    with reading as conn:
        installer.set_sharing_install_phase("committing", holder_token="tok-installer")
        assert installer.get_sharing_install_state()["phase"] == "committing"
        assert conn.execute("SELECT phase FROM sharing_install_state").fetchone()[0] == "staging"
        installer.clear_sharing_install(holder_token="tok-installer")
    assert outside.get_sharing_install_state() is None
