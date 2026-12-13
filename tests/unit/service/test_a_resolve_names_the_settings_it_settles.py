"""A resolve of the staged settings edit names the settings it settles.

`POST /settings/pending-edit` takes ``{accept, edit_token, paths?}``. ``paths``
is a non-empty list of staged dotted paths: the call settles those and every
other staged setting stays staged, with the ``proposed_at`` and ``actor`` the
edit carries. Omitted or null, it settles every staged setting. A ``paths``
that is no non-empty list of strings, or that names a path not staged, is
answered ``{ok: false, errors: [...]}`` with nothing applied and nothing
discarded. The token is the whole staged edit's, whichever paths the call
names. An accept validates every path it settles before writing any. A setting
of a legacy edit holding invalid Unicode is named by the escaped form it is
served with, or by its stored path where that path is valid Unicode
(`daemon-api-contract.md` § Project Settings; `data-model.md`,
`project.pending_config_edit`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.errors import ValidationError
from openphysics.service import BackendService, settings_revision
from openphysics.store._internal import (
    EDIT_TOKEN_NOT_TEXT,
    STAGED_PATHS_NOT_A_LIST,
    STAGED_PATHS_NOT_STAGED,
    STAGED_SETTINGS_ACCEPT_UNNAMED,
    STAGED_SETTINGS_CHANGED,
    staged_edit_token,
)

_INVALID_UNICODE = "This proposed change contains invalid Unicode. Reject it to discard it."
_STAGED_AT = "2000-01-01T00:00:00Z"
_STAGED_ACTOR = "system"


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


def _edit(backend: BackendService) -> dict[str, Any]:
    """The staged edit as stored, its token aside."""
    return backend.store.get_state_value("project.pending_config_edit")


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


def _full_auto(backend: BackendService) -> bool:
    return backend.get_settings()["workflow"]["full_auto"]


def _stage_legacy(backend: BackendService, fields: dict[str, Any]) -> str:
    """Write a staged edit as an older build could leave it, and return its
    token."""
    with backend.store._write_transaction() as conn:
        backend.store._write_state_value_in_conn(
            conn, "project.pending_config_edit",
            {"fields": fields, "proposed_at": _STAGED_AT, "actor": _STAGED_ACTOR},
            source="system",
        )
    return staged_edit_token(fields)


def _attention_items(client: TestClient) -> list[dict[str, Any]]:
    return [
        item
        for item in client.get("/attention").json()["items"]
        if item["type"] == "config_pending_edit"
    ]


# --- one setting of several -------------------------------------------------------------


def test_an_accept_that_names_one_of_two_staged_settings_applies_and_clears_that_one(
    backend: BackendService, client: TestClient
) -> None:
    _stage_legacy(backend, {"workflow.max_rounds": 6, "workflow.full_auto": True})

    answer = _resolve(
        client, accept=True, edit_token=_token(client), paths=["workflow.max_rounds"]
    )

    assert (answer["ok"], answer["accepted"]) == (True, True)
    assert _max_rounds(backend) == 6
    assert _full_auto(backend) is False
    kept = _edit(backend)
    assert kept["fields"] == {"workflow.full_auto": True}
    assert (kept["proposed_at"], kept["actor"]) == (_STAGED_AT, _STAGED_ACTOR)
    assert _dispositions(backend) == [("accept_config_edit", "workflow.max_rounds")]


def test_a_reject_that_names_one_of_two_staged_settings_discards_that_one(
    backend: BackendService, client: TestClient
) -> None:
    _stage_legacy(backend, {"workflow.max_rounds": 6, "workflow.full_auto": True})
    settings_before = backend.get_settings()
    revision = settings_revision(backend)

    answer = _resolve(
        client, accept=False, edit_token=_token(client), paths=["workflow.max_rounds"]
    )

    assert (answer["ok"], answer["accepted"]) == (True, False)
    assert backend.get_settings() == settings_before
    kept = _edit(backend)
    assert kept["fields"] == {"workflow.full_auto": True}
    assert (kept["proposed_at"], kept["actor"]) == (_STAGED_AT, _STAGED_ACTOR)
    assert _dispositions(backend) == [("reject_config_edit", "workflow.max_rounds")]
    assert settings_revision(backend) == revision + 1


@pytest.mark.parametrize("accept", [True, False])
def test_a_path_that_is_not_staged_is_refused_and_nothing_is_settled(
    backend: BackendService, client: TestClient, accept: bool
) -> None:
    _stage(backend, {"workflow.max_rounds": 6, "workflow.full_auto": True})

    answer = _resolve(
        client,
        accept=accept,
        edit_token=_token(client),
        paths=["workflow.max_rounds", "workflow.auto_target", "summaries", "workflow.auto_target"],
    )

    assert answer == {
        "ok": False,
        "errors": [STAGED_PATHS_NOT_STAGED.format(paths="workflow.auto_target, summaries")],
    }
    assert answer["errors"] == [
        "These settings have no pending edit: workflow.auto_target, summaries."
    ]
    assert _max_rounds(backend) == 4
    assert _staged(backend) == {"workflow.max_rounds": 6, "workflow.full_auto": True}
    assert _dispositions(backend) == []


@pytest.mark.parametrize("accept", [True, False])
@pytest.mark.parametrize(
    "paths",
    [[], "workflow.max_rounds", ["workflow.max_rounds", 5], ["workflow.max_rounds", ""], {}],
    ids=["empty list", "a string", "a list holding a number", "a list holding ''", "an object"],
)
def test_a_paths_that_is_no_non_empty_list_of_paths_is_refused_and_nothing_is_settled(
    backend: BackendService, client: TestClient, accept: bool, paths: Any
) -> None:
    _stage(backend, {"workflow.max_rounds": 6, "workflow.full_auto": True})

    answer = _resolve(client, accept=accept, edit_token=_token(client), paths=paths)

    assert answer == {"ok": False, "errors": [STAGED_PATHS_NOT_A_LIST]}
    assert answer["errors"] == ["paths must be a non-empty list of setting paths."]
    assert _max_rounds(backend) == 4
    assert _staged(backend) == {"workflow.max_rounds": 6, "workflow.full_auto": True}
    assert _dispositions(backend) == []


def test_null_paths_settles_every_staged_setting(
    backend: BackendService, client: TestClient
) -> None:
    _stage(backend, {"workflow.max_rounds": 6, "workflow.full_auto": True})

    answer = _resolve(client, accept=True, edit_token=_token(client), paths=None)

    assert answer["ok"] is True
    assert (_max_rounds(backend), _full_auto(backend)) == (6, True)
    assert _staged(backend) is None


@pytest.mark.parametrize("accept", [True, False])
def test_a_path_named_twice_is_settled_once(
    backend: BackendService, client: TestClient, accept: bool
) -> None:
    _stage(backend, {"workflow.max_rounds": 6, "workflow.full_auto": True})

    answer = _resolve(
        client,
        accept=accept,
        edit_token=_token(client),
        paths=["workflow.max_rounds", "workflow.max_rounds"],
    )

    assert answer["ok"] is True
    operation = "accept_config_edit" if accept else "reject_config_edit"
    assert _dispositions(backend) == [(operation, "workflow.max_rounds")]
    assert _staged(backend) == {"workflow.full_auto": True}
    if accept:
        [write] = [
            row for row in backend.store.get_change_log(limit=500)
            if row.target_kind == "config"
            and row.target_id == "workflow.max_rounds"
            and row.operation == "update"
        ]
        assert write.new_value == "6"


# --- what an accept validates -----------------------------------------------------------


def test_an_accept_validates_only_the_settings_it_settles(
    backend: BackendService, client: TestClient
) -> None:
    """The stager of an older build did not validate: a value can be invalid
    by the time it is accepted."""
    backend.store.stage_config_edit(
        {"workflow.full_auto": True, "workflow.max_rounds": "many"}, actor="agent"
    )

    # The stored order puts the valid setting first.
    refused = _resolve(
        client, accept=True, edit_token=_token(client),
        paths=["workflow.full_auto", "workflow.max_rounds"],
    )

    assert refused["ok"] is False
    [message] = refused["errors"]
    assert "workflow.max_rounds" in message
    assert (_max_rounds(backend), _full_auto(backend)) == (4, False)
    assert _staged(backend) == {"workflow.max_rounds": "many", "workflow.full_auto": True}
    assert _dispositions(backend) == []

    answer = _resolve(
        client, accept=True, edit_token=_token(client), paths=["workflow.full_auto"]
    )

    assert answer["ok"] is True
    assert (_max_rounds(backend), _full_auto(backend)) == (4, True)
    assert _staged(backend) == {"workflow.max_rounds": "many"}


def test_an_accept_settles_two_named_settings_and_keeps_the_unnamed_invalid_setting(
    backend: BackendService, client: TestClient
) -> None:
    _stage_legacy(
        backend,
        {"workflow.max_rounds": 6, "workflow.full_auto": True, "workflow.auto_target": "sometimes"},
    )

    answer = _resolve(
        client, accept=True, edit_token=_token(client),
        paths=["workflow.max_rounds", "workflow.full_auto"],
    )

    assert (answer["ok"], answer["accepted"]) == (True, True)
    assert (_max_rounds(backend), _full_auto(backend)) == (6, True)
    kept = _edit(backend)
    assert kept["fields"] == {"workflow.auto_target": "sometimes"}
    assert (kept["proposed_at"], kept["actor"]) == (_STAGED_AT, _STAGED_ACTOR)


def _calculator(backend: BackendService) -> dict[str, Any]:
    return next(
        member for member in backend.get_settings()["staff"] if member["roles"] == ["calculator"]
    )


def test_a_staffing_patch_settles_on_its_own_and_leaves_the_other_staged(
    backend: BackendService, client: TestClient
) -> None:
    patch = {"calculator": {"model": "haiku"}}
    _stage(backend, {"staff": patch, "workflow.max_rounds": 6})

    assert _resolve(client, accept=True, edit_token=_token(client), paths=["staff"])["ok"] is True

    assert _calculator(backend)["model"] == "haiku"
    assert _max_rounds(backend) == 4
    assert _staged(backend) == {"workflow.max_rounds": 6}


def test_another_setting_settles_on_its_own_and_leaves_the_staffing_patch_staged(
    backend: BackendService, client: TestClient
) -> None:
    patch = {"calculator": {"model": "haiku"}}
    _stage(backend, {"staff": patch, "workflow.max_rounds": 6})
    model = _calculator(backend)["model"]

    answer = _resolve(
        client, accept=True, edit_token=_token(client), paths=["workflow.max_rounds"]
    )

    assert answer["ok"] is True
    assert _max_rounds(backend) == 6
    assert _calculator(backend)["model"] == model
    assert _staged(backend) == {"staff": patch}


# --- the token --------------------------------------------------------------------------


def test_the_token_is_the_whole_edits(backend: BackendService, client: TestClient) -> None:
    _stage(backend, {"workflow.max_rounds": 6, "workflow.full_auto": True})
    shown = _token(client)

    assert _resolve(
        client, accept=True, edit_token=shown, paths=["workflow.max_rounds"]
    )["ok"] is True

    assert _resolve(client, accept=True, edit_token=shown, paths=["workflow.full_auto"]) == {
        "ok": False,
        "errors": [STAGED_SETTINGS_CHANGED],
    }
    assert _full_auto(backend) is False
    assert _staged(backend) == {"workflow.full_auto": True}

    again = _token(client)
    assert again != shown
    assert _resolve(
        client, accept=True, edit_token=again, paths=["workflow.full_auto"]
    )["ok"] is True
    assert _full_auto(backend) is True
    assert _staged(backend) is None


def test_a_reject_that_names_paths_and_no_token_discards_exactly_those(
    backend: BackendService, client: TestClient
) -> None:
    _stage(backend, {"workflow.max_rounds": 6, "workflow.full_auto": True})

    answer = _resolve(client, accept=False, paths=["workflow.full_auto"])

    assert (answer["ok"], answer["accepted"]) == (True, False)
    assert _staged(backend) == {"workflow.max_rounds": 6}
    assert _dispositions(backend) == [("reject_config_edit", "workflow.full_auto")]


# --- a legacy edit holding invalid Unicode ----------------------------------------------

_BAD_KEY = "workflow.bad\ud800"
_SERVED_BAD_KEY = '"workflow.bad\\ud800"'
_SERVED_MAX_ROUNDS = '"workflow.max_rounds"'


@pytest.mark.parametrize("sibling", [_SERVED_MAX_ROUNDS, "workflow.max_rounds"],
                         ids=["by its served key", "by its stored key"])
def test_a_legacy_edit_is_settled_over_http_by_the_keys_it_is_served_with(
    backend: BackendService, client: TestClient, sibling: str
) -> None:
    token = _stage_legacy(backend, {"workflow.max_rounds": 6, _BAD_KEY: 1})
    served = client.get("/settings/pending-edit").json()["pending_edit"]
    assert set(served["fields"]) == {_SERVED_MAX_ROUNDS, _SERVED_BAD_KEY}
    assert served["edit_token"] == token
    before = backend.get_settings()

    assert _resolve(client, accept=True, edit_token=token, paths=[_SERVED_BAD_KEY]) == {
        "ok": False,
        "errors": [_INVALID_UNICODE],
    }
    assert backend.get_settings() == before
    assert _staged(backend) == {"workflow.max_rounds": 6, _BAD_KEY: 1}

    answer = _resolve(client, accept=True, edit_token=token, paths=[sibling])

    assert answer["ok"] is True
    assert _max_rounds(backend) == 6
    assert _staged(backend) == {_BAD_KEY: 1}

    shown = client.get("/settings/pending-edit").json()["pending_edit"]
    assert list(shown["fields"]) == [_SERVED_BAD_KEY]
    answer = _resolve(
        client, accept=False, edit_token=shown["edit_token"], paths=[_SERVED_BAD_KEY]
    )

    assert (answer["ok"], answer["accepted"]) == (True, False)
    assert _staged(backend) is None
    assert _dispositions(backend) == [
        ("accept_config_edit", "workflow.max_rounds"),
        ("reject_config_edit", "workflow.bad\\ud800"),
    ]


def test_a_legacy_key_in_its_stored_form_never_reaches_the_route(
    backend: BackendService, client: TestClient
) -> None:
    token = _stage_legacy(backend, {"workflow.max_rounds": 6, _BAD_KEY: 1})

    response = client.post(
        "/settings/pending-edit",
        content=(
            '{"accept": false, "edit_token": "%s", "paths": ["workflow.bad\\ud800"]}' % token
        ),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 400, response.text
    assert _staged(backend) == {"workflow.max_rounds": 6, _BAD_KEY: 1}


def test_a_legacy_key_in_its_stored_form_is_settled_through_the_service(
    backend: BackendService,
) -> None:
    token = _stage_legacy(backend, {"workflow.max_rounds": 6, _BAD_KEY: 1})

    assert backend.resolve_pending_config_edit(
        accept=True, edit_token=token, require_token=True, paths=[_BAD_KEY]
    ) == {"ok": False, "errors": [_INVALID_UNICODE]}
    assert _max_rounds(backend) == 4
    assert _staged(backend) == {"workflow.max_rounds": 6, _BAD_KEY: 1}

    answer = backend.resolve_pending_config_edit(
        accept=False, edit_token=token, require_token=True, paths=[_BAD_KEY]
    )

    assert (answer["ok"], answer["accepted"]) == (True, False)
    assert _staged(backend) == {"workflow.max_rounds": 6}
    assert _max_rounds(backend) == 4


@pytest.mark.parametrize("accept", [True, False])
def test_a_name_given_in_its_stored_and_its_served_form_is_settled_once(
    backend: BackendService, client: TestClient, accept: bool
) -> None:
    token = _stage_legacy(backend, {"workflow.max_rounds": 6, _BAD_KEY: 1})

    answer = _resolve(
        client,
        accept=accept,
        edit_token=token,
        paths=["workflow.max_rounds", _SERVED_MAX_ROUNDS],
    )

    assert answer["ok"] is True
    operation = "accept_config_edit" if accept else "reject_config_edit"
    assert _dispositions(backend) == [(operation, "workflow.max_rounds")]
    assert _staged(backend) == {_BAD_KEY: 1}


def test_a_quoted_name_is_not_staged_where_no_staged_key_holds_invalid_unicode(
    backend: BackendService, client: TestClient
) -> None:
    _stage(backend, {"workflow.max_rounds": 6})

    assert _resolve(
        client, accept=True, edit_token=_token(client), paths=[_SERVED_MAX_ROUNDS]
    ) == {
        "ok": False,
        "errors": [STAGED_PATHS_NOT_STAGED.format(paths=_SERVED_MAX_ROUNDS)],
    }
    assert _max_rounds(backend) == 4
    assert _staged(backend) == {"workflow.max_rounds": 6}


# --- the attention items ----------------------------------------------------------------


def test_after_a_partial_resolve_the_inbox_lists_each_remaining_setting_with_the_new_token(
    backend: BackendService, client: TestClient
) -> None:
    _stage(
        backend,
        {"workflow.max_rounds": 6, "workflow.full_auto": True, "workflow.auto_target": True},
    )
    shown = _token(client)

    assert _resolve(
        client, accept=False, edit_token=shown, paths=["workflow.full_auto"]
    )["ok"] is True

    token = _token(client)
    assert token != shown
    items = _attention_items(client)
    assert sorted(item["id"] for item in items) == [
        "config_pending_edit:workflow.auto_target",
        "config_pending_edit:workflow.max_rounds",
    ]
    assert [item["meta"]["edit_token"] for item in items] == [token, token]


def test_the_attention_item_says_the_proposal_is_not_in_effect_until_accepted(
    backend: BackendService, client: TestClient
) -> None:
    _stage(backend, {"workflow.max_rounds": 6})

    [item] = _attention_items(client)

    assert item["body"] == (
        "An agent proposes changing workflow.max_rounds. It is not in effect until you accept it."
    )


# --- the store's clear ------------------------------------------------------------------


def test_the_clear_refuses_paths_with_an_accept_and_a_bare_string_for_paths(
    backend: BackendService,
) -> None:
    _stage(backend, {"workflow.max_rounds": 6, "workflow.full_auto": True})

    with pytest.raises(ValidationError):
        backend.store.clear_pending_config_edit(
            accepted=True, actor="human", paths=["workflow.max_rounds"]
        )
    with pytest.raises(ValidationError):
        backend.store.clear_pending_config_edit(
            accepted=False, actor="human", paths="workflow.max_rounds"
        )

    assert _staged(backend) == {"workflow.max_rounds": 6, "workflow.full_auto": True}
    assert _dispositions(backend) == []


def test_a_reject_whose_named_setting_was_taken_before_its_clear_is_answered_not_staged(
    backend: BackendService, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another engine of the project takes the named setting between this
    reject's read and its clear. Fails where the clear's answer is passed
    over: the reject is answered ``ok`` though it discarded nothing."""
    _stage(backend, {"workflow.max_rounds": 6, "workflow.full_auto": True})
    clear = backend.store.clear_pending_config_edit
    before_clear: tuple[int, list[tuple[str, str]]] | None = None

    def taken_meanwhile(**kwargs: Any) -> Any:
        nonlocal before_clear
        clear(accepted=False, actor="human", paths=["workflow.max_rounds"])
        before_clear = (settings_revision(backend), _dispositions(backend))
        return clear(**kwargs)

    monkeypatch.setattr(backend.store, "clear_pending_config_edit", taken_meanwhile)

    assert _resolve(client, accept=False, paths=["workflow.max_rounds"]) == {
        "ok": False,
        "errors": [STAGED_PATHS_NOT_STAGED.format(paths="workflow.max_rounds")],
    }
    assert _staged(backend) == {"workflow.full_auto": True}
    assert (settings_revision(backend), _dispositions(backend)) == before_clear
    assert _dispositions(backend) == [("reject_config_edit", "workflow.max_rounds")]


# --- the judging order ------------------------------------------------------------------


@pytest.mark.parametrize("accept", [True, False])
@pytest.mark.parametrize("paths", [[], "workflow.max_rounds", ["workflow.auto_target"]])
def test_a_stale_token_is_judged_before_the_paths(
    backend: BackendService, client: TestClient, accept: bool, paths: Any
) -> None:
    _stage(backend, {"workflow.max_rounds": 6})
    shown = _token(client)
    _stage(backend, {"workflow.max_rounds": 7})

    assert _resolve(client, accept=accept, edit_token=shown, paths=paths) == {
        "ok": False,
        "errors": [STAGED_SETTINGS_CHANGED],
    }
    assert _staged(backend) == {"workflow.max_rounds": 7}


def test_every_earlier_refusal_is_judged_before_the_paths(
    backend: BackendService, client: TestClient
) -> None:
    assert _resolve(client, accept=True, edit_token="stale", paths=[]) == {
        "ok": False,
        "errors": ["No pending config edit to resolve."],
    }
    _stage(backend, {"workflow.max_rounds": 6})

    assert _resolve(client, accept=False, edit_token=5, paths=[]) == {
        "ok": False,
        "errors": [EDIT_TOKEN_NOT_TEXT],
    }
    assert _resolve(client, accept=True, paths=[]) == {
        "ok": False,
        "errors": [STAGED_SETTINGS_ACCEPT_UNNAMED],
    }
    assert _resolve(
        client, accept=True, edit_token=_token(client), paths=["workflow.auto_target", 5]
    ) == {"ok": False, "errors": [STAGED_PATHS_NOT_A_LIST]}
    assert _staged(backend) == {"workflow.max_rounds": 6}
