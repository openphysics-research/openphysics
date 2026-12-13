"""The sharing operation routes, per daemon-api-contract.md §Sharing.

Two workspaces, each with its own daemon app, share one origin folder: `theirs`
publishes through the Push routes and `ours` integrates through the Pull and
Move Base routes. Every scenario runs through the routes; the store is read
directly only to see what an operation left behind.
"""

from __future__ import annotations

import errno
import gc
import lzma
import os
import shutil
import sqlite3
import threading
import time
import weakref
from datetime import UTC, datetime, timedelta
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from openphysics.sharing import bookkeeping, discovery, operations

from sharing_fixtures import (
    Workspace,
    create_origin,
    database_rows,
    handle,
    set_attempt,
    workspace,
)


NODE_FIELDS: dict[str, Any] = {
    "description": "a statement",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
    "actor": "human",
}


def goal(ws: Workspace, label: str) -> str:
    return ws.store.target_create(label=label, deliverables=["a result"], actor="human")["id"]


def node(ws: Workspace, label: str, content: str, target: str, *, update: bool = False) -> str:
    ws.store.store_node(
        label=label,
        content=content,
        target=target,
        dependencies=[],
        may_update=True if update else None,
        **NODE_FIELDS,
    )
    return uid(ws, label)


def uid(ws: Workspace, label: str) -> str:
    with ws.store.read_transaction() as connection:
        row = connection.execute("SELECT uid FROM nodes WHERE label = ?", (label,)).fetchone()
    assert row is not None, label
    return str(row["uid"])


def content(ws: Workspace, label: str) -> str | None:
    with ws.store.read_transaction() as connection:
        row = connection.execute(
            "SELECT content FROM nodes WHERE label = ?", (label,)
        ).fetchone()
    return None if row is None else str(row["content"])


def attach(ws: Workspace, folder: Path) -> str:
    body = ws.client.post("/sharing/origins/attach", json={"folder": str(folder)}).json()
    assert body["ok"] is True, body
    return body["origin"]["origin_id"]


def push(ws: Workspace, origin_id: str, **preview: Any) -> str:
    """Preview and confirm a Push through the routes; the published checkpoint."""
    previewed = ws.client.post(
        f"/sharing/origins/{origin_id}/push/preview",
        json={"collaborator_name": "Ada", **preview},
    ).json()
    assert previewed["ok"] is True, previewed
    confirmed = ws.client.post(
        f"/sharing/origins/{origin_id}/push", json={"attempt_id": previewed["attempt_id"]}
    ).json()
    assert confirmed["ok"] is True, confirmed
    return confirmed["checkpoint_id"]


def pull_preview(ws: Workspace, origin_id: str, checkpoint: str, **body: Any) -> dict[str, Any]:
    return ws.client.post(
        f"/sharing/origins/{origin_id}/pull/preview",
        json={"checkpoint": checkpoint, **body},
    ).json()


def apply(
    ws: Workspace, origin_id: str, preview_id: str, choices: dict[str, str] | None = None,
    *, operation: str = "pull",
) -> dict[str, Any]:
    return ws.client.post(
        f"/sharing/origins/{origin_id}/{operation}",
        json={"preview_id": preview_id, "choices": choices or {}},
    ).json()


@dataclass
class Pair:
    theirs: Workspace
    ours: Workspace
    origin_id: str
    folder: Path
    goal: str
    first: str


@pytest.fixture()
def pair(tmp_path: Path) -> Pair:
    """`theirs` published G with X and Y; `ours` pulled it through the routes."""
    theirs = workspace(tmp_path / "theirs")
    folder = tmp_path / "group"
    origin_id = create_origin(theirs, folder)
    g = goal(theirs, "G")
    node(theirs, "X", "x0", g)
    node(theirs, "Y", "y0", g)
    first = push(theirs, origin_id)
    ours = workspace(tmp_path / "ours")
    attach(ours, folder)
    previewed = pull_preview(ours, origin_id, first)
    assert previewed["ok"] is True and previewed["unresolved"] == [], previewed
    assert apply(ours, origin_id, previewed["preview_id"])["ok"] is True
    return Pair(theirs, ours, origin_id, folder, g, first)


def _diverged(pair: Pair) -> tuple[str, dict[str, Any]]:
    """X and Y edited on both sides; the Pull preview of theirs, and its checkpoint."""
    node(pair.theirs, "X", "x theirs", pair.goal, update=True)
    node(pair.theirs, "Y", "y theirs", pair.goal, update=True)
    second = push(pair.theirs, pair.origin_id)
    node(pair.ours, "X", "x ours", pair.goal, update=True)
    node(pair.ours, "Y", "y ours", pair.goal, update=True)
    return second, pull_preview(pair.ours, pair.origin_id, second)


# --- Pull ---------------------------------------------------------------------


def test_a_pull_preview_answers_its_plan_choices_and_preview_id(pair: Pair) -> None:
    second, previewed = _diverged(pair)
    x_choice, y_choice = (f"unit:node:{uid(pair.ours, label)}" for label in ("X", "Y"))

    assert previewed["ok"] is True
    assert previewed["preview_id"].startswith("prev-")
    assert (previewed["operation"], previewed["origin_id"], previewed["checkpoint_id"]) == (
        "pull", pair.origin_id, second,
    )
    assert previewed["revisit"] is False and previewed["notice"] is None
    assert previewed["comparison"]["research"] == [pair.first]
    assert previewed["comparison"]["ambiguous"] is False
    assert previewed["carried"] == []
    side = f"{pair.origin_id}:{second}"
    assert previewed["plan"]["sources"] == [side]
    assert set(previewed["unresolved"]) == {x_choice, y_choice}
    choices = {choice["choice_id"]: choice for choice in previewed["choices"]}
    x = choices[x_choice]
    assert x["kind"] == "alternatives" and x["selected"] is None
    assert x["default"] is None
    assert x["options"] == ["workspace", side, "keep_both"]
    assert x["unit"] == {"family": "node", "id": uid(pair.ours, "X"), "name": "X"}
    assert x["contribution"] == {"family": "goal", "id": pair.goal, "name": "G"}
    assert set(previewed["plan"]) == {
        "sources", "selections", "substitutions", "removals", "label_renames", "renames",
        "assessments", "non_ordered", "writes", "deletions", "conflicts", "names",
    }
    assert previewed["plan"]["conflicts"] == []


def test_an_ordinary_repeat_pull_answers_noop_and_writes_nothing(pair: Pair) -> None:
    revisions = pair.ours.store.get_revision_snapshot()

    answer = pull_preview(pair.ours, pair.origin_id, pair.first)

    assert answer == {"ok": True, "noop": True}
    assert pair.ours.store.get_revision_snapshot() == revisions
    assert pair.ours.backend.sharing._previews == {}


def test_a_revisit_reopens_a_covered_checkpoint(pair: Pair) -> None:
    previewed = pull_preview(pair.ours, pair.origin_id, pair.first, revisit=True)

    assert previewed["ok"] is True and previewed["revisit"] is True
    applied = apply(pair.ours, pair.origin_id, previewed["preview_id"])
    assert applied["ok"] is True, applied
    (row,) = applied["draft"]["pending_sources"]
    assert row["source"] == pair.first and row["revisit"] is True


def test_a_pull_applies_with_its_answers_and_answers_the_draft(pair: Pair) -> None:
    second, previewed = _diverged(pair)
    x_choice, y_choice = (f"unit:node:{uid(pair.ours, label)}" for label in ("X", "Y"))
    side = previewed["plan"]["sources"][0]
    before = pair.ours.revision("sharing_draft")

    applied = apply(
        pair.ours, pair.origin_id, previewed["preview_id"], {x_choice: "workspace", y_choice: side}
    )

    assert applied["ok"] is True and applied["applied"] is True, applied
    assert (applied["origin_id"], applied["checkpoint_id"]) == (pair.origin_id, second)
    assert applied["warnings"] == []
    assert {row["source"] for row in applied["draft"]["pending_sources"]} == {pair.first, second}
    assert (content(pair.ours, "X"), content(pair.ours, "Y")) == ("x ours", "y theirs")
    assert pair.ours.revision("sharing_draft") > before
    assert previewed["preview_id"] not in pair.ours.backend.sharing._previews


def test_an_answer_names_a_side_by_the_first_12_characters_of_its_checkpoint(pair: Pair) -> None:
    """`sharing.md` §Choices: the prefix stands for the side's label, which the
    preview's answers and plan then carry, on the resolve and the apply route."""
    second, previewed = _diverged(pair)
    x_choice, y_choice = (f"unit:node:{uid(pair.ours, label)}" for label in ("X", "Y"))
    side = f"{pair.origin_id}:{second}"
    assert previewed["plan"]["sources"] == [side]
    url = f"/sharing/origins/{pair.origin_id}/pull/resolve"

    short = pair.ours.client.post(
        url, json={"preview_id": previewed["preview_id"], "choices": {x_choice: second[:11]}}
    ).json()
    assert short["ok"] is False and "offers" in short["errors"][0]["message"], short

    resolved = pair.ours.client.post(
        url, json={"preview_id": previewed["preview_id"], "choices": {x_choice: second[:12]}}
    ).json()
    assert resolved["ok"] is True, resolved
    assert resolved["answers"] == {x_choice: side}
    assert resolved["plan"]["selections"][f"node:{uid(pair.ours, 'X')}"] == side

    applied = apply(pair.ours, pair.origin_id, resolved["preview_id"], {y_choice: second[:12]})
    assert applied["ok"] is True and applied["applied"] is True, applied
    assert (content(pair.ours, "X"), content(pair.ours, "Y")) == ("x theirs", "y theirs")


def test_a_local_edit_refreshes_the_preview_and_its_choice_ids_replay(pair: Pair) -> None:
    """The refused apply answers the refreshed preview under a fresh id, keeping
    X's answer whose inputs did not move; the Y answer is given again by the same
    opaque choice id and the refreshed preview installs."""
    _second, previewed = _diverged(pair)
    x_choice, y_choice = (f"unit:node:{uid(pair.ours, label)}" for label in ("X", "Y"))
    side = previewed["plan"]["sources"][0]
    node(pair.ours, "Y", "y ours, again", pair.goal, update=True)

    refused = apply(
        pair.ours, pair.origin_id, previewed["preview_id"], {x_choice: "workspace", y_choice: side}
    )

    assert refused["ok"] is False and refused["errors"][0]["message"]
    refreshed = refused["preview"]
    assert refreshed["preview_id"] != previewed["preview_id"]
    assert set(pair.ours.backend.sharing._previews) == {refreshed["preview_id"]}
    choices = {choice["choice_id"]: choice for choice in refreshed["choices"]}
    assert choices[x_choice]["selected"] == "workspace"
    assert choices[y_choice]["selected"] is None
    assert refreshed["unresolved"] == [y_choice]
    assert content(pair.ours, "Y") == "y ours, again"
    assert len(pair.ours.backend.sharing_draft(pair.origin_id)["pending_sources"]) == 1

    applied = apply(pair.ours, pair.origin_id, refreshed["preview_id"], {y_choice: side})

    assert applied["ok"] is True, applied
    assert (content(pair.ours, "X"), content(pair.ours, "Y")) == ("x ours", "y theirs")


def test_a_retried_request_after_a_refresh_is_refused_and_keeps_the_local_edit(
    pair: Pair,
) -> None:
    """The same request sent twice — a double submit, a command re-run from the
    shell's history — cannot install the answer given before the local edit: the
    refused id is no longer held, and only the refresh leads on."""
    _second, previewed = _diverged(pair)
    x_choice, y_choice = (f"unit:node:{uid(pair.ours, label)}" for label in ("X", "Y"))
    answers = {x_choice: "workspace", y_choice: previewed["plan"]["sources"][0]}
    node(pair.ours, "Y", "y ours, again", pair.goal, update=True)
    assert apply(pair.ours, pair.origin_id, previewed["preview_id"], answers)["ok"] is False

    retried = apply(pair.ours, pair.origin_id, previewed["preview_id"], answers)

    assert retried["ok"] is False
    assert previewed["preview_id"] in retried["errors"][0]["message"]
    assert "preview" not in retried
    assert content(pair.ours, "Y") == "y ours, again"


def test_a_second_preview_of_an_installed_checkpoint_applies_as_a_noop(pair: Pair) -> None:
    """Two previews of one checkpoint: once the first installs, the second's
    refresh finds the checkpoint covered, an ordinary repeat. It answers the
    no-op, writes nothing, and its id is gone."""
    node(pair.theirs, "Z", "z", pair.goal)
    checkpoint = push(pair.theirs, pair.origin_id)
    first = pull_preview(pair.ours, pair.origin_id, checkpoint)
    second = pull_preview(pair.ours, pair.origin_id, checkpoint)
    assert apply(pair.ours, pair.origin_id, first["preview_id"])["ok"] is True
    revisions = pair.ours.store.get_revision_snapshot()

    answer = apply(pair.ours, pair.origin_id, second["preview_id"])

    assert answer == {"ok": True, "noop": True}
    assert pair.ours.store.get_revision_snapshot() == revisions
    assert pair.ours.backend.sharing._previews == {}
    again = apply(pair.ours, pair.origin_id, second["preview_id"])
    assert again["ok"] is False and second["preview_id"] in again["errors"][0]["message"]
    installed = apply(pair.ours, pair.origin_id, first["preview_id"])
    assert installed["ok"] is False and first["preview_id"] in installed["errors"][0]["message"]


def test_the_registry_holds_the_sixteen_latest_previews(pair: Pair) -> None:
    node(pair.theirs, "Z", "z", pair.goal)
    checkpoint = push(pair.theirs, pair.origin_id)
    ids = [pull_preview(pair.ours, pair.origin_id, checkpoint)["preview_id"] for _ in range(17)]

    assert list(pair.ours.backend.sharing._previews) == ids[1:]
    evicted = apply(pair.ours, pair.origin_id, ids[0])
    assert evicted["ok"] is False and ids[0] in evicted["errors"][0]["message"]
    assert content(pair.ours, "Z") is None
    assert apply(pair.ours, pair.origin_id, ids[1])["ok"] is True
    assert content(pair.ours, "Z") == "z"


def test_a_detach_drops_the_origins_previews(pair: Pair) -> None:
    node(pair.theirs, "Z", "z", pair.goal)
    previewed = pull_preview(pair.ours, pair.origin_id, push(pair.theirs, pair.origin_id))
    assert previewed["preview_id"] in pair.ours.backend.sharing._previews

    assert pair.ours.client.post(f"/sharing/origins/{pair.origin_id}/detach").json()["ok"]

    assert previewed["preview_id"] not in pair.ours.backend.sharing._previews
    attach(pair.ours, pair.folder)
    refused = apply(pair.ours, pair.origin_id, previewed["preview_id"])
    assert refused["ok"] is False and previewed["preview_id"] in refused["errors"][0]["message"]
    assert content(pair.ours, "Z") is None


def test_a_preview_whose_origin_was_detached_while_it_was_built_is_not_held(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics import sharing_surface

    node(pair.theirs, "Z", "z", pair.goal)
    checkpoint = push(pair.theirs, pair.origin_id)
    prepare = sharing_surface.operations.preview_pull

    def detached_meanwhile(store: Any, *args: Any, **kwargs: Any) -> Any:
        preview = prepare(store, *args, **kwargs)
        bookkeeping.detach_origin(store, pair.origin_id)
        return preview

    monkeypatch.setattr(sharing_surface.operations, "preview_pull", detached_meanwhile)

    refused = pull_preview(pair.ours, pair.origin_id, checkpoint)

    assert refused["ok"] is False and pair.origin_id in refused["errors"][0]["message"]
    assert pair.ours.backend.sharing._previews == {}


class _YieldingLock:
    """The surface's lock, pausing after the preview's thread releases it, so a
    purge queued on it runs in any gap the hold leaves between two sections."""

    def __init__(self, inner: Any, yielding: Any) -> None:
        self._inner, self._yielding = inner, yielding

    def __enter__(self) -> Any:
        return self._inner.__enter__()

    def __exit__(self, *exc: Any) -> Any:
        released = self._inner.__exit__(*exc)
        if self._yielding():
            time.sleep(0.3)
        return released


def test_a_detach_that_deletes_the_row_after_the_holds_check_drops_the_preview(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hold's check and its insert are one section of the surface's lock,
    under which a detach purges: a detach whose row delete lands between them
    purges once the preview is held, so no preview of a detached origin stays."""
    from openphysics import sharing_surface

    node(pair.theirs, "Z", "z", pair.goal)
    checkpoint = push(pair.theirs, pair.origin_id)
    surface = pair.ours.backend.sharing
    checking, deleted = threading.Event(), threading.Event()
    built = threading.local()
    prepare = sharing_surface.operations.preview_pull
    origin_row = surface._origin_row
    detach = sharing_surface.bookkeeping.detach_origin

    def marked(*args: Any, **kwargs: Any) -> Any:
        preview = prepare(*args, **kwargs)
        built.preview = True
        return preview

    def hold_check(origin_id: str) -> dict[str, Any]:
        row = origin_row(origin_id)
        if getattr(built, "preview", False):
            checking.set()
            assert deleted.wait(10)
        return row

    def detach_after_the_check(store: Any, origin_id: str) -> Any:
        assert checking.wait(10)
        dropped = detach(store, origin_id)
        deleted.set()
        return dropped

    monkeypatch.setattr(sharing_surface.operations, "preview_pull", marked)
    monkeypatch.setattr(surface, "_origin_row", hold_check)
    monkeypatch.setattr(
        surface, "_lock", _YieldingLock(surface._lock, lambda: getattr(built, "preview", False))
    )
    monkeypatch.setattr(sharing_surface.bookkeeping, "detach_origin", detach_after_the_check)
    answers: dict[str, Any] = {}

    def run(key: str, method: str, path: str, body: dict[str, Any] | None) -> None:
        answers[key] = getattr(pair.ours.client, method)(path, json=body).json()

    detaching = threading.Thread(
        target=run, args=("detach", "post", f"/sharing/origins/{pair.origin_id}/detach", None)
    )
    detaching.start()
    time.sleep(0.2)
    previewing = threading.Thread(
        target=run,
        args=(
            "preview",
            "post",
            f"/sharing/origins/{pair.origin_id}/pull/preview",
            {"checkpoint": checkpoint},
        ),
    )
    previewing.start()
    previewing.join(20)
    detaching.join(20)

    assert answers["detach"]["ok"] is True, answers
    assert answers["preview"]["ok"] is True, answers
    assert surface._previews == {}
    assert pair.ours.store.get_sharing_origin(pair.origin_id) is None


@pytest.mark.parametrize("operation", ["pull", "move_base"])
def test_a_preview_answers_beside_a_push_the_daemon_is_running(
    pair: Pair, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A preview waits on no operation of its origin: one requested while our
    Push is held between its steps 3 and 4 answers before the Push is released,
    and shows on the origin's progress board until it answers."""
    from openphysics import sharing_surface

    node(pair.theirs, "Z", "z", pair.goal)
    checkpoint = push(pair.theirs, pair.origin_id)
    ours = pair.ours
    previewed = ours.client.post(
        f"/sharing/origins/{pair.origin_id}/push/preview", json={"collaborator_name": "Bo"}
    ).json()
    handle = bookkeeping.open_origin(ours.store, pair.origin_id)
    entered, release = threading.Event(), threading.Event()
    write_checkpoint = handle.write_checkpoint

    def held(manifest: Any, **kwargs: Any) -> str:
        entered.set()
        assert release.wait(20)
        return write_checkpoint(manifest, **kwargs)

    handle.write_checkpoint = held  # type: ignore[method-assign]
    shown_as_answered: list[dict[str, Any]] = []
    view = sharing_surface._preview_view

    def answered(preview: Any) -> dict[str, Any]:
        shown_as_answered.append(ours.backend.sharing.progress(pair.origin_id))
        return view(preview)

    monkeypatch.setattr(sharing_surface, "_preview_view", answered)
    answers: dict[str, Any] = {}

    def run(key: str, path: str, body: dict[str, Any]) -> None:
        answers[key] = ours.client.post(path, json=body).json()

    pushing = threading.Thread(
        target=run,
        args=(
            "push",
            f"/sharing/origins/{pair.origin_id}/push",
            {"attempt_id": previewed["attempt_id"], "client_request_id": "req-push"},
        ),
    )
    pushing.start()
    route = "pull/preview" if operation == "pull" else "move-base/preview"
    try:
        assert entered.wait(20)
        previewing = threading.Thread(
            target=run,
            args=(
                "preview",
                f"/sharing/origins/{pair.origin_id}/{route}",
                {"checkpoint": checkpoint, "client_request_id": "req-prev"},
            ),
        )
        previewing.start()
        previewing.join(10)
        answered_first = not previewing.is_alive()
        push_still_held = pushing.is_alive()
    finally:
        release.set()
        pushing.join(20)
        previewing.join(20)
        handle.write_checkpoint = write_checkpoint  # type: ignore[method-assign]

    assert answered_first and push_still_held
    assert answers["preview"]["ok"] is True and answers["preview"]["operation"] == operation
    assert [
        (shown["operation"], shown["client_request_id"]) for shown in shown_as_answered
    ] == [(f"{operation}_preview", "req-prev")]
    assert answers["push"]["ok"] is True and answers["push"]["state"] == "recorded", answers


def _blocked_after_commit(monkeypatch: pytest.MonkeyPatch, blocked: Path) -> None:
    """Occupy ``blocked`` once an install has committed, as a local writer racing
    the replay would: the install then cannot place the file there."""
    from openphysics.sharing import install as install_module

    commit = install_module.commit_install

    def committed_then_blocked(*args: Any, **kwargs: Any) -> None:
        commit(*args, **kwargs)
        blocked.mkdir(parents=True)

    monkeypatch.setattr(install_module, "commit_install", committed_then_blocked)


def test_a_committed_install_missing_a_placement_answers_applied_with_warnings(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The durable decision was taken, so the answer is never a refusal."""
    for name in ("one", "two"):
        target = pair.theirs.backend.paths.root / "write-up" / f"{name}.tex"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(name, encoding="utf-8")
    checkpoint = push(pair.theirs, pair.origin_id)
    previewed = pull_preview(pair.ours, pair.origin_id, checkpoint)
    _blocked_after_commit(monkeypatch, pair.ours.backend.paths.root / "write-up" / "two.tex")

    applied = apply(pair.ours, pair.origin_id, previewed["preview_id"])

    assert applied["ok"] is True and applied["applied"] is True, applied
    (warning,) = applied["warnings"]
    assert "write-up/two.tex" in warning["message"]
    assert (pair.ours.backend.paths.root / "write-up" / "one.tex").read_text() == "one"
    assert checkpoint in {row["source"] for row in applied["draft"]["pending_sources"]}
    assert pair.ours.store.get_sharing_install_state() is None
    assert previewed["preview_id"] not in pair.ours.backend.sharing._previews


def _write_up(ws: Workspace, *names: str) -> None:
    for name in names:
        target = ws.backend.paths.root / "write-up" / f"{name}.tex"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(name, encoding="utf-8")


def _full_disk(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Every placement under `write-up/` fails with ENOSPC until the returned
    call frees the disk: a failure a retry can finish."""
    from openphysics.sharing import install as install_module

    replace = install_module.os.replace

    def full(source: Any, destination: Any, *args: Any, **kwargs: Any) -> None:
        if "write-up" in str(destination):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(destination))
        replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(install_module.os, "replace", full)
    return lambda: monkeypatch.setattr(install_module.os, "replace", replace)


def test_an_install_a_retry_can_finish_is_refused_as_committed_and_the_watcher_finishes_it(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The durable decision was taken, so the answer says so, and the preview it
    installed from is no longer held; the watcher's pass retries the finish, a
    pass while the disk is still full leaves it unfinished, and the first pass
    after it is freed places the files and clears the marker, with no restart."""
    from openphysics import daemon
    from openphysics.logging import read_log_records
    from openphysics.store import _internal as store_internal

    monkeypatch.setattr(store_internal, "_INSTALL_WAIT_SECONDS", 1.0)
    _write_up(pair.theirs, "one")
    checkpoint = push(pair.theirs, pair.origin_id)
    previewed = pull_preview(pair.ours, pair.origin_id, checkpoint)
    free = _full_disk(monkeypatch)

    refused = apply(pair.ours, pair.origin_id, previewed["preview_id"])

    assert refused["ok"] is False and "preview" not in refused, refused
    (error,) = refused["errors"]
    assert "committed" in error["message"] and os.strerror(errno.ENOSPC) in error["message"]
    assert pair.ours.store.get_sharing_install_state()["phase"] == "finishing"
    assert previewed["preview_id"] not in pair.ours.backend.sharing._previews

    placed = pair.ours.backend.paths.root / "write-up" / "one.tex"
    daemon._sharing_discovery_once(pair.ours.backend)
    assert pair.ours.store.get_sharing_install_state()["phase"] == "finishing"
    assert not placed.exists()

    free()
    daemon._sharing_discovery_once(pair.ours.backend)
    assert pair.ours.store.get_sharing_install_state() is None
    assert placed.read_text() == "one"
    events = [record["event"] for record in read_log_records(pair.ours.backend.paths)]
    assert "sharing_install_retry_failed" in events
    assert "sharing_install_finished" in events


def test_an_apply_behind_another_applys_unfinished_install_answers_for_its_own(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Move Base waiting behind a Pull of the same checkpoint whose finish
    failed began no install: it is refused, its preview stays held, and the
    unfinished install stays the Pull's."""
    from openphysics.sharing import install as install_module
    from openphysics.store import _internal as store_internal

    monkeypatch.setattr(store_internal, "_INSTALL_WAIT_SECONDS", 1.0)
    _write_up(pair.theirs, "one")
    checkpoint = push(pair.theirs, pair.origin_id)
    pulled = pull_preview(pair.ours, pair.origin_id, checkpoint)
    moved = pair.ours.client.post(
        f"/sharing/origins/{pair.origin_id}/move-base/preview", json={"checkpoint": checkpoint}
    ).json()
    assert pulled["ok"] is True and moved["ok"] is True, (pulled, moved)
    _full_disk(monkeypatch)
    stage = install_module._stage

    def slow_stage(*args: Any, **kwargs: Any) -> Any:
        time.sleep(1.0)
        return stage(*args, **kwargs)

    monkeypatch.setattr(install_module, "_stage", slow_stage)
    answers: dict[str, Any] = {}

    def run(key: str, operation: str, preview_id: str) -> None:
        answers[key] = apply(pair.ours, pair.origin_id, preview_id, operation=operation)

    pulling = threading.Thread(target=run, args=("pull", "pull", pulled["preview_id"]))
    moving = threading.Thread(target=run, args=("move_base", "move-base", moved["preview_id"]))
    pulling.start()
    time.sleep(0.3)
    moving.start()
    pulling.join(30)
    moving.join(30)

    assert "committed" in answers["pull"]["errors"][0]["message"], answers
    refused = answers["move_base"]
    assert refused["ok"] is False and "committed" not in refused["errors"][0]["message"]
    assert moved["preview_id"] in pair.ours.backend.sharing._previews
    marker = pair.ours.store.get_sharing_install_state()
    assert (marker["operation"], marker["phase"]) == ("pull", "finishing")
    assert os.strerror(errno.ENOSPC) in pair.ours.backend.sharing._unfinished["reason"]


def test_an_apply_that_outlived_another_origins_install_answers_for_its_own_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B (origin X) begins while A (origin Y) holds the marker; A fails before
    its commit and discards it; B's own install then commits and its finish
    fails for a full disk. B is answered as committed and retried, since the
    install it reports is the one its own run committed."""
    from openphysics import daemon
    from openphysics.sharing import install as install_module
    from openphysics.sharing import operations
    from openphysics.store import _internal as store_internal

    monkeypatch.setattr(store_internal, "_INSTALL_WAIT_SECONDS", 1.0)
    theirs = workspace(tmp_path / "theirs")
    x_folder, y_folder = tmp_path / "x", tmp_path / "y"
    x_id = create_origin(theirs, x_folder)
    y_id = create_origin(theirs, y_folder)
    _write_up(theirs, "one")
    y_checkpoint = push(theirs, y_id)
    x_checkpoint = push(theirs, x_id)
    ours = workspace(tmp_path / "ours")
    attach(ours, x_folder)
    attach(ours, y_folder)
    a_preview = pull_preview(ours, y_id, y_checkpoint)
    b_preview = pull_preview(ours, x_id, x_checkpoint)
    assert a_preview["ok"] is True and b_preview["ok"] is True, (a_preview, b_preview)
    b_began = threading.Event()
    stage = install_module._stage

    def a_fails_staging(store: Any, paths: Any, origin: Any, *args: Any) -> Any:
        if str(origin.root) == str(y_folder):
            assert b_began.wait(10)
            raise OSError(errno.EIO, os.strerror(errno.EIO), str(y_folder))
        return stage(store, paths, origin, *args)

    apply_preview = operations.apply_preview

    def b_after_a(store: Any, paths: Any, preview: Any, *args: Any, **kwargs: Any) -> Any:
        if preview.origin_id == x_id:
            b_began.set()
            deadline = time.monotonic() + 10
            while store.get_sharing_install_state() is not None:
                assert time.monotonic() < deadline
                time.sleep(0.02)
        return apply_preview(store, paths, preview, *args, **kwargs)

    monkeypatch.setattr(install_module, "_stage", a_fails_staging)
    monkeypatch.setattr(operations, "apply_preview", b_after_a)
    free = _full_disk(monkeypatch)
    answers: dict[str, Any] = {}

    def run(key: str, origin_id: str, preview_id: str) -> None:
        answers[key] = apply(ours, origin_id, preview_id)

    a = threading.Thread(target=run, args=("A", y_id, a_preview["preview_id"]))
    a.start()
    deadline = time.monotonic() + 10
    while ours.store.get_sharing_install_state() is None:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    b = threading.Thread(target=run, args=("B", x_id, b_preview["preview_id"]))
    b.start()
    a.join(30)
    b.join(30)

    assert "installed nothing" in answers["A"]["errors"][0]["message"], answers
    (error,) = answers["B"]["errors"]
    assert "committed" in error["message"] and os.strerror(errno.ENOSPC) in error["message"]
    assert b_preview["preview_id"] not in ours.backend.sharing._previews
    marker = ours.store.get_sharing_install_state()
    assert (marker["origin_id"], marker["phase"]) == (x_id, "finishing")

    free()
    daemon._sharing_discovery_once(ours.backend)
    assert ours.store.get_sharing_install_state() is None
    assert (ours.backend.paths.root / "write-up" / "one.tex").read_text() == "one"


def test_a_full_or_read_only_database_inside_the_commit_installs_nothing_and_keeps_the_preview(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite reports a full disk as `sqlite3.OperationalError`, not `OSError`:
    the commit rolled back, so nothing is installed and the preview is kept."""
    import sqlite3

    _write_up(pair.theirs, "one")
    checkpoint = push(pair.theirs, pair.origin_id)
    previewed = pull_preview(pair.ours, pair.origin_id, checkpoint)
    store = pair.ours.store
    derive = store.apply_shared_derived_state

    for failure in ("database or disk is full", "attempt to write a readonly database"):

        def full(*_args: Any, _failure: str = failure, **_kwargs: Any) -> None:
            raise sqlite3.OperationalError(_failure)

        monkeypatch.setattr(store, "apply_shared_derived_state", full)
        refused = apply(pair.ours, pair.origin_id, previewed["preview_id"])

        assert refused["ok"] is False and "preview" not in refused, refused
        (error,) = refused["errors"]
        assert failure in error["message"] and "committed" not in error["message"]
        assert store.get_sharing_install_state() is None
        assert previewed["preview_id"] in pair.ours.backend.sharing._previews

    monkeypatch.setattr(store, "apply_shared_derived_state", derive)
    applied = apply(pair.ours, pair.origin_id, previewed["preview_id"])
    assert applied["ok"] is True and applied["applied"] is True, applied
    assert (pair.ours.backend.paths.root / "write-up" / "one.tex").read_text() == "one"


def test_an_install_that_fails_before_its_commit_is_refused_and_its_preview_stays(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.sharing import install as install_module

    _write_up(pair.theirs, "one")
    checkpoint = push(pair.theirs, pair.origin_id)
    previewed = pull_preview(pair.ours, pair.origin_id, checkpoint)
    stage = install_module._stage

    def full(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), "staging")

    monkeypatch.setattr(install_module, "_stage", full)
    refused = apply(pair.ours, pair.origin_id, previewed["preview_id"])

    assert refused["ok"] is False and "preview" not in refused, refused
    (error,) = refused["errors"]
    assert "committed" not in error["message"]
    assert os.strerror(errno.ENOSPC) in error["message"]
    assert pair.ours.store.get_sharing_install_state() is None
    assert not (pair.ours.backend.paths.root / "write-up" / "one.tex").exists()

    monkeypatch.setattr(install_module, "_stage", stage)
    applied = apply(pair.ours, pair.origin_id, previewed["preview_id"])
    assert applied["ok"] is True and applied["applied"] is True, applied


def test_an_apply_during_an_in_flight_push_is_refused_and_the_preview_stays(
    pair: Pair,
) -> None:
    node(pair.theirs, "Z", "z", pair.goal)
    previewed = pull_preview(pair.ours, pair.origin_id, push(pair.theirs, pair.origin_id))
    attempt_id = set_attempt(pair.ours, pair.origin_id, "prepared")

    refused = apply(pair.ours, pair.origin_id, previewed["preview_id"])

    assert refused["ok"] is False
    assert attempt_id in refused["errors"][0]["message"]
    assert content(pair.ours, "Z") is None
    assert previewed["preview_id"] in pair.ours.backend.sharing._previews

    pair.ours.store.set_sharing_publish_attempt_state(attempt_id, "abandoned")
    applied = apply(pair.ours, pair.origin_id, previewed["preview_id"])
    assert applied["ok"] is True, applied
    assert content(pair.ours, "Z") == "z"


def test_an_apply_while_another_install_holds_the_marker_is_refused(pair: Pair) -> None:
    node(pair.theirs, "Z", "z", pair.goal)
    previewed = pull_preview(pair.ours, pair.origin_id, push(pair.theirs, pair.origin_id))
    store = pair.ours.store
    store.begin_sharing_install(
        operation="pull",
        origin_id=pair.origin_id,
        checkpoint_id="f" * 64,
        holder_token="another-install",
        staging_dir=".openphysics/sharing/staging/install-0000000000000000",
        journal_path=".openphysics/sharing/staging/install-0000000000000000/journal.jsonl",
    )
    try:
        refused = apply(pair.ours, pair.origin_id, previewed["preview_id"])
    finally:
        store.clear_sharing_install(holder_token="another-install")
        store._bind_install_holder(None)

    assert refused["ok"] is False and "in progress" in refused["errors"][0]["message"]
    assert content(pair.ours, "Z") is None
    assert apply(pair.ours, pair.origin_id, previewed["preview_id"])["ok"] is True
    assert content(pair.ours, "Z") == "z"


def test_a_roster_the_workspace_refuses_answers_the_refreshed_preview(
    tmp_path: Path,
) -> None:
    """The route hands the install the workspace's own roster validation, so a
    roster it refuses installs nothing and the refresh says why."""
    theirs = workspace(tmp_path / "theirs")
    folder = tmp_path / "home"
    origin_id = create_origin(theirs, folder, audience="personal")
    theirs.store.update_staff_setting([{"role_set": "calculator", "slot": "main", "roles": ["calculator"]}])
    checkpoint = push(theirs, origin_id, scope=["preferences"])
    ours = workspace(tmp_path / "ours")
    attach(ours, folder)
    assert ours.client.post(
        f"/sharing/origins/{origin_id}/scope", json={"scope": ["preferences"]}
    ).json()["ok"]
    before = ours.store.load_config().get("staff")
    previewed = pull_preview(ours, origin_id, checkpoint)
    side = previewed["plan"]["sources"][0]

    refused = apply(
        ours, origin_id, previewed["preview_id"], {choice: side for choice in previewed["unresolved"]}
    )

    assert refused["ok"] is False, refused
    assert "not a main-agent role" in refused["preview"]["notice"]
    assert refused["errors"][0]["message"] == refused["preview"]["notice"]
    assert ours.store.load_config().get("staff") == before
    assert ours.backend.sharing_draft(origin_id)["pending_sources"] == []


def test_an_unresolved_or_foreign_preview_is_refused(pair: Pair) -> None:
    """An apply leaving choices open answers the preview to apply next under a
    fresh id, its notice naming them; the refused id is no longer held."""
    _second, previewed = _diverged(pair)
    preview_id = previewed["preview_id"]

    unresolved = apply(pair.ours, pair.origin_id, preview_id)
    assert unresolved["ok"] is False and "unresolved" in unresolved["errors"][0]["message"]
    answered = unresolved["preview"]
    assert answered["preview_id"] != preview_id
    assert answered["unresolved"] == previewed["unresolved"]
    assert answered["notice"] == unresolved["errors"][0]["message"]
    replaced = apply(pair.ours, pair.origin_id, preview_id)
    assert replaced["ok"] is False and preview_id in replaced["errors"][0]["message"]
    assert "preview" not in replaced
    off_options = apply(
        pair.ours, pair.origin_id, answered["preview_id"], {answered["unresolved"][0]: "nobody"}
    )
    assert off_options["ok"] is False and "preview" not in off_options
    unknown = apply(pair.ours, pair.origin_id, "prev-0000000000000000")
    assert unknown["ok"] is False and "prev-0000000000000000" in unknown["errors"][0]["message"]
    wrong_operation = apply(
        pair.ours, pair.origin_id, answered["preview_id"], operation="move-base"
    )
    assert wrong_operation["ok"] is False
    assert (content(pair.ours, "X"), content(pair.ours, "Y")) == ("x ours", "y ours")


def test_a_refused_apply_names_each_set_of_conflicting_answers(tmp_path: Path) -> None:
    """Taking the preprint and the journal version both as the workspace's one
    paper (ruling R54): the apply installs nothing and answers the preview to
    apply next, whose plan names the two answers as one set of conflicting
    answers and whose two `overlap:` choices stay open, naming the paper each
    is offered against."""
    theirs = workspace(tmp_path / "theirs")
    folder = tmp_path / "group"
    origin_id = create_origin(theirs, folder)
    for identifiers in ({"arxiv_id": "2501.00001"}, {"doi": "10.1/x"}):
        theirs.store.upsert_paper_metadata(
            {**identifiers, "title": "A paper", "authors": ["Ada"]}, actor="human"
        )
    checkpoint = push(theirs, origin_id)
    ours = workspace(tmp_path / "ours")
    ours.store.upsert_paper_metadata(
        {"arxiv_id": "2501.00001", "doi": "10.1/x", "title": "Ours", "authors": ["Ada"]},
        actor="human",
    )
    attach(ours, folder)
    previewed = pull_preview(ours, origin_id, checkpoint)
    side = previewed["plan"]["sources"][0]
    held = "arxiv:2501.00001"
    both = sorted(
        f"overlap:literature_entry:{paper}:literature_entry:{held}"
        for paper in ("arxiv:2501.00001", "doi:10.1/x")
    )
    assert sorted(previewed["unresolved"]) == both

    refused = apply(ours, origin_id, previewed["preview_id"], {choice: side for choice in both})

    assert refused["ok"] is False
    answered = refused["preview"]
    assert answered["plan"]["conflicts"] == [both]
    assert sorted(answered["unresolved"]) == both
    choices = {choice["choice_id"]: choice for choice in answered["choices"]}
    for choice_id in both:
        assert choices[choice_id]["kind"] == "overlap"
        assert choices[choice_id]["selected"] is None
        assert choices[choice_id]["related"] == {
            "family": "literature_entry", "id": held, "name": "Ours",
        }
    (paper,) = ours.store.list_papers()
    assert paper["title"] == "Ours"


def test_every_pull_and_move_base_preview_answer_carries_the_running_agents(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The install waits on no agent, so each preview answer names what ran as
    it was built: a Pull's, the one a refused apply answers, a Move Base's."""
    from dataclasses import replace

    from openphysics import sharing_surface
    from openphysics.sharing.types import RunningAgents

    second, pulled = _diverged(pair)
    nothing = {"goals": [], "main_sessions": []}
    assert pulled["running_agents"] == nothing
    refused = apply(pair.ours, pair.origin_id, pulled["preview_id"])
    assert refused["ok"] is False and refused["preview"]["running_agents"] == nothing
    moved = pair.ours.client.post(
        f"/sharing/origins/{pair.origin_id}/move-base/preview", json={"checkpoint": second}
    ).json()
    assert moved["running_agents"] == nothing

    running = RunningAgents(goals=((pair.goal, "G"),), main_sessions=("session-1",))
    for name in ("preview_pull", "preview_move_base"):
        build = getattr(sharing_surface.operations, name)
        monkeypatch.setattr(
            sharing_surface.operations,
            name,
            lambda *args, _build=build, **kwargs: replace(
                _build(*args, **kwargs), running_agents=running
            ),
        )
    named = {"goals": [{"id": pair.goal, "label": "G"}], "main_sessions": ["session-1"]}
    assert pull_preview(pair.ours, pair.origin_id, second)["running_agents"] == named
    assert pair.ours.client.post(
        f"/sharing/origins/{pair.origin_id}/move-base/preview", json={"checkpoint": second}
    ).json()["running_agents"] == named


def test_a_preview_takes_the_trust_policy_and_the_preferred_side(pair: Pair) -> None:
    """The preview routes pass the trust policy and the preferred side to the
    planner and answer them; a refresh keeps them."""
    second, _previewed = _diverged(pair)
    base = f"/sharing/origins/{pair.origin_id}"

    lower = pull_preview(pair.ours, pair.origin_id, second, policy="lower")
    assert lower["ok"] is True and lower["trust_policy"] == "lower"
    preferred = pull_preview(
        pair.ours, pair.origin_id, second, policy="prefer_source", prefer_source=second
    )
    assert (preferred["trust_policy"], preferred["prefer_source"]) == ("prefer_source", second)
    moved = pair.ours.client.post(
        f"{base}/move-base/preview",
        json={"checkpoint": second, "policy": "individual"},
    ).json()
    assert moved["ok"] is True and moved["trust_policy"] == "individual"

    node(pair.ours, "X", "x ours, again", pair.goal, update=True)
    refreshed = apply(pair.ours, pair.origin_id, lower["preview_id"])
    assert refreshed["ok"] is False and refreshed["preview"]["trust_policy"] == "lower"

    unknown = pull_preview(pair.ours, pair.origin_id, second, policy="highest")
    assert unknown["ok"] is False and "highest" in unknown["errors"][0]["message"]
    stray = pull_preview(pair.ours, pair.origin_id, second, prefer_source=second)
    assert stray["ok"] is False
    for body in (
        {"checkpoint": second, "policy": 1},
        {"checkpoint": second, "prefer_source": ["a"]},
    ):
        assert pair.ours.client.post(f"{base}/pull/preview", json=body).status_code == 400


def test_the_operation_routes_refuse_malformed_bodies(pair: Pair) -> None:
    base = f"/sharing/origins/{pair.origin_id}"
    for path, body in (
        (f"{base}/pull/preview", {}),
        (f"{base}/pull/preview", {"checkpoint": pair.first, "revisit": "yes"}),
        (f"{base}/pull/preview", {"checkpoint": pair.first, "extra": 1}),
        (f"{base}/pull", {"preview_id": "prev-0000000000000000"}),
        (f"{base}/pull", {"preview_id": "prev-0000000000000000", "choices": ["a"]}),
        (
            f"{base}/pull",
            {"preview_id": "prev-0000000000000000", "choices": {}, "load_modified": "yes"},
        ),
        (f"{base}/move-base", {"preview_id": "prev-0", "choices": {}, "load_modified": 1}),
        (f"{base}/move-base/preview", {"checkpoint": 7}),
        (f"{base}/move-base", {"choices": {}}),
        (f"{base}/push/preview", {"collaborator_name": "Ada", "scope": "user_notes"}),
        (f"{base}/push", {}),
        ("/sharing/restore-workspace", {"folder": "/x"}),
        ("/sharing/restore-workspace", {"folder": "/x", "checkpoint": "a", "load_modified": None}),
    ):
        assert pair.ours.client.post(path, json=body).status_code == 400, (path, body)


# --- a database changed outside OpenPhysics (ruling R63) ---------------------------


_T0 = datetime(2026, 9, 30, 10, 0, 0, tzinfo=UTC)


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Discovery's clock, which the settle window is measured by, set by hand."""
    now = {"seconds": 0}
    monkeypatch.setattr(
        discovery,
        "utc_now",
        lambda: (_T0 + timedelta(seconds=now["seconds"])).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    return now


def _recompressed(folder: Path, checkpoint_id: str) -> None:
    """The checkpoint's database compressed again: the same rows under other
    bytes, well-formed and not what its manifest names."""
    path = handle(folder).database_path(checkpoint_id)
    path.write_bytes(lzma.compress(lzma.decompress(path.read_bytes()), preset=1))


def _row(ws: Workspace, origin_id: str, checkpoint_id: str) -> dict[str, Any]:
    rows = ws.client.get(f"/sharing/origins/{origin_id}/checkpoints").json()["checkpoints"]
    (row,) = [row for row in rows if row["checkpoint_id"] == checkpoint_id]
    return row


def _modified(pair: Pair, checkpoint_id: str, clock: dict[str, int]) -> None:
    """The checkpoint's database recompressed, first listed by ours as still
    arriving, and then the clock past the settle window."""
    _recompressed(pair.folder, checkpoint_id)
    row = _row(pair.ours, pair.origin_id, checkpoint_id)
    assert (row["arrival"], row["database_modified"]) == ("arriving", False)
    clock["seconds"] += discovery._ARRIVAL_SETTLE_SECONDS


def _applied_with(
    ws: Workspace, origin_id: str, preview_id: str, *, operation: str = "pull", **body: Any
) -> dict[str, Any]:
    return ws.client.post(
        f"/sharing/origins/{origin_id}/{operation}",
        json={"preview_id": preview_id, "choices": {}, **body},
    ).json()


@pytest.mark.parametrize("operation", ["pull", "move_base"])
def test_a_modified_database_is_applied_only_with_the_users_answer_every_time(
    pair: Pair, clock: dict[str, int], operation: str
) -> None:
    """The preview carries the warning and its text; the apply refuses with
    that text, marked, and keeps the preview; the same request with the answer
    installs it; a later preview of the checkpoint asks again."""
    node(pair.theirs, "X", "x theirs", pair.goal, update=True)
    second = push(pair.theirs, pair.origin_id)
    _modified(pair, second, clock)
    route = "pull" if operation == "pull" else "move-base"
    warning = operations.database_warning(second)

    previewed = pair.ours.client.post(
        f"/sharing/origins/{pair.origin_id}/{route}/preview", json={"checkpoint": second}
    ).json()
    assert previewed["ok"] is True, previewed
    assert previewed["database_modified"] is True
    assert previewed["database_warning"] == warning

    refused = _applied_with(pair.ours, pair.origin_id, previewed["preview_id"], operation=route)
    assert refused == {"ok": False, "errors": [{"message": warning}], "database_modified": True}
    assert content(pair.ours, "X") == "x0"
    refused = _applied_with(
        pair.ours, pair.origin_id, previewed["preview_id"], operation=route, load_modified=False
    )
    assert refused["database_modified"] is True

    applied = _applied_with(
        pair.ours, pair.origin_id, previewed["preview_id"], operation=route, load_modified=True
    )
    assert applied["ok"] is True and applied["applied"] is True, applied
    assert content(pair.ours, "X") == "x theirs"

    again = pull_preview(pair.ours, pair.origin_id, second, revisit=True)
    assert again["database_modified"] is True
    asked = _applied_with(pair.ours, pair.origin_id, again["preview_id"])
    assert asked["database_modified"] is True and asked["ok"] is False


def test_a_checkpoint_whose_database_verifies_is_applied_without_the_question(
    pair: Pair,
) -> None:
    node(pair.theirs, "X", "x theirs", pair.goal, update=True)
    second = push(pair.theirs, pair.origin_id)

    previewed = pull_preview(pair.ours, pair.origin_id, second)

    assert previewed["database_modified"] is False and previewed["database_warning"] is None
    applied = apply(pair.ours, pair.origin_id, previewed["preview_id"])
    assert applied["ok"] is True and "database_modified" not in applied
    assert content(pair.ours, "X") == "x theirs"


@pytest.mark.parametrize("operation", ["pull", "move-base"])
def test_a_changed_source_replaces_the_held_preview_and_asks_for_fresh_consent(
    pair: Pair, clock: dict[str, int], operation: str
) -> None:
    node(pair.theirs, "X", "x theirs", pair.goal, update=True)
    selected = push(pair.theirs, pair.origin_id)
    previewed = pair.ours.client.post(
        f"/sharing/origins/{pair.origin_id}/{operation}/preview",
        json={"checkpoint": selected},
    ).json()
    assert previewed["ok"] is True and previewed["database_modified"] is False
    _modified(pair, selected, clock)

    refreshed = _applied_with(
        pair.ours, pair.origin_id, previewed["preview_id"],
        operation=operation, load_modified=True,
    )

    assert refreshed["ok"] is False and "checkpoint read by this preview changed" in refreshed["errors"][0]["message"]
    current = refreshed["preview"]
    assert current["preview_id"] != previewed["preview_id"] and current["database_modified"] is True
    assert content(pair.ours, "X") == "x0"
    retry = _applied_with(pair.ours, pair.origin_id, previewed["preview_id"], operation=operation)
    assert retry["ok"] is False and "preview" not in retry
    asked = _applied_with(pair.ours, pair.origin_id, current["preview_id"], operation=operation)
    assert asked["ok"] is False and asked["database_modified"] is True
    applied = _applied_with(
        pair.ours, pair.origin_id, current["preview_id"], operation=operation, load_modified=True,
    )
    assert applied["ok"] is True and applied["applied"] is True
    assert content(pair.ours, "X") == "x theirs"


def test_a_modified_database_is_restored_only_with_the_users_answer(
    tmp_path: Path, clock: dict[str, int]
) -> None:
    """Under the real settle window: the fresh workspace's first restore finds
    the changed database still arriving, and one past the window, from the
    observation its record kept across the detach, asks; the answer restores it
    (review B1)."""
    home = workspace(tmp_path / "home")
    folder = tmp_path / "personal"
    origin_id = create_origin(home, folder, audience="personal")
    node(home, "X", "x0", goal(home, "G"))
    checkpoint = push(home, origin_id)
    _recompressed(folder, checkpoint)
    fresh = workspace(tmp_path / "fresh")
    body = {"folder": str(folder), "checkpoint": checkpoint}

    early = fresh.client.post(
        "/sharing/restore-workspace", json={**body, "load_modified": True}
    ).json()
    assert early["ok"] is False and "database_modified" not in early
    assert "still arriving" in early["errors"][0]["message"]
    assert fresh.backend.sharing_origins() == []

    clock["seconds"] = discovery._ARRIVAL_SETTLE_SECONDS
    refused = fresh.client.post("/sharing/restore-workspace", json=body).json()

    assert refused == {
        "ok": False,
        "errors": [{"message": operations.database_warning(checkpoint)}],
        "database_modified": True,
    }
    assert fresh.backend.sharing_origins() == [] and content(fresh, "X") is None
    restored = fresh.client.post(
        "/sharing/restore-workspace", json={**body, "load_modified": True}
    ).json()
    assert restored["ok"] is True, restored
    assert restored["draft"]["base"]["checkpoint_id"] == checkpoint
    assert content(fresh, "X") == "x0"


def test_every_read_of_a_modified_checkpoint_carries_the_warning(
    pair: Pair, clock: dict[str, int]
) -> None:
    """The listing row, the checkpoint's read, a unit read from it and a Diff
    of it each carry `database_modified` and the warning's text (storage.md § 6,
    review S1); the MCP tools answer these payloads."""
    node(pair.theirs, "X", "x theirs", pair.goal, update=True)
    second = push(pair.theirs, pair.origin_id)
    _modified(pair, second, clock)
    warning = operations.database_warning(second)
    base = f"/sharing/origins/{pair.origin_id}/checkpoints/{second}"

    row = _row(pair.ours, pair.origin_id, second)
    read = pair.ours.client.get(base).json()
    unit = pair.ours.client.get(
        f"{base}/unit", params={"family": "research_context", "id": "project"}
    ).json()
    diff = pair.ours.client.get(
        "/sharing/diff", params={"left": f"{pair.origin_id}:{second}", "right": "workspace"}
    ).json()
    both = pair.ours.client.get(
        "/sharing/diff",
        params={"left": f"{pair.origin_id}:{pair.first}", "right": f"{pair.origin_id}:{second}"},
    ).json()

    for answer in (row, read, unit, diff, both):
        assert (answer["database_modified"], answer["database_warning"]) == (True, warning)
    clean = pair.ours.client.get(
        f"/sharing/origins/{pair.origin_id}/checkpoints/{pair.first}/unit",
        params={"family": "research_context", "id": "project"},
    ).json()
    assert (clean["database_modified"], clean["database_warning"]) == (False, None)


def test_a_preview_names_a_modified_base_and_applies_without_the_question(
    pair: Pair, clock: dict[str, int],
) -> None:
    """A Move Base preview reads the draft's base; where the base's database
    was changed, the preview names it in `modified_checkpoints` while its own
    `database_modified` stays the target's, and the apply asks nothing (review
    S2)."""
    moved = pair.ours.client.post(
        f"/sharing/origins/{pair.origin_id}/move-base/preview", json={"checkpoint": pair.first}
    ).json()
    assert apply(pair.ours, pair.origin_id, moved["preview_id"], operation="move-base")["ok"]
    node(pair.theirs, "X", "x theirs", pair.goal, update=True)
    second = push(pair.theirs, pair.origin_id)
    _modified(pair, pair.first, clock)

    previewed = pair.ours.client.post(
        f"/sharing/origins/{pair.origin_id}/move-base/preview", json={"checkpoint": second}
    ).json()

    assert previewed["ok"] is True, previewed
    assert (previewed["database_modified"], previewed["database_warning"]) == (False, None)
    assert previewed["modified_checkpoints"] == [
        {"checkpoint_id": pair.first, "warning": operations.database_warning(pair.first)}
    ]
    applied = apply(pair.ours, pair.origin_id, previewed["preview_id"], operation="move-base")
    assert applied["ok"] is True and applied["applied"] is True, applied


# --- Move Base ------------------------------------------------------------------


def test_a_move_base_preview_and_apply_adopt_the_target(pair: Pair) -> None:
    node(pair.theirs, "Z", "z", pair.goal)
    target = push(pair.theirs, pair.origin_id)

    previewed = pair.ours.client.post(
        f"/sharing/origins/{pair.origin_id}/move-base/preview", json={"checkpoint": target}
    ).json()

    assert previewed["ok"] is True, previewed
    assert previewed["operation"] == "move_base" and previewed["comparison"] is None
    assert previewed["base"] is None
    assert previewed["unresolved"] == []
    applied = apply(pair.ours, pair.origin_id, previewed["preview_id"], operation="move-base")
    assert applied["ok"] is True, applied
    assert applied["draft"]["base"]["checkpoint_id"] == target
    assert content(pair.ours, "Z") == "z"


# --- Push -------------------------------------------------------------------------


def test_a_push_preview_selects_the_scope_first_and_answers_the_attempt(
    tmp_path: Path,
) -> None:
    ws = workspace(tmp_path / "project")
    origin_id = create_origin(ws, tmp_path / "home", audience="personal")
    before = ws.revision("sharing_draft")

    previewed = ws.client.post(
        f"/sharing/origins/{origin_id}/push/preview",
        json={"collaborator_name": "Ada", "scope": ["user_notes"]},
    ).json()

    assert previewed["ok"] is True, previewed
    assert previewed["attempt_id"].startswith("push-")
    assert previewed["state"] == "previewed" and previewed["scope"] == ["user_notes"]
    assert previewed["manifest"]["scope"] == ["user_notes"]
    assert set(previewed["counts"]) == {"units", "files", "directories"}
    assert len(previewed["checkpoint_id"]) == 64
    assert ws.backend.sharing_draft(origin_id)["scope"] == ["user_notes"]
    assert ws.revision("sharing_draft") > before
    folder = tmp_path / "home"
    assert not any((folder / "checkpoints").iterdir())
    assert not any(path.is_file() for path in (folder / "objects").rglob("*"))
    assert ws.store.get_sharing_publish_attempt(previewed["attempt_id"])["state"] == "previewed"

    confirmed = ws.client.post(
        f"/sharing/origins/{origin_id}/push", json={"attempt_id": previewed["attempt_id"]}
    ).json()
    assert confirmed["ok"] is True, confirmed
    assert confirmed["draft"]["base"] == {
        "checkpoint_id": previewed["checkpoint_id"],
        "scope": ["user_notes"],
        "adopted_at": confirmed["draft"]["base"]["adopted_at"],
    }


def test_a_push_preview_counts_what_its_database_holds(tmp_path: Path) -> None:
    """The counts are what the published checkpoint holds, read back here
    through its materialization: each unit family's units, the settings
    families' among them, each file family's files, and each directory unit."""
    from openphysics.sharing.diff import comparable_checkpoint, state_payloads
    from openphysics.sharing.families import SHAPE_BY_FAMILY
    from openphysics.sharing.materialize import materialize

    ws = workspace(tmp_path / "project")
    origin_id = create_origin(ws, tmp_path / "home", audience="personal")
    g = goal(ws, "G")
    node(ws, "X", "x0", g)
    node(ws, "Y", "y0", g)
    (ws.store.paths.root / "write-up").mkdir(exist_ok=True)
    (ws.store.paths.root / "write-up" / "a.tex").write_text("A\n", encoding="utf-8")
    (ws.store.paths.root / "user-notes").mkdir(exist_ok=True)
    (ws.store.paths.root / "user-notes" / "n.md").write_text("n\n", encoding="utf-8")

    previewed = ws.client.post(
        f"/sharing/origins/{origin_id}/push/preview",
        json={"collaborator_name": "Ada", "scope": ["user_notes", "preferences"]},
    ).json()
    assert previewed["ok"] is True, previewed
    confirmed = ws.client.post(
        f"/sharing/origins/{origin_id}/push", json={"attempt_id": previewed["attempt_id"]}
    ).json()
    assert confirmed["ok"] is True, confirmed

    materialization = materialize(
        handle(tmp_path / "home"), previewed["checkpoint_id"], ws.store.paths
    )
    payloads = state_payloads(
        comparable_checkpoint(materialization, materialization.checkpoint.manifest.scope)
    )
    held = {
        shape: sum(
            len(units) for name, units in payloads.items() if SHAPE_BY_FAMILY[name] == shape
        )
        for shape in ("unit", "file", "directory")
    }
    assert held["unit"] > 2 and held["file"] == 2
    assert previewed["counts"] == {
        "units": held["unit"],
        "files": held["file"],
        "directories": held["directory"],
    }


def test_a_push_is_confirmed_across_an_agent_turn(pair: Pair) -> None:
    """The captured candidate is what a confirmed Push publishes; a turn and the
    edit it makes after the capture are later work (ruling R15)."""
    theirs = pair.theirs
    previewed = theirs.client.post(
        f"/sharing/origins/{pair.origin_id}/push/preview", json={"collaborator_name": "Ada"}
    ).json()
    theirs.store.mark_turn_running(session_id="main-1")
    node(theirs, "Z", "z", pair.goal)
    theirs.store.mark_turn_idle(session_id="main-1")

    confirmed = theirs.client.post(
        f"/sharing/origins/{pair.origin_id}/push", json={"attempt_id": previewed["attempt_id"]}
    ).json()

    assert confirmed["ok"] is True, confirmed
    assert confirmed["checkpoint_id"] == previewed["checkpoint_id"]
    assert confirmed["state"] == "recorded"
    assert confirmed["folder"] == str(pair.folder)
    assert confirmed["transport"] is None
    assert confirmed["draft"]["base"]["checkpoint_id"] == previewed["checkpoint_id"]
    nodes = {
        uid
        for (uid,) in database_rows(
            handle(pair.folder), confirmed["checkpoint_id"], "SELECT uid FROM nodes"
        )
    }
    assert uid(theirs, "X") in nodes and uid(theirs, "Z") not in nodes


def test_a_push_whose_scope_moved_is_refused_with_its_abandoned_attempt(
    tmp_path: Path,
) -> None:
    ws = workspace(tmp_path / "project")
    origin_id = create_origin(ws, tmp_path / "home", audience="personal")
    previewed = ws.client.post(
        f"/sharing/origins/{origin_id}/push/preview", json={"collaborator_name": "Ada"}
    ).json()
    moved = ws.client.post(f"/sharing/origins/{origin_id}/scope", json={"scope": ["user_notes"]})
    assert moved.json()["ok"] is True

    refused = ws.client.post(
        f"/sharing/origins/{origin_id}/push", json={"attempt_id": previewed["attempt_id"]}
    ).json()

    assert refused["ok"] is False
    assert refused["attempt"]["attempt_id"] == previewed["attempt_id"]
    assert refused["attempt"]["state"] == "abandoned"


def test_an_unreachable_folder_keeps_the_attempt_for_a_retry(pair: Pair, tmp_path: Path) -> None:
    theirs = pair.theirs
    previewed = theirs.client.post(
        f"/sharing/origins/{pair.origin_id}/push/preview", json={"collaborator_name": "Ada"}
    ).json()
    parked = tmp_path / "parked"
    pair.folder.rename(parked)

    refused = theirs.client.post(
        f"/sharing/origins/{pair.origin_id}/push", json={"attempt_id": previewed["attempt_id"]}
    ).json()

    assert refused["ok"] is False
    assert refused["attempt"]["state"] == "previewed"
    assert refused["attempt"]["detail"]
    parked.rename(pair.folder)
    retried = theirs.client.post(
        f"/sharing/origins/{pair.origin_id}/push", json={"attempt_id": previewed["attempt_id"]}
    ).json()
    assert retried["ok"] is True and retried["state"] == "recorded", retried


def _confirm(ws: Workspace, origin_id: str, attempt_id: str) -> dict[str, Any]:
    response = ws.client.post(f"/sharing/origins/{origin_id}/push", json={"attempt_id": attempt_id})
    assert response.status_code == 200, response.text
    return response.json()


def _previewed(ws: Workspace, origin_id: str) -> dict[str, Any]:
    previewed = ws.client.post(
        f"/sharing/origins/{origin_id}/push/preview", json={"collaborator_name": "Ada"}
    ).json()
    assert previewed["ok"] is True, previewed
    return previewed


@pytest.mark.parametrize(
    "failure",
    [OSError(errno.ENOSPC, "No space left on device"), sqlite3.OperationalError("database is locked")],
    ids=["a full disk", "a busy database"],
)
def test_a_push_whose_recording_fails_locally_answers_the_published_attempt(
    pair: Pair, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    """Step 5, the draft's local write, failing after the checkpoint is
    published: the route answers the refusal with the attempt `published`,
    saying the checkpoint is in the origin, the failure in the attempt's
    detail; a retry records it."""
    from openphysics.sharing import publish

    theirs = pair.theirs
    previewed = _previewed(theirs, pair.origin_id)
    with monkeypatch.context() as patch:

        def failing(*args: Any, **kwargs: Any) -> Any:
            raise failure

        patch.setattr(publish, "_record", failing)
        refused = _confirm(theirs, pair.origin_id, previewed["attempt_id"])

    checkpoint_id = previewed["checkpoint_id"]
    assert refused["ok"] is False
    assert refused["errors"] == [{"message": (
        f"Checkpoint {checkpoint_id[:12]} was pushed to the origin, but recording it in this "
        f"workspace failed: {failure}. Retry the Push to record it; until then this origin's "
        "draft takes no other change."
    )}]
    assert refused["attempt"] == {
        "attempt_id": previewed["attempt_id"],
        "checkpoint_id": checkpoint_id,
        "state": "published",
        "detail": f"this machine failed while the attempt was published: {failure}",
    }
    assert checkpoint_id in handle(pair.folder).list_checkpoint_ids()

    retried = _confirm(theirs, pair.origin_id, previewed["attempt_id"])
    assert retried["ok"] is True and retried["state"] == "recorded", retried


def test_a_push_that_fails_locally_before_it_publishes_answers_the_attempt_as_it_stood(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full disk at the confirmation leaves the attempt `previewed`, and a
    busy database at the write of `published` leaves it `objects_written`, its
    manifest in the origin: each answers that the Push did not finish, the
    attempt as it stood carrying the failure; a retry records the second."""
    from openphysics.sharing import publish

    theirs = pair.theirs
    previewed = _previewed(theirs, pair.origin_id)
    with monkeypatch.context() as patch:

        def full(*args: Any, **kwargs: Any) -> Any:
            raise OSError(errno.ENOSPC, "No space left on device")

        patch.setattr(publish, "_stage_durably", full)
        refused = _confirm(theirs, pair.origin_id, previewed["attempt_id"])
    assert refused["errors"] == [{"message": (
        "The Push did not finish: [Errno 28] No space left on device. The attempt is kept "
        "as it stands; a retry resumes it."
    )}]
    assert refused["attempt"]["state"] == "previewed"
    assert refused["attempt"]["detail"] == (
        "this machine failed while the attempt was previewed: [Errno 28] No space left on device"
    )

    store = theirs.backend.sharing._store
    real = store.set_sharing_publish_attempt_state
    refusals = {"left": 1}

    def busy(attempt_id: str, state: str, **kwargs: Any) -> None:
        if state == "published" and refusals["left"]:
            refusals["left"] -= 1
            raise sqlite3.OperationalError("database is locked")
        real(attempt_id, state, **kwargs)

    monkeypatch.setattr(store, "set_sharing_publish_attempt_state", busy)
    stood = _confirm(theirs, pair.origin_id, previewed["attempt_id"])
    assert stood["errors"] == [{"message": (
        "The Push did not finish: database is locked. The attempt is kept as it stands; a "
        "retry resumes it."
    )}]
    assert stood["attempt"]["state"] == "objects_written"
    assert stood["attempt"]["detail"] == (
        "this machine failed while the attempt was objects_written: database is locked"
    )
    assert previewed["checkpoint_id"] in handle(pair.folder).list_checkpoint_ids()

    retried = _confirm(theirs, pair.origin_id, previewed["attempt_id"])
    assert retried["ok"] is True and retried["state"] == "recorded", retried


def test_a_push_whose_attempt_cannot_be_read_back_answers_no_attempt(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.sharing import publish

    theirs = pair.theirs
    previewed = _previewed(theirs, pair.origin_id)
    store = theirs.backend.sharing._store
    real = store.get_sharing_publish_attempt
    failed = {"recording": False}

    def failing(*args: Any, **kwargs: Any) -> Any:
        failed["recording"] = True
        raise OSError(errno.EIO, "Input/output error")

    def read(attempt_id: str) -> Any:
        if failed["recording"]:
            raise sqlite3.OperationalError("disk I/O error")
        return real(attempt_id)

    with monkeypatch.context() as patch:
        patch.setattr(publish, "_record", failing)
        patch.setattr(store, "get_sharing_publish_attempt", read)
        refused = _confirm(theirs, pair.origin_id, previewed["attempt_id"])

    assert refused["ok"] is False
    assert refused["attempt"] is None
    assert refused["errors"] == [{"message": (
        "The Push did not finish: [Errno 5] Input/output error. The attempt is kept as it "
        "stands; a retry resumes it."
    )}]


def test_a_push_whose_detail_cannot_be_written_answers_the_attempt_as_it_reads(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Step 5 failing locally, and the write of the failure into the attempt's
    `detail` failing too: the route still answers the refusal, with the
    attempt as it reads, `published` and its detail unwritten."""
    from openphysics.sharing import publish

    theirs = pair.theirs
    previewed = _previewed(theirs, pair.origin_id)
    store = theirs.backend.sharing._store
    real = store.set_sharing_publish_attempt_state

    def recording(*args: Any, **kwargs: Any) -> Any:
        raise OSError(errno.ENOSPC, "No space left on device")

    def write(attempt_id: str, state: str, **kwargs: Any) -> None:
        if str(kwargs.get("detail") or "").startswith("this machine failed"):
            raise sqlite3.OperationalError("database is locked")
        real(attempt_id, state, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(publish, "_record", recording)
        patch.setattr(store, "set_sharing_publish_attempt_state", write)
        refused = _confirm(theirs, pair.origin_id, previewed["attempt_id"])

    checkpoint_id = previewed["checkpoint_id"]
    assert refused["ok"] is False
    assert refused["errors"] == [{"message": (
        f"Checkpoint {checkpoint_id[:12]} was pushed to the origin, but recording it in this "
        "workspace failed: [Errno 28] No space left on device. Retry the Push to record it; "
        "until then this origin's draft takes no other change."
    )}]
    assert refused["attempt"] == {
        "attempt_id": previewed["attempt_id"],
        "checkpoint_id": checkpoint_id,
        "state": "published",
        "detail": None,
    }


def test_a_push_whose_attempt_is_abandoned_when_it_fails_locally_says_to_preview_again(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Push of an attempt abandoned earlier that fails locally before it is
    refused — its own entry meeting a busy database — answers that the
    attempt is abandoned and the Push is to be previewed again, not that a
    retry resumes it."""
    import openphysics.sharing_surface as surface_module
    from openphysics.sharing.publish import abandon_attempt

    theirs = pair.theirs
    previewed = _previewed(theirs, pair.origin_id)
    abandon_attempt(theirs.store, previewed["attempt_id"])

    def busy(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(surface_module, "publish_attempt", busy)
        refused = _confirm(theirs, pair.origin_id, previewed["attempt_id"])

    assert refused["ok"] is False
    assert refused["errors"] == [{"message": (
        "The Push did not finish: database is locked. The attempt is abandoned; preview the "
        "Push again."
    )}]
    assert refused["attempt"]["state"] == "abandoned"
    assert refused["attempt"]["detail"] == (
        "this machine failed while the attempt was abandoned: database is locked"
    )


def test_an_abandonment_that_fails_locally_leaves_the_attempt_for_the_next_push(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An abandonment records `abandoned` once the attempt's copies are
    removed from its origin: the removal meeting a busy database, once its
    staged copy of an object was found torn, leaves the attempt `prepared`
    with the answer of an attempt kept. With the cause gone the next Push
    abandons it, says to preview the Push again, and leaves no copy of the
    attempt in the origin."""
    from openphysics.sharing import publish

    theirs = pair.theirs
    added = theirs.backend.paths.root / "write-up" / "added.tex"
    added.parent.mkdir(parents=True, exist_ok=True)
    added.write_text("a file the origin does not hold yet\n")
    previewed = _previewed(theirs, pair.origin_id)
    attempt_id = previewed["attempt_id"]
    real_stage = publish._stage_durably

    def torn_after_confirmation(paths: Any, origin: Any, attempt: Any, progress: Any) -> Any:
        damaged = real_stage(paths, origin, attempt, progress)
        staging = publish._staging_directory(paths, attempt.attempt_id) / "objects"
        for staged in staging.rglob("*"):
            if staged.is_file():
                staged.write_bytes(b"torn")
        return damaged

    def busy(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(publish, "_stage_durably", torn_after_confirmation)
        patch.setattr(publish, "_remove_temporaries", busy)
        kept = _confirm(theirs, pair.origin_id, attempt_id)

    assert kept["ok"] is False
    assert kept["errors"] == [{"message": (
        "The Push did not finish: database is locked. The attempt is kept as it stands; a "
        "retry resumes it."
    )}]
    assert kept["attempt"]["state"] == "prepared"
    origin = bookkeeping.open_origin(theirs.store, pair.origin_id)
    copy = (
        origin.checkpoint_path(previewed["checkpoint_id"]).parent
        / f".checkpoint.json.{attempt_id}.tmp"
    )
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(b"left by a stopped run")

    refused = _confirm(theirs, pair.origin_id, attempt_id)

    assert refused["ok"] is False
    [error] = refused["errors"]
    assert error["message"].endswith("The attempt is abandoned; preview the Push again.")
    assert refused["attempt"]["state"] == "abandoned"
    assert not [path for path in origin.root.rglob("*.tmp") if attempt_id in path.name]


def test_a_push_attempt_of_another_origin_is_refused(pair: Pair, tmp_path: Path) -> None:
    other = create_origin(pair.theirs, tmp_path / "other")
    previewed = pair.theirs.client.post(
        f"/sharing/origins/{other}/push/preview", json={"collaborator_name": "Ada"}
    ).json()

    refused = pair.theirs.client.post(
        f"/sharing/origins/{pair.origin_id}/push", json={"attempt_id": previewed["attempt_id"]}
    ).json()

    assert refused["ok"] is False
    assert pair.theirs.store.get_sharing_publish_attempt(previewed["attempt_id"])["state"] == (
        "previewed"
    )


def test_a_push_attempt_id_with_a_lone_surrogate_is_refused_at_decoding(pair: Pair) -> None:
    previewed = pair.theirs.client.post(
        f"/sharing/origins/{pair.origin_id}/push/preview", json={"collaborator_name": "Ada"}
    ).json()
    attempt_id = previewed["attempt_id"]
    attempt_before = pair.theirs.store.get_sharing_publish_attempt(attempt_id)
    before = pair.theirs.store.list_sharing_publish_attempts(origin_id=pair.origin_id)

    response = pair.theirs.client.post(
        f"/sharing/origins/{pair.origin_id}/push",
        content=b'{"attempt_id": "\\ud800"}',
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 400, response.text
    assert response.json() == {"detail": "Text must be valid Unicode."}
    assert pair.theirs.store.get_sharing_publish_attempt(attempt_id) == attempt_before
    assert pair.theirs.store.list_sharing_publish_attempts(origin_id=pair.origin_id) == before


def test_a_choice_id_or_answer_that_is_not_text_is_a_malformed_body(pair: Pair) -> None:
    """A label choice takes any text, so its answer reaches the plan unless the
    route refuses what no encoder can write."""
    goal_ours = goal(pair.ours, "H")
    node(pair.ours, "L", "ours", goal_ours)
    node(pair.theirs, "L", "theirs", pair.goal)
    checkpoint = push(pair.theirs, pair.origin_id)
    previewed = pull_preview(pair.ours, pair.origin_id, checkpoint)
    label = next(choice for choice in previewed["choices"] if choice["kind"] == "label")
    route = f"/sharing/origins/{pair.origin_id}/pull"

    for choices in (
        '{"%s": "\\ud800"}' % label["choice_id"],
        '{"\\ud800": "workspace"}',
    ):
        raw = '{"preview_id": "%s", "choices": %s}' % (previewed["preview_id"], choices)
        response = pair.ours.client.post(
            route, content=raw.encode(), headers={"content-type": "application/json"}
        )
        assert response.status_code == 400, response.text

    assert content(pair.ours, "L") == "ours"
    assert apply(pair.ours, pair.origin_id, previewed["preview_id"])["ok"] is True


@pytest.mark.parametrize("origin_id", ["origin-0000000000000000", "anything"])
def test_an_operation_naming_no_attached_origin_keeps_no_lock_for_it(
    pair: Pair, origin_id: str
) -> None:
    """The daemon keeps an operation lock per origin it has run an operation
    of, and one per origin id a request named would grow without bound."""
    base = f"/sharing/origins/{origin_id}"
    for path, body in (
        (f"{base}/detach", None),
        (f"{base}/scope", {"scope": []}),
        (f"{base}/checkpoints/{pair.first}/note", {"collaborator_name": "Ada", "label": "x"}),
        (f"{base}/pull", {"preview_id": "prev-0000000000000000", "choices": {}}),
        (f"{base}/move-base", {"preview_id": "prev-0000000000000000", "choices": {}}),
        (f"{base}/push/preview", {"collaborator_name": "Ada"}),
        (f"{base}/push", {"attempt_id": "push-0000000000000000"}),
    ):
        assert pair.ours.client.post(path, json=body).json()["ok"] is False, path

    assert origin_id not in pair.ours.backend.sharing._operation_locks


def test_a_detach_waits_behind_a_push_the_daemon_is_running(pair: Pair) -> None:
    """Under R24 a detach is never fenced, so the daemon serializes it: one that
    arrives while a Push of the origin is between its steps 3 and 4 lands after
    the Push has recorded its checkpoint."""
    theirs = pair.theirs
    previewed = theirs.client.post(
        f"/sharing/origins/{pair.origin_id}/push/preview", json={"collaborator_name": "Ada"}
    ).json()
    handle = bookkeeping.open_origin(theirs.store, pair.origin_id)
    entered, release = threading.Event(), threading.Event()
    write_checkpoint = handle.write_checkpoint

    def held(manifest: Any, **kwargs: Any) -> str:
        entered.set()
        assert release.wait(10)
        return write_checkpoint(manifest, **kwargs)

    handle.write_checkpoint = held  # type: ignore[method-assign]
    answers: dict[str, Any] = {}

    def run(key: str, path: str, body: dict[str, Any] | None) -> None:
        answers[key] = theirs.client.post(path, json=body).json()

    pushing = threading.Thread(
        target=run,
        args=("push", f"/sharing/origins/{pair.origin_id}/push", {"attempt_id": previewed["attempt_id"]}),
    )
    pushing.start()
    assert entered.wait(10)
    detaching = threading.Thread(
        target=run, args=("detach", f"/sharing/origins/{pair.origin_id}/detach", None)
    )
    detaching.start()
    time.sleep(0.3)
    try:
        assert detaching.is_alive()
        assert theirs.store.get_sharing_origin(pair.origin_id) is not None
    finally:
        release.set()
        pushing.join(10)
        detaching.join(10)
        handle.write_checkpoint = write_checkpoint  # type: ignore[method-assign]

    assert answers["push"]["ok"] is True and answers["push"]["state"] == "recorded", answers
    assert answers["detach"]["ok"] is True and answers["detach"]["warnings"] == []
    assert previewed["checkpoint_id"] in {
        path.stem for path in (pair.folder / "checkpoints").iterdir()
    }


# --- restore ------------------------------------------------------------------


def test_the_restore_route_restores_a_fresh_workspace(tmp_path: Path) -> None:
    home = workspace(tmp_path / "home")
    folder = tmp_path / "personal"
    origin_id = create_origin(home, folder, audience="personal")
    group_id = create_origin(home, tmp_path / "group-folder")
    g = goal(home, "G")
    node(home, "X", "x0", g)
    checkpoint = push(home, origin_id)
    fresh = workspace(tmp_path / "fresh")

    restored = fresh.client.post(
        "/sharing/restore-workspace", json={"folder": str(folder), "checkpoint": checkpoint}
    ).json()

    assert restored["ok"] is True, restored
    assert restored["origin"]["origin_id"] == origin_id
    assert restored["origin"]["folder"] == str(folder)
    assert restored["draft"]["base"]["checkpoint_id"] == checkpoint
    assert [draft["origin_id"] for draft in restored["restored"]] == [group_id]
    assert restored["warnings"] == []
    assert sorted(row["origin_id"] for row in fresh.backend.sharing_origins()) == sorted(
        [origin_id, group_id]
    )
    assert {row["origin_id"]: row["folder"] for row in fresh.backend.sharing_origins()}[
        group_id
    ] is None
    assert content(fresh, "X") == "x0"


def test_a_committed_restore_missing_a_placement_answers_with_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = workspace(tmp_path / "home")
    folder = tmp_path / "personal"
    origin_id = create_origin(home, folder, audience="personal")
    for name in ("one", "two"):
        target = home.backend.paths.root / "write-up" / f"{name}.tex"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(name, encoding="utf-8")
    checkpoint = push(home, origin_id)
    fresh = workspace(tmp_path / "fresh")
    _blocked_after_commit(monkeypatch, fresh.backend.paths.root / "write-up" / "two.tex")

    restored = fresh.client.post(
        "/sharing/restore-workspace", json={"folder": str(folder), "checkpoint": checkpoint}
    ).json()

    assert restored["ok"] is True, restored
    (warning,) = restored["warnings"]
    assert "write-up/two.tex" in warning["message"]
    assert restored["draft"]["base"]["checkpoint_id"] == checkpoint
    assert (fresh.backend.paths.root / "write-up" / "one.tex").read_text() == "one"


def test_a_restore_a_retry_can_finish_is_refused_as_committed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.store import _internal as store_internal

    monkeypatch.setattr(store_internal, "_INSTALL_WAIT_SECONDS", 1.0)
    home = workspace(tmp_path / "home")
    folder = tmp_path / "personal"
    origin_id = create_origin(home, folder, audience="personal")
    _write_up(home, "one")
    checkpoint = push(home, origin_id)
    fresh = workspace(tmp_path / "fresh")
    _full_disk(monkeypatch)

    refused = fresh.client.post(
        "/sharing/restore-workspace", json={"folder": str(folder), "checkpoint": checkpoint}
    ).json()

    assert refused["ok"] is False, refused
    (error,) = refused["errors"]
    assert "committed" in error["message"] and os.strerror(errno.ENOSPC) in error["message"]
    marker = fresh.store.get_sharing_install_state()
    assert (marker["operation"], marker["phase"]) == ("restore", "finishing")


def test_a_restore_installed_before_its_read_back_failed_says_it_was_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The restore reads its drafts back after its install has finished; a
    failure there, even SQLite's, never answers that nothing was installed."""
    import sqlite3

    from openphysics.sharing import operations

    home = workspace(tmp_path / "home")
    folder = tmp_path / "personal"
    origin_id = create_origin(home, folder, audience="personal")
    _write_up(home, "one")
    checkpoint = push(home, origin_id)
    fresh = workspace(tmp_path / "fresh")
    installed = {"done": False, "raised": False}
    install = operations.install
    read_draft = bookkeeping.read_draft

    def recorded(*args: Any, **kwargs: Any) -> None:
        install(*args, **kwargs)
        installed["done"] = True

    def fails_once_installed(store: Any, *args: Any, **kwargs: Any) -> Any:
        if installed["done"] and not installed["raised"]:
            installed["raised"] = True
            raise sqlite3.OperationalError("unable to open database file")
        return read_draft(store, *args, **kwargs)

    monkeypatch.setattr(operations, "install", recorded)
    monkeypatch.setattr(bookkeeping, "read_draft", fails_once_installed)

    refused = fresh.client.post(
        "/sharing/restore-workspace", json={"folder": str(folder), "checkpoint": checkpoint}
    ).json()

    assert installed["raised"] and refused["ok"] is False, refused
    (error,) = refused["errors"]
    assert "installed nothing" not in error["message"]
    assert "installed" in error["message"] and "unable to open database file" in error["message"]
    assert fresh.store.get_sharing_install_state() is None
    assert (fresh.backend.paths.root / "write-up" / "one.tex").read_text() == "one"


def test_the_restore_route_refuses_a_workspace_holding_research_state(
    tmp_path: Path,
) -> None:
    home = workspace(tmp_path / "home")
    folder = tmp_path / "personal"
    origin_id = create_origin(home, folder, audience="personal")
    checkpoint = push(home, origin_id)
    busy = workspace(tmp_path / "busy")
    goal(busy, "Mine")

    refused = busy.client.post(
        "/sharing/restore-workspace", json={"folder": str(folder), "checkpoint": checkpoint}
    ).json()

    assert refused["ok"] is False and "research state" in refused["errors"][0]["message"]
    assert busy.backend.sharing_origins() == []


# --- Diff ---------------------------------------------------------------------


def test_the_diff_route_compares_a_checkpoint_with_the_workspace(pair: Pair) -> None:
    ours = pair.ours
    node(ours, "X", "x edited", pair.goal, update=True)
    z = node(ours, "Z", "z", pair.goal)
    left = f"{pair.origin_id}:{pair.first}"

    answer = ours.client.get("/sharing/diff", params={"left": left, "right": "workspace"})

    assert answer.status_code == 200, answer.text
    diff = answer.json()
    assert (diff["left"], diff["right"]) == (left, "workspace")
    nodes = diff["families"]["node"]
    assert nodes["coverage"] == "compared"
    assert nodes["added"] == [{"family": "node", "id": z, "name": "Z"}]
    assert nodes["removed"] == []
    (changed,) = nodes["changed"]
    assert (changed["family"], changed["id"]) == ("node", uid(ours, "X"))
    assert "content" in changed["fields"]
    assert diff["families"]["user_note_file"]["coverage"] == "omitted_left"
    assert diff["families"]["workspace_bookkeeping"]["coverage"] == "omitted_both"
    assert (diff["database_modified"], diff["database_warning"]) == (False, None)


def test_the_diff_route_refuses_what_it_cannot_compare(pair: Pair) -> None:
    ours = pair.ours
    assert ours.client.get("/sharing/diff", params={"left": "workspace"}).status_code == 400
    for right in ("elsewhere", f"{pair.origin_id}:nothex", f"origin-0000000000000000:{pair.first}"):
        response = ours.client.get("/sharing/diff", params={"left": "workspace", "right": right})
        assert response.status_code == 400, (right, response.text)


@pytest.mark.parametrize("operation", ["pull", "move-base"])
def test_resolve_answers_shows_selected_result_without_installing(pair: Pair, operation: str) -> None:
    checkpoint, previewed = _diverged(pair)
    if operation == "move-base":
        previewed = pair.ours.client.post(
            f"/sharing/origins/{pair.origin_id}/move-base/preview", json={"checkpoint": checkpoint}
        ).json()
    choices = {choice["choice_id"]: "workspace" for choice in previewed["choices"] if "workspace" in choice["options"]}
    revisions = pair.ours.store.get_revision_snapshot()
    before_draft = pair.ours.backend.sharing.draft(pair.origin_id)
    resolved = pair.ours.client.post(
        f"/sharing/origins/{pair.origin_id}/{operation}/resolve",
        json={"preview_id": previewed["preview_id"], "choices": choices},
    ).json()
    assert resolved["ok"] is True and not resolved["unresolved"], resolved
    assert resolved["preview_id"] != previewed["preview_id"]
    assert all(c["selected"] == choices[c["choice_id"]] for c in resolved["choices"] if c["choice_id"] in choices)
    defaults = {c["choice_id"]: c["default"] for c in previewed["choices"]}
    assert all(c["default"] == defaults[c["choice_id"]] for c in resolved["choices"] if c["choice_id"] in defaults)
    assert pair.ours.store.get_revision_snapshot() == revisions
    assert pair.ours.backend.sharing.draft(pair.origin_id) == before_draft
    assert (content(pair.ours, "X"), content(pair.ours, "Y")) == ("x ours", "y ours")
    assert apply(pair.ours, pair.origin_id, previewed["preview_id"], operation=operation)["ok"] is False
    assert apply(pair.ours, pair.origin_id, resolved["preview_id"], operation=operation)["ok"] is True


@pytest.mark.parametrize("operation", ["pull", "move-base"])
def test_a_discarded_preview_is_released(pair: Pair, operation: str) -> None:
    """A preview the panel sets aside is dropped from the daemon's memory at once,
    its plan's basis with it, rather than held until sixteen newer ones push it
    out (sweep surface-004)."""
    checkpoint, previewed = _diverged(pair)
    if operation == "move-base":
        previewed = pair.ours.client.post(
            f"/sharing/origins/{pair.origin_id}/move-base/preview", json={"checkpoint": checkpoint}
        ).json()
    preview_id = previewed["preview_id"]
    held = pair.ours.backend.sharing._previews
    basis = weakref.ref(held[preview_id].plan.basis)
    route = f"/sharing/origins/{pair.origin_id}/{operation}/discard"

    discarded = pair.ours.client.post(route, json={"preview_id": preview_id}).json()

    assert discarded == {
        "ok": True, "origin_id": pair.origin_id, "preview_id": preview_id, "discarded": True,
    }
    assert preview_id not in held
    gc.collect()
    assert basis() is None
    again = pair.ours.client.post(route, json={"preview_id": preview_id}).json()
    assert again["ok"] is True and again["discarded"] is False
    refused = apply(pair.ours, pair.origin_id, preview_id, operation=operation)
    assert refused["ok"] is False and "Unknown preview id" in refused["errors"][0]["message"]


def test_a_preview_is_discarded_only_through_its_own_route(pair: Pair) -> None:
    _, previewed = _diverged(pair)
    preview_id = previewed["preview_id"]

    refused = pair.ours.client.post(
        f"/sharing/origins/{pair.origin_id}/move-base/discard", json={"preview_id": preview_id}
    ).json()
    malformed = pair.ours.client.post(f"/sharing/origins/{pair.origin_id}/pull/discard", json={})

    assert refused["ok"] is False and "prepared as a Pull" in refused["errors"][0]["message"]
    assert malformed.status_code == 400
    assert preview_id in pair.ours.backend.sharing._previews


@pytest.mark.parametrize("operation", ["pull", "move-base"])
def test_resolve_meets_the_publication_fence_and_keeps_the_held_preview(
    pair: Pair, operation: str
) -> None:
    checkpoint, previewed = _diverged(pair)
    if operation == "move-base":
        previewed = pair.ours.client.post(
            f"/sharing/origins/{pair.origin_id}/move-base/preview",
            json={"checkpoint": checkpoint},
        ).json()
    set_attempt(pair.ours, pair.origin_id, "prepared")
    refused = pair.ours.client.post(
        f"/sharing/origins/{pair.origin_id}/{operation}/resolve",
        json={"preview_id": previewed["preview_id"], "choices": {}},
    ).json()
    assert refused["ok"] is False
    assert "is prepared" in refused["errors"][0]["message"]
    inspection = pair.ours.client.get(
        f"/sharing/origins/{pair.origin_id}/{operation}/choice",
        params={"preview_id": previewed["preview_id"], "choice_id": previewed["choices"][0]["choice_id"]},
    )
    assert inspection.status_code == 200, inspection.text
    assert inspection.json()["preview_id"] == previewed["preview_id"]


def test_resolve_removal_changes_the_plan_and_can_reopen_an_answer(pair: Pair) -> None:
    pair.theirs.store.delete_node(label="X", actor="human")
    checkpoint = push(pair.theirs, pair.origin_id)
    previewed = pull_preview(pair.ours, pair.origin_id, checkpoint)
    choice_id = next(c["choice_id"] for c in previewed["choices"] if c["kind"] == "removal")
    revisions = pair.ours.store.get_revision_snapshot()
    resolved = pair.ours.client.post(
        f"/sharing/origins/{pair.origin_id}/pull/resolve",
        json={"preview_id": previewed["preview_id"], "choices": {choice_id: "deleted"}},
    ).json()
    assert resolved["ok"] is True, resolved
    assert resolved["plan"]["removals"][0]["decision"] == "deleted"
    assert {"family": "node", "id": uid(pair.ours, "X"), "name": "X"} in resolved["plan"]["deletions"]
    assert content(pair.ours, "X") == "x0"
    assert pair.ours.store.get_revision_snapshot() == revisions
    reopened = pair.ours.client.post(
        f"/sharing/origins/{pair.origin_id}/pull/resolve",
        json={"preview_id": resolved["preview_id"], "choices": {}},
    ).json()
    assert reopened["ok"] is True and choice_id in reopened["unresolved"]
    assert reopened["plan"]["deletions"] == []


def test_resolve_keeps_minted_identities_and_refreshes_changed_choice_inputs(pair: Pair) -> None:
    _, preview = _diverged(pair)
    choice = f"unit:node:{uid(pair.ours, 'X')}"
    url = f"/sharing/origins/{pair.origin_id}/pull/resolve"
    def resolve(previous: dict[str, Any], answers: dict[str, str]) -> dict[str, Any]:
        result = pair.ours.client.post(url, json={"preview_id": previous["preview_id"], "choices": answers}).json()
        assert result["ok"] is True, result
        return result
    first = resolve(preview, {choice: "keep_both"})
    assert next(c for c in first["choices"] if c["choice_id"] == choice)["labels"] == ["X"]
    withdrawn = resolve(first, {})
    assert withdrawn["plan"]["substitutions"] == []
    repeated = resolve(withdrawn, {choice: "keep_both"})
    assert repeated["plan"]["substitutions"] == first["plan"]["substitutions"]
    node(pair.ours, "X", "x changed after preview", pair.goal, update=True)
    refreshed = resolve(repeated, {choice: "keep_both"})
    assert choice in refreshed["unresolved"]
    assert choice not in refreshed["answers"]
    assert refreshed["notice"] == operations.MOVED_NOTICE
    assert content(pair.ours, "X") == "x changed after preview"


def test_contents_and_workspace_inspection_are_read_only(pair: Pair) -> None:
    write_up = pair.theirs.backend.paths.root / "write-up"
    write_up.mkdir(exist_ok=True)
    (write_up / "notes.tex").write_text("notes")
    checkpoint, _ = _diverged(pair)
    revisions = pair.ours.store.get_revision_snapshot()
    catalog = pair.ours.client.get(f"/sharing/origins/{pair.origin_id}/checkpoints/{checkpoint}/contents")
    assert catalog.status_code == 200, catalog.text
    rows = catalog.json()["units"]
    notes = next(row for row in rows if row["family"] == "research_file")
    assert (notes["shape"], notes["name"], notes["related"]) == ("file", "write-up/notes.tex", [])
    x = next(row for row in rows if row["family"] == "node" and row["name"] == "X")
    params = {"family": "node", "id": x["id"]}
    incoming = pair.ours.client.get(f"/sharing/origins/{pair.origin_id}/checkpoints/{checkpoint}/unit", params=params)
    current = pair.ours.client.get("/sharing/workspace/unit", params=params)
    assert incoming.json()["content"]["content"] == "x theirs"
    assert current.json()["content"]["content"] == "x ours"
    assert pair.ours.store.get_revision_snapshot() == revisions


def test_confirmed_push_attempts_are_available_to_a_new_panel(pair: Pair) -> None:
    previewed = pair.ours.client.post(f"/sharing/origins/{pair.origin_id}/push/preview", json={"collaborator_name": "Ada"}).json()
    attempt_id = previewed["attempt_id"]
    assert pair.ours.client.get(f"/sharing/origins/{pair.origin_id}/push-attempts").json() == []
    pair.ours.store.set_sharing_publish_attempt_state(attempt_id, "prepared")
    rows = pair.ours.client.get(f"/sharing/origins/{pair.origin_id}/push-attempts").json()
    assert [row["attempt_id"] for row in rows] == [attempt_id]
    assert rows[0]["state"] == "prepared"


def test_choice_inspection_reads_the_held_scientific_alternatives(pair: Pair) -> None:
    checkpoint, preview = _diverged(pair)
    choice_id = f"unit:node:{uid(pair.ours, 'X')}"
    revision = pair.ours.store.get_revision_snapshot()
    read = pair.ours.client.get(f"/sharing/origins/{pair.origin_id}/pull/choice", params={"preview_id": preview["preview_id"], "choice_id": choice_id})
    assert read.status_code == 200, read.text
    sides = {side["side"]: side["content"]["content"] for side in read.json()["sides"]}
    assert sides == {"workspace": "x ours", f"{pair.origin_id}:{checkpoint}": "x theirs"}
    node(pair.ours, "X", "x later", pair.goal, update=True)
    read_again = pair.ours.client.get(f"/sharing/origins/{pair.origin_id}/pull/choice", params={"preview_id": preview["preview_id"], "choice_id": choice_id}).json()
    assert read_again["sides"][0]["content"]["content"] == "x ours", "inspection names the held preview, not a later workspace"


def test_rebinding_validates_the_expected_origin_before_changing_any_binding(pair: Pair, tmp_path: Path) -> None:
    wrong_folder = tmp_path / "wrong"
    create_origin(pair.theirs, wrong_folder)
    before = pair.ours.backend.sharing.origins()
    refused = pair.ours.client.post(f"/sharing/origins/{pair.origin_id}/rebind", json={"folder": str(wrong_folder)}).json()
    assert refused["ok"] is False
    assert pair.ours.backend.sharing.origins() == before
    draft = pair.ours.backend.sharing.draft(pair.origin_id)
    moved = tmp_path / "moved"
    pair.folder.rename(moved)
    answer = pair.ours.client.post(f"/sharing/origins/{pair.origin_id}/rebind", json={"folder": str(moved)}).json()
    assert answer["ok"] is True
    assert answer["origin"]["folder"] == str(moved)
    assert pair.ours.backend.sharing.draft(pair.origin_id) == draft
