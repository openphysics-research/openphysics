"""An accept of the staged settings edit names the edit it accepts.

The staged edit is served with ``edit_token``, a digest of its ``fields``
derived where it is read (`GET /settings/pending-edit`, the `meta` of each
`config_pending_edit` attention item). `POST /settings/pending-edit` takes
``{accept, edit_token}``: an accept must carry one, and a call whose token is
not the staged edit's is refused before anything is applied, so the client
reads the edit again. The clear compares again inside its own transaction:
what was staged again while an accept applied stays staged, and a reject of an
edit staged again since is refused (`daemon-api-contract.md` § Project
Settings; `data-model.md`, `project.pending_config_edit`).
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics import daemon
from openphysics.daemon import create_app
from openphysics.service import BackendService, settings_revision
from openphysics.store._internal import (
    EDIT_TOKEN_NOT_TEXT,
    STAGED_SETTINGS_ACCEPT_UNNAMED,
    STAGED_SETTINGS_CHANGED,
    staged_edit_token,
)


@pytest.fixture()
def backend(project_root: Path) -> BackendService:
    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    return service


@pytest.fixture()
def client(backend: BackendService) -> TestClient:
    return TestClient(create_app(service=backend))


def _stage(backend: BackendService, values: dict[str, Any]) -> None:
    outcomes = backend.set_config(values=values, actor="agent")["outcomes"]
    assert {outcome["status"] for outcome in outcomes} == {"staged"}


def _token(client: TestClient) -> str:
    return client.get("/settings/pending-edit").json()["pending_edit"]["edit_token"]


def _resolve(client: TestClient, **body: Any) -> dict[str, Any]:
    response = client.post("/settings/pending-edit", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _staged(backend: BackendService) -> dict[str, Any] | None:
    pending = backend.store.get_pending_config_edit()
    return None if pending is None else dict(pending["fields"])


def _dispositions(backend: BackendService) -> list[tuple[str, str]]:
    """The accept and reject rows of the change log, oldest first."""
    rows = backend.store.get_change_log(limit=500)
    return [
        (row.operation, row.target_id)
        for row in reversed(rows)
        if row.target_kind == "config"
        and row.operation in {"accept_config_edit", "reject_config_edit"}
    ]


def _max_rounds(backend: BackendService) -> int:
    return backend.get_settings()["workflow"]["max_rounds"]


def test_the_staged_edit_is_served_with_its_token_and_each_attention_item_carries_it(
    backend: BackendService, client: TestClient
) -> None:
    _stage(backend, {"workflow.max_rounds": 6, "workflow.full_auto": True})
    served = client.get("/settings/pending-edit").json()["pending_edit"]
    assert served["edit_token"] == staged_edit_token(served["fields"])

    items = [
        item
        for item in client.get("/attention").json()["items"]
        if item["type"] == "config_pending_edit"
    ]
    assert len(items) == 2
    assert {item["meta"]["edit_token"] for item in items} == {served["edit_token"]}

    _stage(backend, {"workflow.max_rounds": 6})
    assert _token(client) == served["edit_token"], "the same fields keep the token"
    _stage(backend, {"workflow.max_rounds": 7})
    assert _token(client) != served["edit_token"]


def test_an_accept_of_an_edit_staged_again_since_is_refused_and_with_the_current_token_lands(
    backend: BackendService, client: TestClient
) -> None:
    _stage(backend, {"workflow.max_rounds": 6})
    shown = _token(client)
    _stage(backend, {"workflow.max_rounds": 7})

    assert _resolve(client, accept=True, edit_token=shown) == {
        "ok": False,
        "errors": [STAGED_SETTINGS_CHANGED],
    }
    assert _max_rounds(backend) == 4
    assert _staged(backend) == {"workflow.max_rounds": 7}
    assert _dispositions(backend) == []

    answer = _resolve(client, accept=True, edit_token=_token(client))
    assert (answer["ok"], answer["accepted"]) == (True, True)
    assert _max_rounds(backend) == 7
    assert _staged(backend) is None


@pytest.mark.parametrize("body", [{"accept": True}, {"accept": True, "edit_token": None}])
def test_the_route_refuses_an_accept_that_carries_no_token(
    backend: BackendService, client: TestClient, body: dict[str, Any]
) -> None:
    _stage(backend, {"workflow.max_rounds": 6})

    assert _resolve(client, **body) == {
        "ok": False,
        "errors": [STAGED_SETTINGS_ACCEPT_UNNAMED],
    }
    assert _max_rounds(backend) == 4
    assert _staged(backend) == {"workflow.max_rounds": 6}


@pytest.mark.parametrize("accept", [True, False])
def test_a_token_that_is_no_string_is_refused(
    backend: BackendService, client: TestClient, accept: bool
) -> None:
    _stage(backend, {"workflow.max_rounds": 6})

    assert _resolve(client, accept=accept, edit_token=5) == {
        "ok": False,
        "errors": [EDIT_TOKEN_NOT_TEXT],
    }
    assert _staged(backend) == {"workflow.max_rounds": 6}


@pytest.mark.parametrize("token", [None, "stale", 5])
def test_with_nothing_staged_the_answer_is_that_nothing_is_staged(
    client: TestClient, token: Any
) -> None:
    """A guard: it passes on the tree before the token. Nothing staged is
    judged first, whatever the call carries."""
    assert _resolve(client, accept=True, edit_token=token) == {
        "ok": False,
        "errors": ["No pending config edit to resolve."],
    }


def test_a_reject_without_a_token_discards(
    backend: BackendService, client: TestClient
) -> None:
    """A guard: it passes on the tree before the token."""
    _stage(backend, {"workflow.max_rounds": 6})

    answer = _resolve(client, accept=False)

    assert (answer["ok"], answer["accepted"]) == (True, False)
    assert _staged(backend) is None
    assert _max_rounds(backend) == 4
    assert _dispositions(backend) == [("reject_config_edit", "workflow.max_rounds")]


def test_a_reject_with_a_stale_token_is_refused_and_the_edit_stays(
    backend: BackendService, client: TestClient
) -> None:
    _stage(backend, {"workflow.max_rounds": 6})
    shown = _token(client)
    _stage(backend, {"workflow.full_auto": True})

    assert _resolve(client, accept=False, edit_token=shown) == {
        "ok": False,
        "errors": [STAGED_SETTINGS_CHANGED],
    }
    assert _staged(backend) == {"workflow.max_rounds": 6, "workflow.full_auto": True}

    assert _resolve(client, accept=False, edit_token=_token(client))["ok"] is True
    assert _staged(backend) is None


def test_a_path_staged_between_a_rejects_entry_and_its_clear_stays_staged_and_the_reject_is_refused(
    backend: BackendService, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stage(backend, {"workflow.max_rounds": 6})
    shown = _token(client)
    clear = backend.store.clear_pending_config_edit

    def staged_meanwhile(**kwargs: Any) -> Any:
        _stage(backend, {"workflow.full_auto": True})
        return clear(**kwargs)

    monkeypatch.setattr(backend.store, "clear_pending_config_edit", staged_meanwhile)

    assert _resolve(client, accept=False, edit_token=shown) == {
        "ok": False,
        "errors": [STAGED_SETTINGS_CHANGED],
    }
    assert _staged(backend) == {"workflow.max_rounds": 6, "workflow.full_auto": True}
    assert _dispositions(backend) == []


def test_a_path_staged_again_with_another_value_while_an_accept_applies_stays_staged(
    backend: BackendService, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stage(backend, {"workflow.max_rounds": 6})
    shown = _token(client)
    patch = backend.patch_config_setting

    def staged_again(*args: Any, **kwargs: Any) -> Any:
        result = patch(*args, **kwargs)
        _stage(backend, {"workflow.max_rounds": 9})
        return result

    monkeypatch.setattr(backend, "patch_config_setting", staged_again)

    answer = _resolve(client, accept=True, edit_token=shown)

    assert (answer["ok"], answer["accepted"]) == (True, True)
    assert _max_rounds(backend) == 6, "what was shown lands"
    assert _staged(backend) == {"workflow.max_rounds": 9}
    assert _dispositions(backend) == []


def test_a_path_staged_between_the_apply_and_the_clear_stays_and_the_applied_path_leaves_logged(
    backend: BackendService, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stage(backend, {"workflow.max_rounds": 6})
    shown = _token(client)
    clear = backend.store.clear_pending_config_edit

    def staged_meanwhile(**kwargs: Any) -> Any:
        backend.set_config(values={"workflow.full_auto": True}, actor="agent")
        return clear(**kwargs)

    monkeypatch.setattr(backend.store, "clear_pending_config_edit", staged_meanwhile)

    answer = _resolve(client, accept=True, edit_token=shown)

    assert (answer["ok"], answer["accepted"]) == (True, True)
    assert _max_rounds(backend) == 6
    assert _staged(backend) == {"workflow.full_auto": True}
    assert _dispositions(backend) == [("accept_config_edit", "workflow.max_rounds")]
    assert backend.get_settings()["workflow"]["full_auto"] is False

    assert _resolve(client, accept=True, edit_token=_token(client))["ok"] is True
    assert backend.get_settings()["workflow"]["full_auto"] is True


def test_the_edit_a_partial_clear_keeps_carries_the_later_stagings_time_and_actor(
    backend: BackendService, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard: the two stagings carry two times and two actors, so the kept
    edit can say whose it is."""
    from openphysics.store import project_state

    clock = ["2026-12-05T10:00:00Z"]
    monkeypatch.setattr(project_state, "utc_now", lambda: clock[0])
    _stage(backend, {"workflow.max_rounds": 6})
    shown = _token(client)
    clear = backend.store.clear_pending_config_edit

    def staged_meanwhile(**kwargs: Any) -> Any:
        clock[0] = "2026-12-05T11:00:00Z"
        backend.store.stage_config_edit({"workflow.full_auto": True}, actor="system")
        return clear(**kwargs)

    monkeypatch.setattr(backend.store, "clear_pending_config_edit", staged_meanwhile)

    assert _resolve(client, accept=True, edit_token=shown)["ok"] is True

    kept = backend.store.get_state_value("project.pending_config_edit")
    assert kept["fields"] == {"workflow.full_auto": True}
    assert (kept["actor"], kept["proposed_at"]) == ("system", "2026-12-05T11:00:00Z")


def test_a_mapping_staged_again_key_by_key_while_an_accept_applies_stays_staged_whole(
    backend: BackendService, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard. The staffing patch staged again with another key while the
    accept applies its first: what was shown lands, and the path stays staged
    with both keys, since its staged value is no longer the one applied."""
    _stage(backend, {"staff": {"calculator": {"model": "haiku"}}})
    shown = _token(client)
    patch = backend.patch_staff_setting

    def staged_again(*args: Any, **kwargs: Any) -> Any:
        result = patch(*args, **kwargs)
        _stage(backend, {"staff": {"calculator": {"effort": "high"}}})
        return result

    monkeypatch.setattr(backend, "patch_staff_setting", staged_again)

    assert _resolve(client, accept=True, edit_token=shown)["ok"] is True

    calculator = next(
        member for member in backend.get_settings()["staff"] if member["roles"] == ["calculator"]
    )
    assert calculator["model"] == "haiku"
    assert calculator["effort"] != "high"
    assert _staged(backend) == {"staff": {"calculator": {"effort": "high", "model": "haiku"}}}
    assert _dispositions(backend) == []


def test_a_reject_refused_inside_its_clear_is_no_failed_write(
    backend: BackendService, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard: the refusal is the clear's expected answer, not a write that
    failed, so the log holds no ``store_write_failed`` for it."""
    from openphysics.logging import read_log_records

    _stage(backend, {"workflow.max_rounds": 6})
    shown = _token(client)
    clear = backend.store.clear_pending_config_edit

    def staged_meanwhile(**kwargs: Any) -> Any:
        _stage(backend, {"workflow.full_auto": True})
        return clear(**kwargs)

    monkeypatch.setattr(backend.store, "clear_pending_config_edit", staged_meanwhile)
    before = len(read_log_records(backend.paths))

    assert _resolve(client, accept=False, edit_token=shown)["errors"] == [STAGED_SETTINGS_CHANGED]

    events = [record.get("event") for record in read_log_records(backend.paths)[before:]]
    assert "store_write_failed" not in events


# --- one resolve at a time ------------------------------------------------------------

_NOTHING_STAGED = {"ok": False, "errors": ["No pending config edit to resolve."]}


class _AnnouncingLock:
    """The resolve's lock, saying when a caller finds it held and waits."""

    def __init__(self, waiting: threading.Event) -> None:
        self._lock = threading.Lock()
        self._waiting = waiting

    def __enter__(self) -> "_AnnouncingLock":
        if not self._lock.acquire(blocking=False):
            self._waiting.set()
            self._lock.acquire()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._lock.release()


@pytest.mark.parametrize("first", ["accept", "reject"])
def test_an_accept_and_a_reject_at_one_moment_resolve_the_edit_once(
    backend: BackendService, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """Two panels, one click each. The second call is let in from inside the
    first (from its apply, or from just before its clear), and the first goes
    on once the second has ended or waits for it. Fails where the two are not
    serialized: both read the edit before either clears, both answer ``ok``,
    and an applied value can stand under an audit row that says rejected."""
    _stage(backend, {"workflow.max_rounds": 6})
    token = backend.get_pending_config_edit()["edit_token"]
    inside, second_moved = threading.Event(), threading.Event()
    monkeypatch.setattr(
        backend, "_pending_config_edit_lock", _AnnouncingLock(second_moved), raising=False
    )
    hooked = (
        (backend, "patch_config_setting")
        if first == "accept"
        else (backend.store, "clear_pending_config_edit")
    )
    original = getattr(*hooked)
    entered: list[bool] = []

    def let_the_second_in(*args: Any, **kwargs: Any) -> Any:
        if not entered:
            entered.append(True)
            inside.set()
            assert second_moved.wait(60), "the second call neither ended nor waited"
        return original(*args, **kwargs)

    monkeypatch.setattr(*hooked, let_the_second_in)
    answers: dict[str, dict[str, Any]] = {}

    def resolve(accept: bool) -> None:
        answers["accept" if accept else "reject"] = backend.resolve_pending_config_edit(
            accept=accept, edit_token=token, require_token=True
        )

    def second() -> None:
        inside.wait(60)
        try:
            resolve(first != "accept")
        finally:
            second_moved.set()

    worker = threading.Thread(target=second)
    worker.start()
    resolve(first == "accept")
    worker.join(60)
    assert not worker.is_alive()

    other = "reject" if first == "accept" else "accept"
    assert answers[first]["ok"] is True
    assert answers[other] == _NOTHING_STAGED
    assert _max_rounds(backend) == (6 if first == "accept" else 4)
    assert _dispositions(backend) == [(f"{first}_config_edit", "workflow.max_rounds")]
    assert _staged(backend) is None


def test_a_reject_whose_clear_finds_the_edit_taken_answers_that_nothing_is_staged(
    backend: BackendService, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another engine of the project takes the edit between this reject's read
    and its clear. Fails where the clear's answer is passed over: the reject
    is answered ``ok`` though it discarded nothing."""
    _stage(backend, {"workflow.max_rounds": 6})
    clear = backend.store.clear_pending_config_edit

    def taken_meanwhile(**kwargs: Any) -> Any:
        clear(accepted=False, actor="human")
        return clear(**kwargs)

    monkeypatch.setattr(backend.store, "clear_pending_config_edit", taken_meanwhile)

    assert _resolve(client, accept=False, edit_token=_token(client)) == _NOTHING_STAGED
    assert _dispositions(backend) == [("reject_config_edit", "workflow.max_rounds")]


def test_an_accept_whose_clear_finds_the_edit_taken_answers_what_it_applied(
    backend: BackendService, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard: the accept's values are applied before its clear, so it is
    answered accepted, whoever took the edit meanwhile."""
    _stage(backend, {"workflow.max_rounds": 6})
    clear = backend.store.clear_pending_config_edit

    def taken_meanwhile(**kwargs: Any) -> Any:
        clear(accepted=False, actor="human")
        return clear(**kwargs)

    monkeypatch.setattr(backend.store, "clear_pending_config_edit", taken_meanwhile)

    answer = _resolve(client, accept=True, edit_token=_token(client))

    assert (answer["ok"], answer["accepted"]) == (True, True)
    assert _max_rounds(backend) == 6


# --- the keys the route takes ----------------------------------------------------------


@pytest.mark.parametrize("accept", [True, False])
def test_a_key_the_route_does_not_take_is_refused_naming_it(
    backend: BackendService, client: TestClient, accept: bool
) -> None:
    """A reject whose token is sent under another key would name no edit,
    and discard whatever is staged. Fails where the route reads its body by
    hand: the key passes unread."""
    _stage(backend, {"workflow.max_rounds": 6})

    response = client.post(
        "/settings/pending-edit", json={"accept": accept, "editToken": _token(client)}
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == (
        "Unknown key(s) for this endpoint: 'editToken'. Accepted: accept, edit_token, paths."
    )
    assert _staged(backend) == {"workflow.max_rounds": 6}
    assert _max_rounds(backend) == 4


def test_each_outcome_claims_only_the_moves_it_made(
    backend: BackendService, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine takes a call's move of the `settings` revision as its own
    only where the call moved it once or not at all and nothing else moved it
    (`daemon.py`, `acknowledge_local_settings_revision`); any other move is
    left to the invalidation, which tells the engine's components of it."""
    observer = backend._daemon_host_report_revision_observer

    def observed() -> None:
        # The engine's baseline, brought up to a staging made outside a route.
        observer.observe(
            backend, settings=settings_revision(backend), skills=daemon.skill_source_signature()
        )

    observed()
    monkeypatch.setattr(backend, "reconcile_derivations", lambda _revisions: [])
    claims: list[tuple[int, bool]] = []
    acknowledge = observer.acknowledge_local_settings_revision

    def recorded(**kwargs: Any) -> bool:
        claimed = acknowledge(**kwargs)
        claims.append((kwargs["moved"], claimed))
        return claimed

    monkeypatch.setattr(observer, "acknowledge_local_settings_revision", recorded)

    def another_process() -> None:
        # Another process's move: a write on a thread of its own.
        other = BackendService(backend.paths.root, process="mcp")
        worker = threading.Thread(
            target=lambda: other.set_config(values={"workflow.full_auto": True}, actor="agent")
        )
        worker.start()
        worker.join()

    # Nothing staged, and a refusal: no move, claimed.
    _resolve(client, accept=True)
    _stage(backend, {"workflow.max_rounds": 6})
    observed()
    _resolve(client, accept=True, edit_token="stale")
    # A refusal while another process stages: no move of its own, not claimed.
    get = backend.store.get_pending_config_edit
    monkeypatch.setattr(
        backend.store,
        "get_pending_config_edit",
        lambda: (another_process(), get())[1],
    )
    _resolve(client, accept=True, edit_token="stale")
    monkeypatch.setattr(backend.store, "get_pending_config_edit", get)
    # A reject: the clear's one move, claimed.
    _resolve(client, accept=False)
    # An accept that changes a setting: the write's move and the clear's.
    _stage(backend, {"workflow.max_rounds": 6})
    observed()
    _resolve(client, accept=True, edit_token=_token(client))

    assert claims == [(0, True), (0, True), (0, False), (1, True), (2, False)]
    assert _max_rounds(backend) == 6
    assert observer._settings == settings_revision(backend)


def test_an_agent_cannot_stage_a_lone_surrogate(backend: BackendService, client: TestClient) -> None:
    outcomes = backend.set_config(values={
        "staff": {"calculator": {"model": "m\ud800"}},
        "workflow.max_rounds": 6,
    })["outcomes"]

    assert outcomes == [
        {"path": "staff", "status": "rejected", "message": "Text must be valid Unicode."},
        {"path": "workflow.max_rounds", "status": "staged"},
    ]
    assert client.get("/settings/pending-edit").json()["pending_edit"]["fields"] == {"workflow.max_rounds": 6}


@pytest.mark.parametrize("invalid", [
    {"staff": {"calculator": {"model": "m\ud800"}}},
    {"research_question": "m\ud800"},
    {"workflow.bad\ud800": 1},
])
def test_a_legacy_nonunicode_pending_edit_can_be_read_and_discarded_without_applying(
    backend: BackendService, client: TestClient, invalid: dict
) -> None:
    fields = {"workflow.max_rounds": 6, **invalid}
    # Older or hand-written state can exist before today's staging boundary.
    with backend.store._write_transaction() as conn:
        backend.store._write_state_value_in_conn(
            conn, "project.pending_config_edit",
            {"fields": fields, "proposed_at": "2026-12-07T10:00:00Z", "actor": "agent"},
            source="system",
        )
    token = staged_edit_token(fields)
    seen = client.get("/settings/pending-edit")
    assert seen.status_code == 200
    shown = seen.json()["pending_edit"]
    assert shown["edit_token"] == token
    assert "\\ud800" in str(shown["fields"])
    assert client.get("/attention").status_code == 200

    before = backend.get_settings()
    answer = _resolve(client, accept=True, edit_token=token)
    assert answer == {"ok": False, "errors": ["This proposed change contains invalid Unicode. Reject it to discard it."]}
    assert backend.get_settings() == before
    assert _staged(backend) == fields
    assert _dispositions(backend) == []
    assert client.get("/settings").status_code == 200

    assert _resolve(client, accept=False, edit_token=token)["ok"] is True
    assert _staged(backend) is None
    assert backend.get_settings() == before
