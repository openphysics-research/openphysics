"""The routes the Project Guidance panel reads and saves through.

`GET /skills/authoring/roles` answers the role catalogue in its order, which the
panel offers an entry's audience from (`skill-authoring.md` §6.3). A
`POST /project-guidance` entry that carries `tags` sets the row's tags, an
empty list clearing them, and one that carries none keeps them
(`daemon-api-contract.md` §Settings And Guidance, `data-model.md` §Project
Guidance).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService
from openphysics.skills import load_builtin_source_library


@pytest.fixture()
def client(project_root: Path) -> tuple[BackendService, TestClient]:
    backend = BackendService(project_root)
    backend.initialize_project()
    return backend, TestClient(create_app(service=backend))


def _stored_tags(backend: BackendService) -> dict[str, list[str]]:
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        return {
            row[0]: json.loads(row[1])
            for row in conn.execute("SELECT id, tags FROM project_guidance_entries")
        }


def test_the_roles_route_answers_the_catalogue_in_its_order_in_a_project(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    assert backend.store.paths.root.joinpath(".openphysics").is_dir()
    response = http.get("/skills/authoring/roles")
    assert response.status_code == 200, response.text
    roles = response.json()
    catalogue = load_builtin_source_library().list_role_metadata()
    assert [role["role_id"] for role in roles] == [meta.role_id for meta in catalogue]
    assert [role["display_name"] for role in roles] == [meta.display_name for meta in catalogue]
    assert len(roles) == 16
    assert [role["display_order"] for role in roles] == sorted(role["display_order"] for role in roles)
    for role in roles:
        assert set(role) == {
            "role_id", "display_name", "display_order", "must_be_main", "can_orchestrate", "reviews",
        }
    assert {role["role_id"] for role in roles if role["must_be_main"]} == {"orchestrator", "assistant"}


def test_a_save_naming_tags_for_one_entry_leaves_the_others_as_stored_and_an_empty_list_clears(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    created = http.post(
        "/project-guidance",
        json={"entries": [
            {"id": "guidance-a", "enabled": True, "content": "Use natural units.",
             "tags": ["notation", "only-main"]},
            {"id": "guidance-b", "enabled": True, "content": "Cite the paper.", "tags": ["only-writer"]},
        ]},
    )
    assert created.status_code == 200, created.text

    saved = http.post(
        "/project-guidance",
        json={"entries": [
            {"id": "guidance-a", "content": "Use natural units.", "enabled": True,
             "tags": ["notation", "only-reviewer"]},
            {"id": "guidance-b", "content": "Cite the paper.", "enabled": True},
        ]},
    )
    assert saved.status_code == 200, saved.text
    assert _stored_tags(backend) == {
        "guidance-a": ["notation", "only-reviewer"],
        "guidance-b": ["only-writer"],
    }
    served = {entry["id"]: entry["tags"] for entry in saved.json()["entries"]}
    assert served == _stored_tags(backend)

    cleared = http.post(
        "/project-guidance",
        json={"entries": [
            {"id": "guidance-a", "content": "Use natural units.", "enabled": True, "tags": []},
            {"id": "guidance-b", "content": "Cite the paper.", "enabled": True, "tags": None},
        ]},
    )
    assert cleared.status_code == 200, cleared.text
    assert _stored_tags(backend) == {"guidance-a": [], "guidance-b": ["only-writer"]}


def test_a_save_naming_one_entrys_audience_keeps_its_labels_and_refuses_tags_beside_it(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    assert http.post(
        "/project-guidance",
        json={"entries": [{"id": "guidance-a", "enabled": True, "content": "Use natural units.",
                           "tags": ["notation", "only-main"]}]},
    ).status_code == 200

    saved = http.post(
        "/project-guidance", json={"entries": [{"id": "guidance-a", "audience": ["reviewer"]}]}
    )
    both = http.post(
        "/project-guidance",
        json={"entries": [{"id": "guidance-a", "tags": [], "audience": ["main"]}]},
    )

    assert saved.status_code == 200, saved.text
    assert _stored_tags(backend) == {"guidance-a": ["notation", "only-reviewer"]}
    assert (both.status_code, both.json()["detail"]) == (
        400, "Entry guidance-a: send tags or audience, not both."
    )


def test_a_save_read_before_an_agents_lesson_arrived_leaves_the_lesson(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    assert http.post(
        "/project-guidance",
        json={"entries": [{"id": "guidance-a", "enabled": True, "content": "Use natural units."}]},
    ).status_code == 200
    read = http.get("/project-guidance").json()["entries"]
    backend.store.propose_guidance_entries(
        [{"id": "lesson-1", "content": "Check the signs."}], actor="agent"
    )

    saved = http.post(
        "/project-guidance",
        json={"entries": [{**entry, "enabled": False} for entry in read]},
    )

    assert saved.status_code == 200, saved.text
    assert {entry["id"]: entry["enabled"] for entry in saved.json()["entries"]} == {
        "guidance-a": False,
        "lesson-1": False,
    }
    assert set(_stored_tags(backend)) == {"guidance-a", "lesson-1"}


def test_both_answers_carry_named_saves(client: tuple[BackendService, TestClient]) -> None:
    _backend, http = client
    read = http.get("/project-guidance")
    saved = http.post("/project-guidance", json={"entries": [{"content": "One."}]})
    for response in (read, saved):
        assert response.status_code == 200, response.text
        assert response.json()["named_saves"] is True
    assert [entry["content"] for entry in saved.json()["entries"]] == ["One."]


def test_the_save_refuses_a_key_it_does_not_declare_and_a_malformed_part(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    undeclared = http.post("/project-guidance", json={"entries": [], "replace": True})
    assert undeclared.status_code == 400
    assert "Unknown key(s) for this endpoint: 'replace'" in undeclared.json()["detail"]
    for body, detail in (
        ({"entries": "x"}, "entries must be a list of entries."),
        ({"delete": "x"}, "delete must be a list of entry ids."),
        ({"order": ["a", "a"]}, "order must be a list of entry ids, each once."),
        ([{"content": "A bare list."}], "payload must be an object."),
    ):
        response = http.post("/project-guidance", json=body)
        assert (response.status_code, response.json()["detail"]) == (400, detail)
    assert backend.store.get_project_guidance()["entries"] == []


def test_an_empty_body_changes_nothing(client: tuple[BackendService, TestClient]) -> None:
    backend, http = client
    assert http.post(
        "/project-guidance", json={"entries": [{"id": "g", "enabled": True, "content": "Kept."}]}
    ).status_code == 200
    revision = backend.store.get_revision("guidance")
    for body in ({}, {"delete": None}, {"order": None}, {"entries": None}):
        response = http.post("/project-guidance", json=body)
        assert response.status_code == 200, response.text
        assert [entry["id"] for entry in response.json()["entries"]] == ["g"]
    assert backend.store.get_revision("guidance") == revision


def test_delete_and_order_reach_the_save(client: tuple[BackendService, TestClient]) -> None:
    backend, http = client
    assert http.post(
        "/project-guidance",
        json={"entries": [
            {"id": id_, "enabled": True, "content": f"Entry {id_}."} for id_ in ("a", "b", "c")
        ]},
    ).status_code == 200

    response = http.post("/project-guidance", json={"delete": ["b"], "order": ["c"]})

    assert response.status_code == 200, response.text
    assert [entry["id"] for entry in response.json()["entries"]] == ["c", "a"]
    assert set(_stored_tags(backend)) == {"a", "c"}


def test_a_field_of_the_wrong_type_is_refused_in_words(
    client: tuple[BackendService, TestClient],
) -> None:
    backend, http = client
    assert http.post(
        "/project-guidance", json={"entries": [{"id": "a", "enabled": False, "content": "A."}]}
    ).status_code == 200
    for entry, detail in (
        ({"id": "a", "enabled": "false"}, "Entry a: enabled must be true or false."),
        ({"id": "a", "tags": [{"x": 1}]}, "Entry a: tags must be a list of text."),
        ({"id": "a", "content": 1}, "Entry a: content must be text."),
        (
            {"id": "n", "enabled": True, "content": "N.", "author_kind": ["human"]},
            "Entry n: author_kind must be text.",
        ),
        ({"content": "N.", "author_kind": {"k": 1}}, "The entry at index 0: author_kind must be text."),
    ):
        response = http.post("/project-guidance", json={"entries": [entry]})
        assert (response.status_code, response.json()["detail"]) == (400, detail)
    assert backend.store.get_project_guidance()["entries"][0]["enabled"] is False
