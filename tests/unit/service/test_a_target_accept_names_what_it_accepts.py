"""A target's accept names the staged edit it accepts.

A target's `pending_edit` is served with ``edit_token``, a digest of the staged
``fields`` as stored (a dependency by its id), derived where the row is read.
`POST /target/{id}/pending-edit` takes ``{accept, edit_token}``; the store
judges inside the transaction that applies and clears, in this order: nothing
staged, a token that is no string, an accept that carries none, a token that
is not the staged edit's. Each refusal leaves the edit staged and unapplied and
is no failed write (`daemon-api-contract.md` § Targets; `data-model.md`
§ Targets, `pending_edit`). `openphysics target pending-edit accept` reads the
target first and posts the token of the edit it read.
"""

from __future__ import annotations

import argparse
import contextlib
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics import cli_targets
from openphysics.cli_client import DaemonHTTPError
from openphysics.daemon import create_app
from openphysics.errors import StagedEditRefused, ValidationError
from openphysics.logging import read_log_records
from openphysics.service import BackendService
from openphysics.store._internal import (
    EDIT_TOKEN_NOT_TEXT,
    STAGED_TARGET_ACCEPT_UNNAMED,
    STAGED_TARGET_EDIT_CHANGED,
    staged_edit_token,
)
from openphysics.workflow.transitions import (
    inflight_to_blocked,
    queued_to_inflight,
    ready_to_queued,
)


@pytest.fixture()
def service(project_root: Path) -> BackendService:
    backend = BackendService(project_root)
    backend.initialize_project()
    return backend


@pytest.fixture()
def client(service: BackendService) -> TestClient:
    return TestClient(create_app(service=service))


def _blocked(service: BackendService, label: str = "T") -> str:
    """A target whose current revision has produced work, so an agent's
    content edit stages."""
    tid = service.store.target_create(label=label, deliverables=["a"], state="ready")["id"]
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    brief = service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0, round=1, payload={}
    )
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0, round=1,
        brief_id=brief["id"], payload={"blocked": True, "blocked_on": "x"},
    )
    inflight_to_blocked.apply(service.store, tid, actor="system")
    return tid


def _stage(service: BackendService, tid: str, **fields: Any) -> None:
    assert service.target_update(tid, actor="agent", **fields)["staged_pending_edit"] is True


def _shown(client: TestClient, tid: str) -> str:
    return client.get(f"/target/{tid}").json()["pending_edit"]["edit_token"]


def _resolve(client: TestClient, tid: str, **body: Any) -> dict[str, Any]:
    response = client.post(f"/target/{tid}/pending-edit", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _refused(message: str) -> dict[str, Any]:
    return {"ok": False, "errors": [{"message": message}]}


def _stored_fields(service: BackendService, tid: str) -> dict[str, Any] | None:
    with service.store._connect() as conn:
        raw = conn.execute("SELECT pending_edit FROM targets WHERE id = ?", (tid,)).fetchone()[0]
    return None if raw is None else json.loads(raw)["fields"]


def _failed_writes(service: BackendService) -> list[str]:
    return [
        record["context"]["exception_type"]
        for record in read_log_records(service.paths)
        if record["event"] == "store_write_failed"
    ]


def test_a_target_row_carries_the_token_of_its_stored_fields(
    service: BackendService, client: TestClient
) -> None:
    tid = _blocked(service)
    assert client.get(f"/target/{tid}").json()["pending_edit"] is None
    _stage(service, tid, deliverables=["b"])

    for row in (client.get(f"/target/{tid}").json(), *client.get("/targets").json()):
        assert row["pending_edit"]["edit_token"] == staged_edit_token(_stored_fields(service, tid))

    shown = _shown(client, tid)
    _stage(service, tid, deliverables=["b"])
    assert _shown(client, tid) == shown, "the same fields staged again keep the token"


def test_an_edit_staging_a_dependency_is_accepted_with_the_served_token_after_a_rename(
    service: BackendService, client: TestClient
) -> None:
    dep = service.store.target_create(label="Dep", deliverables=["d"])["id"]
    tid = _blocked(service)
    _stage(service, tid, deliverables=["b"], dependencies=["Dep"])
    row = client.get(f"/target/{tid}").json()
    assert row["pending_edit"]["fields"]["dependencies"] == ["Dep"]
    shown = row["pending_edit"]["edit_token"]

    service.target_update(dep, actor="human", label="Dep renamed")
    assert _shown(client, tid) == shown

    answer = _resolve(client, tid, accept=True, edit_token=shown)
    assert (answer["ok"], answer["accepted"]) == (True, True)
    assert answer["target"]["dependencies"] == ["Dep renamed"]
    assert answer["target"]["pending_edit"] is None


def test_a_token_taken_before_a_dependents_deletion_rewrote_the_staged_fields_is_refused(
    service: BackendService, client: TestClient
) -> None:
    dep = service.store.target_create(label="Dep", deliverables=["d"])["id"]
    tid = _blocked(service)
    _stage(service, tid, deliverables=["b"], dependencies=["Dep"])
    shown = _shown(client, tid)

    service.store.target_delete(dep)

    assert _resolve(client, tid, accept=True, edit_token=shown) == _refused(
        STAGED_TARGET_EDIT_CHANGED
    )
    assert service.store.target_get(tid)["deliverables"] == ["a"]
    assert _stored_fields(service, tid) == {"deliverables": ["b"], "dependencies": []}


def test_an_accept_of_an_edit_staged_again_since_is_refused_and_with_the_current_token_lands(
    service: BackendService, client: TestClient
) -> None:
    tid = _blocked(service)
    _stage(service, tid, deliverables=["shown"])
    shown = _shown(client, tid)
    _stage(service, tid, deliverables=["staged again"])

    assert _resolve(client, tid, accept=True, edit_token=shown) == _refused(
        STAGED_TARGET_EDIT_CHANGED
    )
    assert service.store.target_get(tid)["deliverables"] == ["a"]
    assert _stored_fields(service, tid) == {"deliverables": ["staged again"]}

    answer = _resolve(client, tid, accept=True, edit_token=_shown(client, tid))
    assert (answer["ok"], answer["accepted"]) == (True, True)
    assert answer["target"]["deliverables"] == ["staged again"]
    assert _stored_fields(service, tid) is None


def test_a_staging_a_pull_installs_between_the_display_and_the_click_is_refused(
    service: BackendService, client: TestClient
) -> None:
    """The `goal_edit_proposal` family's install writes the staged edit
    (`apply_shared_goal_edit_proposals`), here called as a Pull's install
    calls it."""
    tid = _blocked(service)
    _stage(service, tid, deliverables=["shown"])
    shown = _shown(client, tid)

    with service.store.atomic_write_batch():
        service.store.apply_shared_goal_edit_proposals(
            [
                {
                    "id": tid,
                    "pending_edit": {
                        "fields": {"deliverables": ["from a collaborator"]},
                        "proposed_at": "2026-12-04T00:00:00Z",
                        "actor": "agent",
                    },
                }
            ]
        )

    assert _resolve(client, tid, accept=True, edit_token=shown) == _refused(
        STAGED_TARGET_EDIT_CHANGED
    )
    assert service.store.target_get(tid)["deliverables"] == ["a"]


@pytest.mark.parametrize("body", [{"accept": True}, {"accept": True, "edit_token": None}])
def test_the_route_refuses_an_accept_that_carries_no_token(
    service: BackendService, client: TestClient, body: dict[str, Any]
) -> None:
    tid = _blocked(service)
    _stage(service, tid, deliverables=["b"])

    assert _resolve(client, tid, **body) == _refused(STAGED_TARGET_ACCEPT_UNNAMED)
    assert service.store.target_get(tid)["deliverables"] == ["a"]
    assert _stored_fields(service, tid) == {"deliverables": ["b"]}


@pytest.mark.parametrize("token", [None, "stale", 5])
def test_with_nothing_staged_the_answer_is_that_nothing_is_staged(
    service: BackendService, client: TestClient, token: Any
) -> None:
    """A guard: it passes on the tree before the token. Nothing staged is
    judged first, whatever the call carries."""
    tid = _blocked(service)

    assert _resolve(client, tid, accept=True, edit_token=token) == _refused(
        "Target 'T' has no pending edit to resolve."
    )


@pytest.mark.parametrize("accept", [True, False])
def test_a_token_that_is_no_string_is_refused(
    service: BackendService, client: TestClient, accept: bool
) -> None:
    tid = _blocked(service)
    _stage(service, tid, deliverables=["b"])

    assert _resolve(client, tid, accept=accept, edit_token=["x"]) == _refused(
        EDIT_TOKEN_NOT_TEXT
    )
    assert _stored_fields(service, tid) == {"deliverables": ["b"]}


def test_a_reject_without_a_token_discards_and_one_with_a_stale_token_is_refused(
    service: BackendService, client: TestClient
) -> None:
    tid = _blocked(service)
    _stage(service, tid, deliverables=["shown"])
    shown = _shown(client, tid)
    _stage(service, tid, deliverables=["staged again"])

    assert _resolve(client, tid, accept=False, edit_token=shown) == _refused(
        STAGED_TARGET_EDIT_CHANGED
    )
    assert _stored_fields(service, tid) == {"deliverables": ["staged again"]}

    answer = _resolve(client, tid, accept=False)
    assert (answer["ok"], answer["accepted"]) == (True, False)
    assert _stored_fields(service, tid) is None
    assert service.store.target_get(tid)["deliverables"] == ["a"]


def test_the_refusals_are_one_class_and_none_is_a_failed_write(
    service: BackendService,
) -> None:
    tid = _blocked(service)
    refusals: list[StagedEditRefused] = []

    def refused(**kwargs: Any) -> None:
        with pytest.raises(StagedEditRefused) as caught:
            service.resolve_target_pending_edit(tid, **kwargs)
        refusals.append(caught.value)

    refused(accept=True)
    _stage(service, tid, deliverables=["b"])
    refused(accept=True, edit_token=5)
    refused(accept=True, require_token=True)
    refused(accept=False, edit_token="stale")

    assert all(isinstance(refusal, ValidationError) for refusal in refusals)
    assert _failed_writes(service) == []
    assert _stored_fields(service, tid) == {"deliverables": ["b"]}


def test_a_refusal_of_the_apply_itself_is_still_a_failed_write(
    service: BackendService, client: TestClient
) -> None:
    """A guard. The edit is staged after a closed round, and a dispatch starts
    before the accept: the accept's apply is refused, and that refusal, unlike
    the token's, is logged as a failed write."""
    tid = service.store.target_create(label="U", deliverables=["a"], state="ready")["id"]
    brief = service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0, round=1,
        payload={"objective": "derive"},
    )
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0, round=1,
        brief_id=brief["id"], payload={"summary": "a closed round"},
    )
    _stage(service, tid, deliverables=["a", "b"])
    shown = _shown(client, tid)
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0, round=2,
        payload={"objective": "round two"},
    )

    answer = _resolve(client, tid, accept=True, edit_token=shown)

    assert answer["ok"] is False
    assert _failed_writes(service) != []
    assert _stored_fields(service, tid) == {"deliverables": ["a", "b"]}


@pytest.mark.parametrize("accept", [True, False])
def test_a_key_the_route_does_not_take_is_refused_naming_it(
    service: BackendService, client: TestClient, accept: bool
) -> None:
    """A reject whose token is sent under another key would name no edit,
    and discard whatever is staged. Fails where the route reads its body by
    hand: the key passes unread. A target write answers it in its envelope."""
    tid = _blocked(service)
    _stage(service, tid, deliverables=["b"])

    answer = _resolve(client, tid, accept=accept, editToken=_shown(client, tid))

    assert answer == _refused(
        "Unknown key(s) for this endpoint: 'editToken'. Accepted: accept, edit_token."
    )
    assert _stored_fields(service, tid) == {"deliverables": ["b"]}
    assert service.store.target_get(tid)["deliverables"] == ["a"]


class _Daemon:
    """The daemon's target routes over a real store, as the command line
    reaches them."""

    def __init__(self, service: BackendService) -> None:
        self.http = TestClient(create_app(service=service))
        self.calls: list[tuple[str, str, Any]] = []
        self.before_post: Any = None

    def request(self, _endpoint: Any, method: str, path: str, *, body: Any = None, **_: Any) -> Any:
        self.calls.append((method, path, body))
        if method == "POST" and self.before_post is not None:
            self.before_post()
        response = self.http.request(method, path, json=body)
        if response.status_code != 200:
            raise DaemonHTTPError(response.status_code, response.json().get("detail"))
        return response.json()


@pytest.fixture()
def daemon(service: BackendService, monkeypatch: pytest.MonkeyPatch) -> _Daemon:
    double = _Daemon(service)
    monkeypatch.setattr(cli_targets, "request", double.request)
    monkeypatch.setattr(
        cli_targets, "daemon_endpoint", lambda _root: contextlib.nullcontext(object())
    )
    return double


def _command(project_root: Path, tid: str, decision: str) -> int:
    return cli_targets.run(
        argparse.Namespace(
            target_command="pending-edit",
            id=tid,
            decision=decision,
            json_output=True,
            target_project_root=str(project_root),
        )
    )


def test_the_command_line_accepts_the_edit_it_read(
    service: BackendService, daemon: _Daemon, project_root: Path
) -> None:
    tid = _blocked(service)
    _stage(service, tid, deliverables=["b"])

    assert _command(project_root, tid, "accept") == 0
    (get, post) = daemon.calls
    assert get == ("GET", f"/target/{tid}", None)
    assert post[2]["edit_token"] == staged_edit_token({"deliverables": ["b"]})
    assert service.store.target_get(tid)["deliverables"] == ["b"]

    # An edit staged again between the command's read and its post is
    # refused, not accepted in the place of the one read.
    other = _blocked(service, "U")
    _stage(service, other, deliverables=["read"])
    daemon.before_post = lambda: _stage(service, other, deliverables=["staged again"])
    assert _command(project_root, other, "accept") == 1
    assert service.store.target_get(other)["deliverables"] == ["a"]
    assert _stored_fields(service, other) == {"deliverables": ["staged again"]}


def test_the_command_line_with_nothing_staged_answers_the_stores_sentence(
    service: BackendService,
    daemon: _Daemon,
    project_root: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A guard: it passes on the tree before the read."""
    tid = _blocked(service)

    assert _command(project_root, tid, "accept") == 1
    assert "edit_token" not in daemon.calls[-1][2]
    assert json.loads(capsys.readouterr().out) == _refused(
        "Target 'T' has no pending edit to resolve."
    )


def test_the_command_line_reject_discards_without_a_read(
    service: BackendService, daemon: _Daemon, project_root: Path
) -> None:
    """A guard: it passes on the tree before the read."""
    tid = _blocked(service)
    _stage(service, tid, deliverables=["b"])

    assert _command(project_root, tid, "reject") == 0
    assert daemon.calls == [("POST", f"/target/{tid}/pending-edit", {"accept": False})]
    assert _stored_fields(service, tid) is None
