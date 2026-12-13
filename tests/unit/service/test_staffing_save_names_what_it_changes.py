"""`POST /settings/staff` adds, changes and removes members, applied onto the
roster as it stands (`daemon-api-contract.md` §Settings And Guidance, §Project
Settings).

A member of `staff` whose `uid` the roster carries sets the fields it carries
on that member, which keeps its place, its `uid` and its other fields;
`model: null` and `effort: null` are the value none, and `null` in another
field is the field not carried. One whose `uid` none carries, or that has
none, is added as it is sent, a main after the last main and a subagent at
the end. `remove` names members by `uid`. A
member the body names in neither stays. The roster that results is refused
with every error of the composer's staff plan, the main-staffing guards, and a
role held by two enabled main members. `update_staff_setting` stays the
whole-roster setter a sharing install uses.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.logging import read_log_records
from openphysics.service import BackendService

_JOINT_MAIN = "00000000-0000-4000-8000-000000000001"
_CALCULATOR = "00000000-0000-4000-8000-000000000005"


@pytest.fixture()
def client(project_root: Path) -> tuple[BackendService, TestClient]:
    backend = BackendService(project_root)
    backend.initialize_project()
    return backend, TestClient(create_app(service=backend))


def _roster(backend: BackendService) -> list[dict[str, Any]]:
    return list(backend.store.load_config()["staff"])


def _uids(backend: BackendService) -> list[str]:
    return [member.get("uid") for member in _roster(backend)]


def _member(backend: BackendService, uid: str) -> dict[str, Any]:
    return next(member for member in _roster(backend) if member.get("uid") == uid)


def _post(http: TestClient, body: Any) -> Any:
    return http.post("/settings/staff", json=body)


def _set_roster(backend: BackendService, roster: list[Any]) -> None:
    """A roster as another writer left it, past the route's checks."""
    backend.store.update_staff_roster(lambda _roster: list(roster))


def _subagent(uid: str | None, roles: list[str], **fields: Any) -> dict[str, Any]:
    member = {"slot": "subagent", "enabled": True, "roles": roles, "model": None, "effort": None}
    if uid is not None:
        member["uid"] = uid
    return {**member, **fields}


def test_a_member_named_keeps_its_place_and_sets_the_fields_it_carries(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    before = _uids(backend)
    stored = _with_member_patched(backend, effort="high")
    named = _subagent(_CALCULATOR, ["calculator"], model="opus")
    del named["effort"]

    response = _post(http, {"staff": [named]})

    assert response.status_code == 200, response.text
    assert _uids(backend) == before
    assert _member(backend, _CALCULATOR) == {**stored, **named, "effort": "high"}


def test_a_body_naming_one_member_leaves_a_member_another_writer_added(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    added = _subagent("added-meanwhile", ["calculator", "coder"])
    _set_roster(backend, [*_roster(backend), added])

    response = _post(http, {"staff": [_subagent(_CALCULATOR, ["calculator"], model="opus")]})

    assert response.status_code == 200, response.text
    assert _member(backend, "added-meanwhile") == added
    assert _member(backend, _CALCULATOR)["model"] == "opus"


def test_remove_takes_out_the_members_it_names_and_passes_over_an_unknown_uid(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    before = _uids(backend)

    response = _post(http, {"remove": [_CALCULATOR, "unknown"]})

    assert response.status_code == 200, response.text
    assert _uids(backend) == [uid for uid in before if uid != _CALCULATOR]


def test_a_new_subagent_goes_to_the_end_and_a_member_without_a_uid_is_given_a_uuid4(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    before = _uids(backend)

    response = _post(
        http,
        {"staff": [_subagent(None, ["calculator", "coder"]), _subagent(" pair ", ["coder", "writer"])]},
    )

    assert response.status_code == 200, response.text
    after = _uids(backend)
    assert after[: len(before)] == before
    minted, given = after[len(before):]
    assert uuid.UUID(minted).version == 4
    assert given == "pair"


def test_a_new_main_lands_after_the_last_main_or_first_where_there_is_none(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    split = [
        {"uid": "main-orchestrator", "slot": "main", "enabled": True, "roles": ["orchestrator"]},
        {"uid": "main-assistant", "slot": "main", "enabled": True, "roles": ["assistant"]},
    ]
    response = _post(http, {"staff": split, "remove": [_JOINT_MAIN]})
    assert response.status_code == 200, response.text
    assert _uids(backend)[:2] == ["main-orchestrator", "main-assistant"]

    _set_roster(backend, [_subagent("sub", ["calculator"]), *_roster(backend)[:2]])
    response = _post(
        http,
        {
            "staff": [{"uid": "joint", "slot": "main", "enabled": True,
                       "roles": ["orchestrator", "assistant"]}],
            "remove": ["main-orchestrator", "main-assistant"],
        },
    )
    assert response.status_code == 200, response.text
    assert _uids(backend) == ["joint", "sub"]


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"staff": {"uid": "x"}}, "staff must be a list of members."),
        ({"staff": ["x"]}, "staff must be a list of members."),
        ({"remove": "x"}, "remove must be a list of member uids."),
        ({"remove": [3]}, "remove must be a list of member uids."),
        ({"staff": [{"uid": 3, "slot": "subagent", "roles": ["coder"]}]}, "A member's uid must be a string."),
        (
            {"staff": [_subagent(_CALCULATOR, ["calculator"])], "remove": [f" {_CALCULATOR}"]},
            f"Member {_CALCULATOR} is both saved and removed.",
        ),
        (
            {"staff": [_subagent("twice", ["coder", "writer"]), _subagent("twice ", ["coder"])]},
            "Member twice appears twice.",
        ),
        ([_subagent("bare", ["coder"])], "payload must be an object."),
        ({"staff": [_subagent("odd", ["coder"], slot=1)]}, "Member odd: slot must be text."),
        ({"staff": [_subagent("odd", ["coder"], slot=["main"])]}, "Member odd: slot must be text."),
        ({"staff": [_subagent("odd", "coder")]}, "Member odd: roles must be a list of text."),
        ({"staff": [_subagent("odd", [1])]}, "Member odd: roles must be a list of text."),
        ({"staff": [_subagent("odd", [["coder"]])]}, "Member odd: roles must be a list of text."),
        ({"staff": [_subagent("odd", ["coder"], enabled="false")]}, "Member odd: enabled must be true or false."),
        ({"staff": [_subagent("odd", ["coder"], enabled=0)]}, "Member odd: enabled must be true or false."),
        ({"staff": [_subagent("odd", ["coder"], model=5)]}, "Member odd: model must be text."),
        ({"staff": [_subagent("odd", ["coder"], effort=["high"])]}, "Member odd: effort must be text."),
        (
            {"staff": [_subagent("fine", ["coder", "writer"]), _subagent(None, ["coder"], slot=["main"])]},
            "The member at index 1: slot must be text.",
        ),
        ({"staff": [_subagent(" ", [1])]}, "The member at index 0: roles must be a list of text."),
        ({"staff": [_subagent(None, ["coder"], enabled="yes")]}, "The member at index 0: enabled must be true or false."),
        ({"staff": [_subagent(None, ["coder"], model={"id": "opus"})]}, "The member at index 0: model must be text."),
        ({"staff": [_subagent(None, ["coder"], effort=3)]}, "The member at index 0: effort must be text."),
    ],
)
def test_each_refusal_of_the_body_writes_nothing(
    client: tuple[BackendService, TestClient], body: Any, detail: str
) -> None:
    backend, http = client
    before = _written_state(backend)
    response = _post(http, body)
    assert (response.status_code, response.json()["detail"]) == (400, detail)
    assert _written_state(backend) == before


def _written_state(backend: BackendService) -> tuple[Any, ...]:
    """The file's bytes and the two revisions a roster write moves."""
    revisions = backend.store.get_revision_snapshot()
    return (
        backend.paths.config_path.read_bytes(),
        revisions.get("settings"),
        revisions.get("staffing"),
    )


@pytest.mark.parametrize(
    ("main_roles", "detail"),
    [
        (
            ["orchestrator", "assistant", "calculator"],
            "Role 'calculator' is not a main-agent role and may not be staffed on the "
            "main slot; staff it as a subagent.",
        ),
        (["assistant"], "Staff configuration must include the Orchestrator on a main slot."),
    ],
)
def test_the_main_staffing_guard_refuses_through_the_route(
    client: tuple[BackendService, TestClient], main_roles: list[str], detail: str
) -> None:
    backend, http = client
    before = _written_state(backend)

    response = _post(
        http, {"staff": [{"uid": _JOINT_MAIN, "slot": "main", "enabled": True, "roles": main_roles}]}
    )

    assert (response.status_code, response.json()["detail"]) == (400, detail)
    assert _written_state(backend) == before


def test_a_member_named_by_a_uid_with_white_space_round_it_is_laid_over_in_its_place(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    before = _uids(backend)

    response = _post(http, {"staff": [_subagent(f"  {_CALCULATOR}\t", ["calculator"], model="opus")]})

    assert response.status_code == 200, response.text
    assert _uids(backend) == before
    assert _member(backend, _CALCULATOR)["model"] == "opus"


def test_a_stored_uid_with_white_space_round_it_is_found_by_the_bodys_uid(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    roster = _roster(backend)
    place = _uids(backend).index(_CALCULATOR)
    padded = [*roster[:place], {**roster[place], "uid": f" {_CALCULATOR}\t"}, *roster[place + 1:]]
    _set_roster(backend, padded)

    response = _post(http, {"staff": [_subagent(_CALCULATOR, ["calculator"], model="opus")]})

    assert response.status_code == 200, response.text
    after = _roster(backend)
    assert len(after) == len(roster)
    assert [after[place]["roles"], after[place]["model"]] == [["calculator"], "opus"]
    assert after[:place] + after[place + 1:] == roster[:place] + roster[place + 1:]


def test_remove_takes_out_a_stored_member_whose_uid_has_white_space_round_it(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    roster = _roster(backend)
    place = _uids(backend).index(_CALCULATOR)
    padded = [*roster[:place], {**roster[place], "uid": f" {_CALCULATOR}\t"}, *roster[place + 1:]]
    _set_roster(backend, padded)

    response = _post(http, {"remove": [_CALCULATOR]})

    assert response.status_code == 200, response.text
    assert _roster(backend) == roster[:place] + roster[place + 1:]


def test_null_in_model_and_effort_is_none_and_null_in_enabled_is_the_key_left_out(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    _with_member_patched(backend, model="opus", effort="high")

    response = _post(http, {"staff": [_subagent(_CALCULATOR, ["calculator"], enabled=None)]})

    assert response.status_code == 200, response.text
    assert _member(backend, _CALCULATOR) == {
        "uid": _CALCULATOR, "slot": "subagent", "enabled": True, "roles": ["calculator"],
        "model": None, "effort": None,
    }


def test_stored_members_of_one_uid_are_repaired_by_naming_it(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    roster = _roster(backend)
    _set_roster(
        backend,
        [*roster[:2], _subagent("twin", ["calculator", "coder"]), *roster[2:],
         _subagent("twin", ["coder", "writer"])],
    )

    response = _post(http, {"staff": [_subagent("twin", ["coder", "writer"], model="opus")]})

    assert response.status_code == 200, response.text
    assert _roster(backend) == [
        *roster[:2], _subagent("twin", ["coder", "writer"], model="opus"), *roster[2:]
    ]


def test_a_stored_entry_that_is_no_mapping_is_dropped(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    roster = _roster(backend)
    _set_roster(backend, [*roster[:3], "a stray line", *roster[3:]])

    response = _post(http, {})

    assert response.status_code == 200, response.text
    assert _roster(backend) == roster


def test_a_generated_name_another_member_carries_takes_a_suffix(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    roster = _roster(backend)
    place = len(roster)
    holder = _subagent(f"member-{place}", ["calculator", "coder"])
    unnamed = {"slot": "subagent", "enabled": True, "roles": ["coder", "writer"]}
    _set_roster(backend, [*roster, unnamed, holder])

    response = _post(http, {})

    assert response.status_code == 200, response.text
    assert _uids(backend)[place:] == [f"member-{place}-2", f"member-{place}"]


def test_a_generated_name_whose_first_suffix_is_carried_takes_the_next(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    roster = _roster(backend)
    place = len(roster)
    unnamed = {"slot": "subagent", "enabled": True, "roles": ["coder", "writer"]}
    holders = [
        _subagent(f"member-{place}-2", ["calculator", "coder"]),
        _subagent(f"member-{place}", ["calculator", "writer"]),
    ]
    _set_roster(backend, [*roster, unnamed, *holders])

    response = _post(http, {})

    assert response.status_code == 200, response.text
    assert _uids(backend)[place:] == [f"member-{place}-3", f"member-{place}-2", f"member-{place}"]


def test_a_stored_slot_that_is_no_text_is_answered_by_the_composers_diagnostic(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    _set_roster(backend, [*_roster(backend), _subagent("odd", ["coder", "writer"], slot=["subagent"])])
    before = _written_state(backend)

    response = _post(http, {})

    assert (response.status_code, response.json()["detail"]) == (
        400,
        "Staff entry 'odd' has invalid slot ['subagent']; expected 'main' or 'subagent'.",
    )
    assert _written_state(backend) == before


def test_a_stored_main_with_a_role_that_is_no_text_is_answered_by_the_guard(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    roster = _roster(backend)
    main = {"uid": _JOINT_MAIN, "slot": "main", "enabled": True, "roles": [["orchestrator"], "assistant"]}
    _set_roster(backend, [main, *roster[1:]])
    before = _written_state(backend)

    response = _post(http, {})

    assert response.status_code == 400
    lines = response.json()["detail"].split("\n")
    assert f"Staff entry '{_JOINT_MAIN}' references unknown role '['orchestrator']'." in lines
    assert (
        "Role ['orchestrator'] is not a main-agent role and may not be staffed on the "
        "main slot; staff it as a subagent."
    ) in lines
    assert _written_state(backend) == before


def test_a_stored_main_whose_roles_is_no_list_is_answered_by_the_composer_and_the_guard(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    roster = _roster(backend)
    _set_roster(backend, [{"uid": _JOINT_MAIN, "slot": "main", "enabled": True, "roles": 5}, *roster[1:]])
    before = _written_state(backend)

    response = _post(http, {})

    assert response.status_code == 400
    lines = response.json()["detail"].split("\n")
    assert f"Staff entry '{_JOINT_MAIN}' must have a non-empty 'roles' list." in lines
    assert "Staff configuration must include the Orchestrator on a main slot." in lines
    assert _written_state(backend) == before


def test_a_key_the_body_does_not_declare_is_refused(
    client: tuple[BackendService, TestClient],
) -> None:
    _backend, http = client
    response = _post(http, {"staff": [], "roster": []})
    assert response.status_code == 400
    assert "Unknown key(s) for this endpoint: 'roster'" in response.json()["detail"]


def test_a_roster_the_composer_refuses_is_refused_with_every_error_a_line_each(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    before = _written_state(backend)

    response = _post(
        http,
        {"staff": [
            _subagent("critic", ["calculator-critic"]),
            _subagent("ghost", ["no-such-role"]),
        ]},
    )

    assert response.status_code == 400
    lines = response.json()["detail"].split("\n")
    assert len(lines) == 2
    assert "calculator-critic" in lines[0] and "may not be staffed directly" in lines[0]
    assert lines[1] == "Staff entry 'ghost' references unknown role 'no-such-role'."
    assert _written_state(backend) == before
    assert [
        record["context"]["exception_type"]
        for record in read_log_records(backend.paths)
        if record["event"] == "store_write_failed"
    ] == []


def test_a_main_named_from_before_a_switch_is_refused(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    before = backend.paths.config_path.read_bytes()

    response = _post(
        http,
        {"staff": [{"uid": "main-orchestrator", "slot": "main", "enabled": True,
                    "roles": ["orchestrator"]}]},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Role orchestrator is held by two enabled main members."
    assert backend.paths.config_path.read_bytes() == before


def test_a_stored_member_without_a_uid_is_named_alike_at_every_attempt_and_removed_by_it(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    roster = _roster(backend)
    # A member with no uid and a second fault, as a hand edit could leave it.
    _set_roster(backend, [*roster, {"slot": "subagent", "enabled": True, "roles": ["no-such-role"]}])
    name = f"member-{len(roster)}"

    for _attempt in range(2):
        response = _post(http, {"staff": [_subagent(_CALCULATOR, ["calculator"], model="opus")]})
        assert response.status_code == 400
        assert response.json()["detail"] == (
            f"Staff entry '{name}' references unknown role 'no-such-role'."
        )

    response = _post(http, {"remove": [name]})
    assert response.status_code == 200, response.text
    assert _roster(backend) == roster


def test_a_stored_member_without_a_uid_is_repaired(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    roster = _roster(backend)
    unnamed = {key: value for key, value in roster[-1].items() if key != "uid"}
    _set_roster(backend, [*roster[:-1], unnamed])

    response = _post(http, {})

    assert response.status_code == 200, response.text
    assert _roster(backend) == [*roster[:-1], {**unnamed, "uid": f"member-{len(roster) - 1}"}]


def test_the_save_recomposes_before_it_answers(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    root = backend.paths.root
    assert http.post("/skills/compose", json={}).json()["ok"] is True
    # The first recompose of a process only primes the derivation memo.
    assert http.post("/settings/workflow", json={"max_rounds": 5}).status_code == 200

    response = _post(http, {"staff": [_subagent(_CALCULATOR, ["calculator"], model="fable")]})

    assert response.status_code == 200, response.text
    agent = root / ".claude" / "agents" / "openphysics-calculator.md"
    assert "model: fable" in agent.read_text(encoding="utf-8").splitlines()


def test_the_whole_roster_setter_a_sharing_install_uses_still_sets_the_whole_roster(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, _http = client
    roster = [
        {"uid": _JOINT_MAIN, "slot": "main", "enabled": True, "roles": ["orchestrator", "assistant"]},
        _subagent("only", ["calculator"]),
    ]
    backend.update_staff_setting(roster)
    assert _roster(backend) == roster


# --- a member's save sets the fields it carries -------------------------------


def _with_member_patched(backend: BackendService, **fields: Any) -> dict[str, Any]:
    """The calculator member as another writer left it since the caller's read."""
    backend.patch_staff_setting({"calculator": fields})
    return _member(backend, _CALCULATOR)


def test_a_body_with_effort_alone_keeps_the_model_another_writer_set(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    stored = _with_member_patched(backend, model="opus")

    response = _post(http, {"staff": [{"uid": _CALCULATOR, "effort": "high"}]})

    assert response.status_code == 200, response.text
    assert _member(backend, _CALCULATOR) == {**stored, "model": "opus", "effort": "high"}


def test_model_null_unsets_the_model(client: tuple[BackendService, TestClient]) -> None:
    backend, http = client
    stored = _with_member_patched(backend, model="opus", effort="high")

    response = _post(http, {"staff": [{"uid": _CALCULATOR, "model": None}]})

    assert response.status_code == 200, response.text
    assert _member(backend, _CALCULATOR) == {**stored, "model": None}


@pytest.mark.parametrize("enabled", ["left out", None])
def test_enabled_left_out_or_null_keeps_a_stored_false(
    client: tuple[BackendService, TestClient], enabled: Any
) -> None:
    backend, http = client
    assert _post(http, {"staff": [{"uid": _CALCULATOR, "enabled": False}]}).status_code == 200
    body = {"uid": _CALCULATOR, "model": "opus"}
    if enabled != "left out":
        body["enabled"] = enabled

    response = _post(http, {"staff": [body]})

    assert response.status_code == 200, response.text
    assert _member(backend, _CALCULATOR)["enabled"] is False
    assert _member(backend, _CALCULATOR)["model"] == "opus"


def test_a_body_of_the_uid_alone_changes_nothing_and_moves_no_revision(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    before = _written_state(backend)

    response = _post(http, {"staff": [{"uid": _CALCULATOR}]})

    assert response.status_code == 200, response.text
    assert _written_state(backend) == before


def test_slot_null_and_roles_null_keep_the_stored_values(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    stored = _member(backend, _CALCULATOR)

    response = _post(http, {"staff": [{"uid": _CALCULATOR, "slot": None, "roles": None, "model": "opus"}]})

    assert response.status_code == 200, response.text
    assert _member(backend, _CALCULATOR) == {**stored, "model": "opus"}


@pytest.mark.parametrize(
    ("fields", "detail"),
    [
        (
            {"roles": ["calculator-critic"]},
            "Role 'calculator-critic' is a Critic and may not be staffed directly",
        ),
        (
            {"slot": "main"},
            "Role 'calculator' is not a main-agent role and may not be staffed on the "
            "main slot; staff it as a subagent.",
        ),
    ],
)
def test_a_member_given_another_slot_or_roles_is_judged_on_the_roster_that_results(
    client: tuple[BackendService, TestClient], fields: dict[str, Any], detail: str
) -> None:
    backend, http = client
    before = _written_state(backend)

    response = _post(http, {"staff": [{"uid": _CALCULATOR, **fields}]})

    assert response.status_code == 400
    assert detail in response.json()["detail"]
    assert _written_state(backend) == before


def test_of_several_stored_members_of_one_uid_the_first_is_laid_over(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    roster = _roster(backend)
    first = _subagent("twin", ["calculator", "coder"], effort="low")
    _set_roster(backend, [*roster[:2], first, *roster[2:], _subagent("twin", ["coder", "writer"])])

    response = _post(http, {"staff": [{"uid": "twin", "model": "opus"}]})

    assert response.status_code == 200, response.text
    assert _roster(backend) == [*roster[:2], {**first, "model": "opus"}, *roster[2:]]


def test_a_stored_member_with_no_uid_is_laid_over_by_the_name_the_route_gives_it(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    roster = _roster(backend)
    unnamed = {key: value for key, value in roster[-1].items() if key != "uid"}
    _set_roster(backend, [*roster[:-1], unnamed])
    name = f"member-{len(roster) - 1}"

    response = _post(http, {"staff": [{"uid": name, "model": "opus"}]})

    assert response.status_code == 200, response.text
    assert _roster(backend)[-1] == {**unnamed, "model": "opus", "uid": name}


def test_a_member_with_no_stored_twin_is_stored_as_sent_and_enabled_null_reads_enabled(
    client: tuple[BackendService, TestClient],
) -> None:
    """A guard since the second fix round of the stage's first part."""
    backend, http = client
    sent = {"uid": "pair", "slot": "subagent", "roles": ["coder", "writer"], "model": "opus"}

    response = _post(http, {"staff": [{**sent, "enabled": None}]})

    assert response.status_code == 200, response.text
    assert _member(backend, "pair") == sent


def test_a_body_naming_a_member_stored_with_white_space_round_its_uid_changes_nothing(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    roster = _roster(backend)
    place = _uids(backend).index(_CALCULATOR)
    padded = {**roster[place], "uid": f" {_CALCULATOR}\t"}
    _set_roster(backend, [*roster[:place], padded, *roster[place + 1:]])
    before = _written_state(backend)

    response = _post(http, {"staff": [{"uid": _CALCULATOR}]})

    assert response.status_code == 200, response.text
    assert _written_state(backend) == before
    assert _roster(backend)[place] == padded


def test_a_merge_the_composer_refuses_writes_nothing(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    before = _written_state(backend)

    response = _post(http, {"staff": [{"uid": _CALCULATOR, "roles": ["no-such-role"]}]})

    assert response.status_code == 400
    assert response.json()["detail"] == (
        f"Staff entry '{_CALCULATOR}' references unknown role 'no-such-role'."
    )
    assert _written_state(backend) == before


def test_a_roster_past_the_nesting_bound_takes_a_save_that_does_not_touch_the_deep_member(
    client: tuple[BackendService, TestClient],
) -> None:
    """A guard beside the bound's own tests: the bound reads the body."""
    backend, http = client
    deep: Any = "leaf"
    for _level in range(150):
        deep = [deep]
    _set_roster(backend, [*_roster(backend), _subagent("deep", ["coder", "writer"], note=deep)])
    member = {**_member(backend, _CALCULATOR), "model": "opus"}

    response = _post(http, {"staff": [member]})

    assert response.status_code == 200, response.text
    assert _member(backend, _CALCULATOR)["model"] == "opus"
    assert _member(backend, "deep")["note"] == deep
