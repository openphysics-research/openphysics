"""Restoring a fresh workspace from a personal checkpoint (sharing.md §"Bulk helpers
and their order", §`operations.py` `restore_workspace`, §"Draft transitions").

A personal workspace attached to its own origin and to a collaborator origin with
unfinished work publishes a checkpoint; a fresh project restores from it: the
research state lands, the personal origin's base is the checkpoint, and the
collaborator origin's draft comes back by identity with no folder bound.
"""

from __future__ import annotations

import lzma
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import (
    CheckpointIncompleteError,
    ConflictError,
    DatabaseModifiedError,
    OpenPhysicsError,
)
from openphysics.service import BackendService
from openphysics.sharing import bookkeeping, discovery, operations
from openphysics.sharing import install as install_module
from openphysics.sharing.install import recover_install
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.types import IdentityEvent, OriginDraft, UnitDisposition, UnitRef
from openphysics.store import OpenPhysicsStore, ensure_project

from install_lab import Share, node_rows
from sharing_lab import goal, node, paper, record_directory, write


def _portable(draft: OriginDraft) -> OriginDraft:
    """A draft as it travels: a pending row's local id is minted where it lands."""
    return replace(
        draft,
        pending_sources=tuple(
            replace(pending, pending_source_id="") for pending in draft.pending_sources
        ),
    )


def _personal(tmp_path: Path) -> dict[str, Any]:
    """A personal checkpoint carrying a collaborator origin's unfinished draft."""
    share = Share(tmp_path, audience="personal")
    home = share.workspace("home")
    g = goal(home, "G")
    node(home, "X", "x0", g)
    write(home, "write-up/intro.tex", "hello")
    home.update_config(lambda config: {**config, "research_question": "Why?"})
    group = OriginStore.create(tmp_path / "group", label="group", audience="collaborators")
    group_id = group.identity().origin_id
    bookkeeping.attach_origin(home, group.identity(), group.root)
    bookkeeping.record_consideration(
        home,
        group_id,
        source_checkpoint="c" * 64,
        kind="full",
        scope=(),
        revisit=False,
        units=[
            UnitDisposition(
                unit=UnitRef("goal", g),
                disposition="retained",
                events=(
                    IdentityEvent(
                        kind="substitution",
                        member_family="node",
                        source_ref="node-aaaaaaaaaaaaaaaa",
                        local_ref="node-bbbbbbbbbbbbbbbb",
                    ),
                ),
            )
        ],
    )
    checkpoint = share.push(home, scope=share.draft(home).scope)
    return {
        "share": share,
        "home": home,
        "group_id": group_id,
        "checkpoint": checkpoint,
        "group_draft": bookkeeping.read_draft(home, group_id),
    }


def test_a_fresh_workspace_restores_research_base_and_the_other_drafts(tmp_path: Path) -> None:
    setup = _personal(tmp_path)
    share: Share = setup["share"]
    fresh = ensure_project(tmp_path / "fresh")
    operations_seen: list[str] = []
    begin = fresh.begin_sharing_install

    def recording(**kwargs: Any) -> Any:
        operations_seen.append(kwargs["operation"])
        return begin(**kwargs)

    fresh.begin_sharing_install = recording  # type: ignore[method-assign]

    drafts = operations.restore_workspace(
        fresh, fresh.paths, share.origin.root, setup["checkpoint"]
    )

    assert operations_seen == ["restore"]
    assert fresh.get_sharing_install_state() is None
    own, restored = drafts
    assert own.origin_id == share.origin_id
    assert own.base_checkpoint == setup["checkpoint"]
    assert "bookkeeping" in own.base_scope
    assert own.pending_sources == ()
    assert _portable(restored) == _portable(setup["group_draft"])
    rows = {row["origin_id"]: row for row in fresh.list_sharing_origins()}
    assert rows[share.origin_id]["folder_path"] == str(share.origin.root)
    assert rows[setup["group_id"]]["folder_path"] is None
    assert node_rows(fresh)["X"]["content"] == "x0"
    assert (fresh.paths.root / "write-up/intro.tex").read_text() == "hello"
    assert fresh.load_config()["research_question"] == "Why?"


@pytest.mark.parametrize("already_attached", [False, True])
def test_a_collaborators_checkpoint_cannot_restore_a_fresh_workspace(
    tmp_path: Path, already_attached: bool,
) -> None:
    share = Share(tmp_path, audience="collaborators")
    source = share.workspace("source")
    node(source, "X", "x0", goal(source, "G"))
    checkpoint = share.push(source)
    fresh = share.workspace("fresh") if already_attached else ensure_project(tmp_path / "fresh")
    before = fresh.list_sharing_origins()

    with pytest.raises(ConflictError, match="Restore requires a checkpoint from a personal origin"):
        operations.restore_workspace(fresh, fresh.paths, share.origin.root, checkpoint)

    assert fresh.list_sharing_origins() == before
    assert fresh.get_sharing_install_state() is None
    assert not node_rows(fresh)


def test_a_restored_origin_rebinds_its_folder_and_keeps_the_restored_draft(
    tmp_path: Path,
) -> None:
    setup = _personal(tmp_path)
    fresh = ensure_project(tmp_path / "fresh")
    operations.restore_workspace(
        fresh, fresh.paths, setup["share"].origin.root, setup["checkpoint"]
    )
    group = OriginStore(tmp_path / "group")

    bookkeeping.attach_origin(fresh, group.identity(), group.root)

    assert _portable(bookkeeping.read_draft(fresh, setup["group_id"])) == _portable(
        setup["group_draft"]
    )


def test_a_workspace_holding_research_state_is_refused_untouched(tmp_path: Path) -> None:
    setup = _personal(tmp_path)
    fresh = ensure_project(tmp_path / "fresh")
    goal(fresh, "Mine")

    with pytest.raises(ConflictError, match="goal"):
        operations.restore_workspace(
            fresh, fresh.paths, setup["share"].origin.root, setup["checkpoint"]
        )

    assert fresh.list_sharing_origins() == []
    assert fresh.get_sharing_install_state() is None


def _session_ran(store: OpenPhysicsStore) -> None:
    store.mark_turn_running(session_id="main-1")
    store.mark_turn_idle(session_id="main-1")


def _question_typed(store: OpenPhysicsStore) -> None:
    """The wizard's write: the research question, with its change event."""
    BackendService(store.paths.root).patch_config_setting(
        path="research_question", value="What is the mass of the thing?", actor="human"
    )


def _conventions_typed(store: OpenPhysicsStore) -> None:
    store.update_config(lambda config: {**config, "conventions": ["metric (-+++)"]})


def _guidance_written(store: OpenPhysicsStore) -> None:
    store.update_project_guidance([{"title": "Units", "content": "Natural units."}])


def _cluster_graph_held(store: OpenPhysicsStore) -> None:
    store.ensure_default_cluster_graph()


@pytest.mark.parametrize(
    "prepare",
    [_session_ran, _question_typed, _conventions_typed, _guidance_written, _cluster_graph_held],
)
def test_what_a_workspace_holds_before_research_does_not_block_a_restore(
    tmp_path: Path, prepare: Any
) -> None:
    """Session rows, change events, guidance and a typed research context are not
    research state (ruling R34): the restore goes ahead and the checkpoint's
    research context replaces the workspace's."""
    setup = _personal(tmp_path)
    fresh = ensure_project(tmp_path / "fresh")
    prepare(fresh)

    own, _restored = operations.restore_workspace(
        fresh, fresh.paths, setup["share"].origin.root, setup["checkpoint"]
    )

    assert own.base_checkpoint == setup["checkpoint"]
    assert fresh.load_config()["research_question"] == "Why?"
    assert fresh.load_config().get("conventions") in ([], None)
    assert node_rows(fresh)["X"]["content"] == "x0"


@pytest.mark.parametrize("build_policy", ["buildable", "do_not_build"])
def test_a_paper_blocks_a_restore_whatever_its_build_policy(
    tmp_path: Path, build_policy: str
) -> None:
    setup = _personal(tmp_path)
    reading = ensure_project(tmp_path / "reading")
    paper(reading, {"arxiv_id": "2401.00001"}, build_policy=build_policy)
    family = "literature_entry" if build_policy == "buildable" else "restricted_literature_entry"

    with pytest.raises(ConflictError, match=f"1 {family}"):
        operations.restore_workspace(
            reading, reading.paths, setup["share"].origin.root, setup["checkpoint"]
        )

    assert reading.list_sharing_origins() == []


def test_a_restored_workspace_has_the_bibliography_its_papers_derive(tmp_path: Path) -> None:
    """The restored papers' `cite.bib` files and `references.bib` are rebuilt once
    the restore's install clears its marker (sweep library-010)."""
    share = Share(tmp_path, audience="personal")
    home = share.workspace("home")
    for arxiv, key, policy in (
        ("2502.00002", "Ada:2025", "buildable"),
        ("2502.00003", "Bob:2025", "do_not_build"),
    ):
        paper(home, {"arxiv_id": arxiv}, build_policy=policy, bibtex=f"@article{{{key},title={{t}}}}")
    checkpoint = share.push(home, scope=share.draft(home).scope)
    fresh = ensure_project(tmp_path / "fresh")

    operations.restore_workspace(fresh, fresh.paths, share.origin.root, checkpoint)

    bibliography = (fresh.paths.literature_dir / "references.bib").read_text(encoding="utf-8")
    assert "@article{Ada:2025" in bibliography and "@article{Bob:2025" in bibliography
    for arxiv in ("2502.00002", "2502.00003"):
        folder = fresh.find_paper({"arxiv_id": arxiv})["folder"]
        assert (fresh.paths.literature_dir / folder / "cite.bib").is_file()


def test_a_restored_paper_lands_at_tier_1_whatever_its_sender_held(tmp_path: Path) -> None:
    """A paper's tier is the workspace's own: papers the sender held at tier 2
    land in the restored workspace at tier 1, in either literature family."""
    share = Share(tmp_path, audience="personal")
    home = share.workspace("home")
    for arxiv, policy in (("2502.00002", "buildable"), ("2502.00003", "do_not_build")):
        paper(home, {"arxiv_id": arxiv}, build_policy=policy)
        assert home.find_paper({"arxiv_id": arxiv})["tier"] == 2
    checkpoint = share.push(home, scope=share.draft(home).scope)
    fresh = ensure_project(tmp_path / "fresh")

    operations.restore_workspace(fresh, fresh.paths, share.origin.root, checkpoint)

    for arxiv in ("2502.00002", "2502.00003"):
        assert fresh.find_paper({"arxiv_id": arxiv})["tier"] == 1


def test_a_restored_workspace_holds_the_roots_that_hold_no_file(tmp_path: Path) -> None:
    """An empty import root and an empty cited record directory are written whole
    by the restore's install, as by a Pull's (sweep library-005)."""
    share = Share(tmp_path, audience="personal")
    home = share.workspace("home")
    (home.paths.root / "openphysics-imports/empty").mkdir(parents=True)
    home.set_onboarded_files([{"path": "openphysics-imports/empty", "build_policy": "buildable"}])
    reference = record_directory(home, "abc.1_R1", {})
    (home.paths.root / reference).mkdir(parents=True)
    checkpoint = share.push(home, scope=share.draft(home).scope)
    fresh = ensure_project(tmp_path / "fresh")

    operations.restore_workspace(fresh, fresh.paths, share.origin.root, checkpoint)

    for root in ("openphysics-imports/empty", reference):
        assert (fresh.paths.root / root).is_dir(), root
        assert list((fresh.paths.root / root).iterdir()) == []


def test_a_restore_refused_before_its_commit_detaches_the_origin_it_attached(
    tmp_path: Path,
) -> None:
    setup = _personal(tmp_path)
    share: Share = setup["share"]
    fresh = ensure_project(tmp_path / "fresh")

    with pytest.raises(OpenPhysicsError):
        operations.restore_workspace(fresh, fresh.paths, share.origin.root, "f" * 64)

    assert fresh.list_sharing_origins() == []
    assert fresh.get_sharing_install_state() is None

    bookkeeping.attach_origin(fresh, share.origin.identity(), share.origin.root)
    with pytest.raises(OpenPhysicsError):
        operations.restore_workspace(fresh, fresh.paths, share.origin.root, "f" * 64)
    assert [row["origin_id"] for row in fresh.list_sharing_origins()] == [share.origin_id]


def test_a_modified_database_is_restored_only_with_the_users_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under the real settle window: a fresh workspace first sees the changed
    database and refuses it as still arriving, detaching the origin; what it
    observed stays with the workspace's record, so the restore past the window
    reaches the question, and the same call with the answer restores it
    (review B1)."""
    t0 = datetime(2026, 9, 30, 10, 0, 0, tzinfo=UTC)
    now = {"seconds": 0}
    monkeypatch.setattr(
        discovery,
        "utc_now",
        lambda: (t0 + timedelta(seconds=now["seconds"])).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    setup = _personal(tmp_path)
    share: Share = setup["share"]
    checkpoint = setup["checkpoint"]
    path = share.origin.database_path(checkpoint)
    path.write_bytes(lzma.compress(lzma.decompress(path.read_bytes()), preset=1))
    fresh = ensure_project(tmp_path / "fresh")

    def restore(**options: Any) -> Any:
        return operations.restore_workspace(
            fresh, fresh.paths, share.origin.root, checkpoint, **options
        )

    with pytest.raises(CheckpointIncompleteError, match="still arriving"):
        restore(load_modified=True)
    assert fresh.list_sharing_origins() == []

    now["seconds"] = discovery._ARRIVAL_SETTLE_SECONDS - 1
    with pytest.raises(CheckpointIncompleteError):
        restore()

    now["seconds"] = discovery._ARRIVAL_SETTLE_SECONDS
    with pytest.raises(DatabaseModifiedError) as refused:
        restore()
    assert str(refused.value) == operations.database_warning(checkpoint)
    assert fresh.list_sharing_origins() == []
    assert fresh.get_sharing_install_state() is None
    assert node_rows(fresh) == {}

    now["seconds"] += 1
    own, _ = restore(load_modified=True)
    assert own.base_checkpoint == checkpoint
    assert node_rows(fresh)["X"]["content"] == "x0"


def test_a_restore_that_committed_keeps_its_origin_and_base_whatever_follows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure after the commit is no refusal: the marker still reads
    `finishing`, so the origin the restore attached and the base it adopted
    stay for recovery to finish, which it does."""
    setup = _personal(tmp_path)
    share: Share = setup["share"]
    fresh = ensure_project(tmp_path / "fresh")

    def stopped(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("the daemon stopped while finishing")

    with monkeypatch.context() as patch:
        patch.setattr(install_module, "finish_install", stopped)
        with pytest.raises(RuntimeError, match="stopped while finishing"):
            operations.restore_workspace(
                fresh, fresh.paths, share.origin.root, setup["checkpoint"]
            )

    assert fresh.get_sharing_install_state()["phase"] == "finishing"
    assert sorted(row["origin_id"] for row in fresh.list_sharing_origins()) == sorted(
        [share.origin_id, setup["group_id"]]
    )
    assert bookkeeping.read_draft(fresh, share.origin_id).base_checkpoint == setup["checkpoint"]

    fresh._bind_install_holder(None)
    recover_install(fresh, fresh.paths)
    assert fresh.get_sharing_install_state() is None
    assert (fresh.paths.root / "write-up/intro.tex").read_text() == "hello"


def test_a_restore_whose_read_of_the_bookkeeping_units_fails_locally_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The checkpoint's `workspace_bookkeeping` units read from its finished
    copy, SQLite failing there for a reason of the machine's: the restore
    refuses with `CheckpointIncompleteError` naming the copy's directory,
    installs nothing, and detaches the origin it attached."""
    import sqlite3

    from openphysics.sharing.families import family_for
    from openphysics.sharing.materialize import BUILD_PREFIX

    setup = _personal(tmp_path)
    share: Share = setup["share"]
    fresh = ensure_project(tmp_path / "fresh")
    family = family_for("workspace_bookkeeping")
    real = family.unit_ids

    def unit_ids(context: Any) -> Any:
        if not context.paths.root.name.startswith(BUILD_PREFIX):
            error = sqlite3.OperationalError("disk I/O error")
            error.sqlite_errorcode = sqlite3.SQLITE_IOERR_READ  # type: ignore[attr-defined]
            error.sqlite_errorname = "SQLITE_IOERR_READ"  # type: ignore[attr-defined]
            raise error
        return real(context)

    with monkeypatch.context() as patch:
        patch.setattr(family, "unit_ids", unit_ids)
        with pytest.raises(CheckpointIncompleteError) as refused:
            operations.restore_workspace(
                fresh, fresh.paths, share.origin.root, setup["checkpoint"]
            )

    cache = fresh.paths.openphysics_dir / "sharing" / "cache" / share.origin_id
    (root,) = (entry for entry in cache.glob(f"{setup['checkpoint']}.*") if entry.is_dir())
    assert str(refused.value) == (
        "the checkpoint could not be read on this machine: disk I/O error "
        f"(SQLITE_IOERR_READ) (local copy in {root})"
    )
    assert fresh.list_sharing_origins() == []
    assert fresh.get_sharing_install_state() is None
    assert node_rows(fresh) == {}


def test_another_attached_origin_refuses_the_restore(tmp_path: Path) -> None:
    setup = _personal(tmp_path)
    fresh = ensure_project(tmp_path / "fresh")
    elsewhere = OriginStore.create(tmp_path / "elsewhere", label="x", audience="collaborators")
    bookkeeping.attach_origin(fresh, elsewhere.identity(), elsewhere.root)

    with pytest.raises(ConflictError, match=elsewhere.identity().origin_id):
        operations.restore_workspace(
            fresh, fresh.paths, setup["share"].origin.root, setup["checkpoint"]
        )

    assert [row["origin_id"] for row in fresh.list_sharing_origins()] == [
        elsewhere.identity().origin_id
    ]


def test_restoring_into_the_origin_already_attached_is_allowed(tmp_path: Path) -> None:
    setup = _personal(tmp_path)
    share: Share = setup["share"]
    fresh = ensure_project(tmp_path / "fresh")
    bookkeeping.attach_origin(fresh, share.origin.identity(), share.origin.root)

    own, _restored = operations.restore_workspace(
        fresh, fresh.paths, share.origin.root, setup["checkpoint"]
    )

    assert own.base_checkpoint == setup["checkpoint"]


def test_restore_drafts_answers_inside_an_install_batch(tmp_path: Path) -> None:
    """The restore's commit calls it inside the install's one transaction; its
    answer is read through that transaction, which a fresh connection cannot see."""
    store: OpenPhysicsStore = ensure_project(tmp_path / "p")
    unit = {
        "origin_id": "origin-00000000000000aa",
        "label": "group",
        "audience": "collaborators",
        "format_version": 1,
        "base_checkpoint": None,
        "base_scope": [],
        "scope": [],
        "pending_sources": [],
    }

    with store.atomic_write_batch():
        (draft,) = bookkeeping.restore_drafts(store, [unit])

    assert draft.origin_id == "origin-00000000000000aa"
    assert bookkeeping.read_draft(store, draft.origin_id) == draft


def test_a_malformed_bookkeeping_unit_makes_the_restore_refuse_the_checkpoint_as_invalid(
    tmp_path: Path,
) -> None:
    """A `workspace_bookkeeping` row its family refuses is a malformed published
    unit, so the checkpoint is invalid (sharing.md § `operations.py`
    `restore_workspace`, § Reading a checkpoint); the restore refuses before its
    commit and leaves the fresh workspace as it found it."""
    from openphysics.errors import CheckpointInvalidError

    import checkpoint_lab

    setup = _personal(tmp_path)
    share: Share = setup["share"]
    assert checkpoint_lab.rows(
        share.origin, setup["checkpoint"], "SELECT COUNT(*) FROM sharing_origins"
    ) != [(0,)]
    checkpoint = checkpoint_lab.rewrite(
        share.origin,
        setup["checkpoint"],
        mutate=lambda conn: conn.execute("UPDATE sharing_origins SET format_version = 'one'"),
    )
    fresh = ensure_project(tmp_path / "fresh")

    with pytest.raises(CheckpointInvalidError, match="workspace_bookkeeping"):
        operations.restore_workspace(fresh, fresh.paths, share.origin.root, checkpoint)

    assert fresh.list_sharing_origins() == []
    assert fresh.get_sharing_install_state() is None
    assert node_rows(fresh) == {}
