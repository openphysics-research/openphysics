"""The progress route over the sharing operations (ruling R42).

`GET /sharing/origins/{origin_id}/progress` answers the snapshot of the
operation of that origin the daemon is running, read without a lock and outside
the logged dispatch (`daemon-api-contract.md` §Sharing, `sharing.md`
§Progress). Each operation route runs under the origin it reports for, carries
the `client_request_id` its request gave, and leaves no outcome behind.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from openphysics import sharing_surface as surface_module
from openphysics.sharing import bookkeeping, operations
from openphysics.sharing.install import commit_install, stage_install
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.publish import prepare_push, publish_attempt
from openphysics.errors import PublicationUnverifiedError
from openphysics.store import ensure_project

from sharing_fixtures import Workspace, create_origin, workspace

NODE_FIELDS: dict[str, Any] = {
    "description": "a statement",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
    "actor": "human",
}

REQUEST_ID = "req-0f1e2d3c"


def _fill(ws: Workspace) -> str:
    """A Goal with two nodes and a research file; the Goal's id."""
    g = ws.store.target_create(label="G", deliverables=["a result"], actor="human")["id"]
    for label, content in (("X", "x0"), ("Y", "y0")):
        ws.store.store_node(label=label, content=content, target=g, dependencies=[], **NODE_FIELDS)
    path = ws.backend.paths.root / "write-up" / "intro.tex"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\\section{Intro}", encoding="utf-8")
    return g


def _push(ws: Workspace, origin_id: str) -> str:
    previewed = ws.client.post(
        f"/sharing/origins/{origin_id}/push/preview", json={"collaborator_name": "Ada"}
    ).json()
    confirmed = ws.client.post(
        f"/sharing/origins/{origin_id}/push", json={"attempt_id": previewed["attempt_id"]}
    ).json()
    assert confirmed["ok"] is True, confirmed
    return str(confirmed["checkpoint_id"])


def _progress(ws: Workspace, origin_id: str) -> dict[str, Any]:
    response = ws.client.get(f"/sharing/origins/{origin_id}/progress")
    assert response.status_code == 200, response.text
    return response.json()


class _Spy:
    """The progress an operation reports through, reading the route's snapshot
    of the origin after each report, as a poll landing then would."""

    def __init__(self, progress: Any, read: Callable[[], dict[str, Any]], seen: list) -> None:
        self._progress, self._read, self._seen = progress, read, seen

    def stage(self, name: str, **counter: Any) -> None:
        self._progress.stage(name, **counter)
        self._seen.append(self._read())


def _spy_on(
    monkeypatch: pytest.MonkeyPatch,
    module: Any,
    name: str,
    read: Callable[[], dict[str, Any]],
    seen: list,
) -> None:
    original = getattr(module, name)

    def spied(*args: Any, progress: Any, **kwargs: Any) -> Any:
        return original(*args, progress=_Spy(progress, read, seen), **kwargs)

    monkeypatch.setattr(module, name, spied)


def _stages(seen: list[dict[str, Any]]) -> list[str]:
    entered: list[str] = []
    for snapshot in seen:
        if not entered or entered[-1] != snapshot["stage"]:
            entered.append(snapshot["stage"])
    return entered


@pytest.fixture()
def shared(tmp_path: Path) -> tuple[Workspace, Workspace, str, Path, str]:
    """`theirs` published one checkpoint into the origin `ours` attached."""
    theirs = workspace(tmp_path / "theirs")
    folder = tmp_path / "group"
    origin_id = create_origin(theirs, folder)
    _fill(theirs)
    first = _push(theirs, origin_id)
    ours = workspace(tmp_path / "ours")
    attached = ours.client.post("/sharing/origins/attach", json={"folder": str(folder)}).json()
    assert attached["ok"] is True, attached
    return theirs, ours, origin_id, folder, first


# --- the route itself ---------------------------------------------------------


def test_the_route_answers_inactive_between_operations(tmp_path: Path) -> None:
    ws = workspace(tmp_path / "ws")
    unknown = "origin-0000000000000000"

    # Before this process has run any sharing call, no surface exists; the poll
    # builds none.
    assert _progress(ws, unknown) == {"active": False}
    assert ws.backend._sharing is None

    origin_id = create_origin(ws, tmp_path / "group")
    _fill(ws)
    _push(ws, origin_id)

    assert _progress(ws, origin_id) == {"active": False}
    assert _progress(ws, unknown) == {"active": False}


def test_the_route_is_read_outside_the_logged_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = workspace(tmp_path / "ws")
    origin_id = create_origin(ws, tmp_path / "group")
    dispatched: list[str] = []
    daemon_call = ws.backend.daemon_call

    def recorded(method_name: str, *args: Any, **kwargs: Any) -> Any:
        dispatched.append(method_name)
        return daemon_call(method_name, *args, **kwargs)

    monkeypatch.setattr(ws.backend, "daemon_call", recorded)

    _progress(ws, origin_id)
    ws.client.get(f"/sharing/origins/{origin_id}/draft")

    assert dispatched == ["sharing_draft"]


def test_a_push_mid_flight_is_seen_through_the_route_and_leaves_no_outcome(
    tmp_path: Path,
) -> None:
    ws = workspace(tmp_path / "ws")
    origin_id = create_origin(ws, tmp_path / "group")
    _fill(ws)
    previewed = ws.client.post(
        f"/sharing/origins/{origin_id}/push/preview", json={"collaborator_name": "Ada"}
    ).json()
    handle = bookkeeping.open_origin(ws.store, origin_id)
    entered, release = threading.Event(), threading.Event()
    write_checkpoint = handle.write_checkpoint

    def held(manifest: Any, **kwargs: Any) -> str:
        entered.set()
        assert release.wait(10)
        return write_checkpoint(manifest, **kwargs)

    handle.write_checkpoint = held  # type: ignore[method-assign]
    answers: dict[str, Any] = {}
    pushing = threading.Thread(
        target=lambda: answers.update(
            ws.client.post(
                f"/sharing/origins/{origin_id}/push",
                json={"attempt_id": previewed["attempt_id"], "client_request_id": REQUEST_ID},
            ).json()
        )
    )
    pushing.start()
    try:
        assert entered.wait(10)
        during = _progress(ws, origin_id)
    finally:
        release.set()
        pushing.join(10)
        handle.write_checkpoint = write_checkpoint  # type: ignore[method-assign]

    assert during == {
        "active": True,
        "operation": "push",
        "stage": "writing_checkpoint",
        "client_request_id": REQUEST_ID,
    }
    assert answers["ok"] is True and answers["state"] == "recorded", answers
    assert _progress(ws, origin_id) == {"active": False}


def test_a_request_id_must_be_a_string_and_a_blank_one_names_nothing(
    shared: tuple[Workspace, Workspace, str, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, ours, origin_id, _, first = shared
    refused = ours.client.post(
        f"/sharing/origins/{origin_id}/pull/preview",
        json={"checkpoint": first, "client_request_id": 7},
    )
    assert refused.status_code == 400

    seen: list[dict[str, Any]] = []
    _spy_on(monkeypatch, operations, "preview_pull", lambda: ours.backend.sharing_progress(origin_id), seen)
    answer = ours.client.post(
        f"/sharing/origins/{origin_id}/pull/preview",
        json={"checkpoint": first, "client_request_id": "  "},
    ).json()

    assert answer["ok"] is True, answer
    assert seen and all("client_request_id" not in snapshot for snapshot in seen)


@pytest.mark.parametrize(
    ("route", "body"),
    [
        ("pull/preview", {"checkpoint": "a" * 64}),
        ("pull", {"preview_id": "prev-0000000000000000", "choices": {}}),
        ("move-base/preview", {"checkpoint": "a" * 64}),
        ("move-base", {"preview_id": "prev-0000000000000000", "choices": {}}),
        ("push/preview", {"collaborator_name": "Ada"}),
        ("push", {"attempt_id": "push-0000000000000000"}),
        ("/sharing/restore-workspace", {"folder": "/nowhere", "checkpoint": "a" * 64}),
    ],
)
def test_a_request_id_that_is_not_text_is_a_malformed_body(
    shared: tuple[Workspace, Workspace, str, Path, str], route: str, body: dict[str, Any]
) -> None:
    """The snapshot echoes the id, and what no encoder can write would make
    every poll of the origin fail while the operation runs."""
    _, ours, origin_id, _, _ = shared
    path = route if route.startswith("/") else f"/sharing/origins/{origin_id}/{route}"
    raw = json.dumps({**body, "client_request_id": "\ud800"}).encode()

    response = ours.client.post(path, content=raw, headers={"content-type": "application/json"})

    assert response.status_code == 400, response.text
    assert _progress(ours, origin_id) == {"active": False}


# --- each operation route, as its snapshots read --------------------------------


def test_every_operation_reports_under_its_name_with_the_request_id(
    shared: tuple[Workspace, Workspace, str, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    theirs, ours, origin_id, _, first = shared
    seen: dict[str, list[dict[str, Any]]] = {}

    def spy(ws: Workspace, key: str, module: Any, name: str) -> None:
        seen[key] = []
        _spy_on(monkeypatch, module, name, lambda: ws.backend.sharing_progress(origin_id), seen[key])

    spy(ours, "pull_preview", operations, "preview_pull")
    spy(ours, "pull", operations, "apply_preview")
    spy(ours, "move_base_preview", operations, "preview_move_base")
    spy(theirs, "push_preview", surface_module, "prepare_push")
    spy(theirs, "push", surface_module, "publish_attempt")
    spy(ours, "diff", surface_module, "diff_states")
    body = {"client_request_id": REQUEST_ID}

    pulled = ours.client.post(
        f"/sharing/origins/{origin_id}/pull/preview", json={"checkpoint": first, **body}
    ).json()
    applied = ours.client.post(
        f"/sharing/origins/{origin_id}/pull",
        json={"preview_id": pulled["preview_id"], "choices": {}, **body},
    ).json()
    assert applied["ok"] is True and applied["applied"] is True, applied
    previewed = theirs.client.post(
        f"/sharing/origins/{origin_id}/push/preview", json={"collaborator_name": "Ada", **body}
    ).json()
    pushed = theirs.client.post(
        f"/sharing/origins/{origin_id}/push",
        json={"attempt_id": previewed["attempt_id"], **body},
    ).json()
    assert pushed["ok"] is True, pushed
    moved = ours.client.post(
        f"/sharing/origins/{origin_id}/move-base/preview",
        json={"checkpoint": pushed["checkpoint_id"], **body},
    ).json()
    assert moved["ok"] is True, moved
    diffed = ours.client.get(
        "/sharing/diff",
        params={"left": "workspace", "right": f"{origin_id}:{first}", **body},
    )
    assert diffed.status_code == 200, diffed.text

    expected = {
        "pull_preview": ["materializing", "comparing", "planning"],
        "pull": ["materializing", "staging", "committing", "finishing"],
        "move_base_preview": ["materializing", "comparing", "planning"],
        "push_preview": ["capturing", "building"],
        "push": ["confirming", "writing_objects", "verifying", "writing_checkpoint", "recording"],
        "diff": ["comparing"],
    }
    for operation, stages in expected.items():
        snapshots = seen[operation]
        assert _stages(snapshots) == stages, operation
        for snapshot in snapshots:
            assert snapshot["active"] is True
            assert snapshot["operation"] == operation
            assert snapshot["client_request_id"] == REQUEST_ID
    assert _progress(ours, origin_id) == {"active": False}
    assert _progress(theirs, origin_id) == {"active": False}


def test_a_diff_counts_its_checkpoint_sides_under_their_origin(
    shared: tuple[Workspace, Workspace, str, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, ours, origin_id, _, first = shared
    seen: list[dict[str, Any]] = []
    _spy_on(monkeypatch, surface_module, "materialize", lambda: ours.backend.sharing_progress(origin_id), seen)

    ours.client.get(
        "/sharing/diff",
        params={"left": f"{origin_id}:{first}", "right": f"{origin_id}:{first}"},
    )

    assert [
        (snapshot["operation"], snapshot["stage"], snapshot["done"], snapshot["total"])
        for snapshot in seen
    ] == [("diff", "materializing", 0, 2), ("diff", "materializing", 1, 2)]
    assert all(snapshot["detail"] == first for snapshot in seen)


def test_a_restore_reports_under_the_origin_its_folder_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = workspace(tmp_path / "ada")
    folder = tmp_path / "personal"
    origin_id = create_origin(ada, folder, audience="personal")
    _fill(ada)
    checkpoint = _push(ada, origin_id)
    fresh = workspace(tmp_path / "fresh")
    seen: list[dict[str, Any]] = []
    _spy_on(
        monkeypatch,
        operations,
        "restore_workspace",
        lambda: fresh.backend.sharing_progress(origin_id),
        seen,
    )

    restored = fresh.client.post(
        "/sharing/restore-workspace",
        json={"folder": str(folder), "checkpoint": checkpoint, "client_request_id": REQUEST_ID},
    ).json()

    assert restored["ok"] is True, restored
    assert _stages(seen) == [
        "materializing",
        "comparing",
        "planning",
        "staging",
        "committing",
        "finishing",
    ]
    assert {(snapshot["operation"], snapshot["client_request_id"]) for snapshot in seen} == {
        ("restore", REQUEST_ID)
    }


# --- the daemon-start recovery ----------------------------------------------------


def test_recovery_reports_under_the_origin_it_resumes(
    shared: tuple[Workspace, Workspace, str, Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    theirs, ours, origin_id, folder, first = shared
    # Ours: a Pull committed and not finished, its marker left in `finishing`.
    preview = operations.preview_pull(ours.store, ours.backend.paths, origin_id, first)
    handle, plan = operations._install_plan(
        ours.store, ours.backend.paths, preview, preview.plan, preview.draft, operation="pull",
        materialization=preview.materializations[preview.checkpoint_id],
    )
    install_id = stage_install(ours.store, ours.backend.paths, handle, plan)
    commit_install(ours.store, ours.backend.paths, install_id)
    # Theirs: a Push whose checkpoint the origin never received.
    _fill_more(theirs)
    theirs_handle = bookkeeping.open_origin(theirs.store, origin_id)
    attempt = prepare_push(
        theirs.store, theirs.backend.paths, theirs_handle, collaborator_name="Ada", scope=()
    )

    def unreachable(self: OriginStore, manifest: Any, **kwargs: Any) -> str:
        raise OSError("the folder went away")

    with monkeypatch.context() as patched:
        patched.setattr(OriginStore, "write_checkpoint", unreachable)
        with pytest.raises(PublicationUnverifiedError):
            publish_attempt(theirs.store, theirs.backend.paths, theirs_handle, attempt.attempt_id)

    seen_install: list[dict[str, Any]] = []
    seen_push: list[dict[str, Any]] = []
    _spy_on(monkeypatch, surface_module, "recover_install", lambda: ours.backend.sharing_progress(origin_id), seen_install)
    _spy_on(monkeypatch, surface_module, "recover_push", lambda: theirs.backend.sharing_progress(origin_id), seen_push)

    ours.backend.sharing_recover()
    theirs.backend.sharing_recover()

    assert _stages(seen_install) == ["finishing"]
    assert _stages(seen_push) == ["writing_objects", "verifying", "writing_checkpoint", "recording"]
    for snapshot in (*seen_install, *seen_push):
        assert snapshot["operation"] == "recovery"
        assert "client_request_id" not in snapshot
    assert ours.store.get_sharing_install_state() is None
    assert theirs.store.get_sharing_publish_attempt(attempt.attempt_id)["state"] == "recorded"


def _fill_more(ws: Workspace) -> None:
    g = ws.store.target_create(label="H", deliverables=["a result"], actor="human")["id"]
    ws.store.store_node(label="Z", content="z0", target=g, dependencies=[], **NODE_FIELDS)


# --- the board ------------------------------------------------------------------


def test_two_runs_of_one_origin_show_the_later_and_a_run_shows_from_its_first_report() -> None:
    board = surface_module._ProgressBoard()
    origin = "origin-0000000000000001"

    with board.running((origin,), "push", "a") as push:
        push.stage("writing_objects", done=1, total=4)
        with board.running((origin,), "pull_preview", "b") as preview:
            # Not yet reported: the earlier run still shows.
            assert board.snapshot(origin)["operation"] == "push"
            preview.stage("materializing", done=0, total=1, detail="c" * 64)
            assert board.snapshot(origin) == {
                "active": True,
                "operation": "pull_preview",
                "stage": "materializing",
                "done": 0,
                "total": 1,
                "detail": "c" * 64,
                "client_request_id": "b",
            }
        assert board.snapshot(origin) == {
            "active": True,
            "operation": "push",
            "stage": "writing_objects",
            "done": 1,
            "total": 4,
            "client_request_id": "a",
        }
    assert board.snapshot(origin) == {"active": False}


def test_a_snapshot_read_is_the_readers_own() -> None:
    board = surface_module._ProgressBoard()
    origin = "origin-0000000000000001"
    with board.running((origin,), "push", None) as push:
        push.stage("verifying", done=2, total=3)
        read = board.snapshot(origin)
        read["stage"] = "changed"
        assert board.snapshot(origin)["stage"] == "verifying"
