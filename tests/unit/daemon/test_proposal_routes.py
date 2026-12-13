"""The proposal vestibule's human half over HTTP.

Proposing is MCP-only by design — the daemon carries the *disposition*: the
listing the inbox card reads, and the accept/reject gate. Both dispositions are
human-exclusive, so neither takes an actor.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService


@pytest.fixture()
def initialized(project_root: Path) -> tuple[BackendService, TestClient]:
    backend = BackendService(project_root)
    backend.initialize_project()
    return backend, TestClient(create_app(service=backend))


def _node(backend: BackendService, label: str, **overrides) -> None:
    payload = {
        "description": "d",
        "content": "c",
        "variables_introduced": [],
        "variables_used": [],
        "assumptions": [],
    }
    payload.update(overrides)
    backend.store.store_node(label=label, actor="human", **payload)


def _change_rows(backend: BackendService, operation: str) -> list[dict]:
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        conn.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM change_log WHERE operation = ? ORDER BY id",
                (operation,),
            )
        ]


def test_listing_returns_the_pending_queue_as_a_plain_list(initialized) -> None:
    backend, client = initialized
    _node(backend, "A", content="original")
    backend.store.propose_node_edit(
        label="A", content="corrected", rationale="sign flip", proposer="calculator"
    )

    response = client.get("/proposals")

    assert response.status_code == 200, response.text
    (entry,) = response.json()
    assert entry["subject"] == "A"
    assert entry["subject_kind"] == "node"
    assert entry["proposer"] == "calculator"
    assert entry["stale"] is False
    assert entry["proposed"] == {"content": "corrected"}
    assert entry["current"] == {"content": "original"}


def test_the_empty_queue_is_an_empty_list(initialized) -> None:
    _, client = initialized
    assert client.get("/proposals").json() == []


def test_accept_applies_the_edit_and_returns_the_subject(initialized) -> None:
    backend, client = initialized
    _node(backend, "A", content="original")
    proposal = backend.store.propose_node_edit(
        label="A", content="corrected", rationale="sign flip"
    )

    response = client.post(f"/proposal/{proposal['id']}/accept")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["node"]["label"] == "A"
    assert body["node"]["content"] == "corrected"
    assert client.get("/proposals").json() == []


def test_accept_is_recorded_as_the_users_own_edit(initialized) -> None:
    """A supplied actor is refused, and a valid acceptance is recorded as human."""
    backend, client = initialized
    _node(backend, "A")
    proposal = backend.store.propose_node_edit(
        label="A", content="corrected", rationale="r", proposer="coder"
    )

    response = client.post(
        f"/proposal/{proposal['id']}/accept", json={"actor": "agent"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["ok"] is False
    assert _change_rows(backend, "accept_edit_proposal") == []
    assert client.post(f"/proposal/{proposal['id']}/accept", json={}).json()["ok"] is True
    accepted = _change_rows(backend, "accept_edit_proposal")
    assert [row["actor"] for row in accepted] == ["human"]
    assert accepted[0]["reason"] == "coder"


def test_reject_takes_an_optional_reason(initialized) -> None:
    backend, client = initialized
    _node(backend, "A", content="original")
    first = backend.store.propose_node_edit(label="A", content="x", rationale="r1")
    second = backend.store.propose_node_edit(label="A", description="d2", rationale="r2")

    with_reason = client.post(
        f"/proposal/{first['id']}/reject", json={"reason": "the original is right"}
    )
    without_reason = client.post(f"/proposal/{second['id']}/reject")

    assert with_reason.status_code == 200, with_reason.text
    assert with_reason.json() == {
        "ok": True,
        "proposal_id": first["id"],
        "subject_kind": "node",
        "subject": "A",
        "rejected": True,
    }
    assert without_reason.status_code == 200, without_reason.text
    assert backend.store.get_node("A").node.content == "original"
    assert [row["reason"] for row in _change_rows(backend, "reject_edit_proposal")] == [
        "the original is right",
        None,
    ]


@pytest.mark.parametrize("action", ["accept", "reject"])
def test_a_missing_proposal_answers_in_the_error_envelope(
    initialized, action: str
) -> None:
    _, client = initialized

    response = client.post(f"/proposal/404/{action}")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert "404" in body["errors"][0]["message"]


def test_a_stale_accept_answers_in_the_error_envelope(initialized) -> None:
    backend, client = initialized
    _node(backend, "A", content="original")
    proposal = backend.store.propose_node_edit(
        label="A", content="proposed", rationale="r"
    )
    backend.store.store_node(
        label="A", content="the user got there first", actor="human", may_update=True
    )

    response = client.post(f"/proposal/{proposal['id']}/accept")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert "re-propose" in body["errors"][0]["message"]
    # The refusal left the row for the proposer to re-issue against.
    assert len(client.get("/proposals").json()) == 1


def test_a_non_integer_proposal_id_is_rejected_by_the_route(initialized) -> None:
    _, client = initialized
    assert client.post("/proposal/not-an-id/accept").status_code == 422


def test_the_graph_payload_carries_pending_proposal_ids(initialized) -> None:
    backend, client = initialized
    _node(backend, "A")
    _node(backend, "B")
    backend.store.store_prenode(label_stem="HUSK", description="d", content="c")
    first = backend.store.propose_node_edit(label="A", content="x", rationale="r")["id"]
    second = backend.store.propose_node_edit(label="A", description="d2", rationale="r")["id"]
    third = backend.store.propose_node_edit(
        label="draft:HUSK", content="y", rationale="r"
    )["id"]

    nodes = {node["label"]: node for node in client.get("/graph").json()["nodes"]}

    assert nodes["A"]["pending_proposals"] == [first, second]
    assert nodes["draft:HUSK"]["pending_proposals"] == [third]
    # Empty rather than absent, so the viewer needs no presence check.
    assert nodes["B"]["pending_proposals"] == []


@pytest.mark.parametrize("reason", [5, ["a", "b"], {"a": 1}, False])
def test_a_rejection_reason_must_be_text(initialized, reason) -> None:
    backend, client = initialized
    _node(backend, "A")
    proposal = backend.store.propose_node_edit(label="A", content="x", rationale="r")

    response = client.post(f"/proposal/{proposal['id']}/reject", json={"reason": reason})

    assert response.status_code == 400, (_change_rows(backend, "reject_edit_proposal"), response.text)
    assert response.json() == {"detail": "The reason must be a string."}
    assert [row["id"] for row in client.get("/proposals").json()] == [proposal["id"]]
    assert _change_rows(backend, "reject_edit_proposal") == []


def test_accept_and_clear_rolls_back_on_an_installed_replacement(initialized) -> None:
    backend, client = initialized
    _node(backend, "A")
    _node(backend, "B", content="old", dependencies=["A"])
    backend.store.flag_node(label="A", reason="upstream", actor="human")
    backend.store.flag_node(label="B", reason="own doubt", actor="human")
    proposal = backend.store.propose_node_edit(label="B", content="new", rationale="fixed")
    path = f"/proposal/{proposal['id']}/accept"
    old = client.get("/proposals").json()[0]["subject_flag_token"]
    subject = backend.store.get_node_full("B")
    events = subject.flag_history
    backend.store.apply_shared_node_assessments([{
        "uid": subject.node.uid, "flagged": 1, "flag_reason": "own doubt",
        "review_state": "unreviewed", "locked": False,
    }])
    assert backend.store.get_node_full("B").flag_history == events

    refused = client.post(path, json={"clear_flag": True, "flag_token": old}).json()
    assert refused["ok"] is False
    assert "has changed" in refused["errors"][0]["message"]
    assert backend.store.get_node("B").node.content == "old"
    assert _change_rows(backend, "accept_edit_proposal") == []

    new = client.get("/proposals").json()[0]["subject_flag_token"]
    assert new != old
    accepted = client.post(path, json={"clear_flag": True, "flag_token": new, "reason": "fixed"}).json()
    assert accepted["accept"] == "accepted"
    assert accepted["clear"] == {
        "outcome": "cleared", "flag_inherited_from": "A", "released": [], "unflagged": [], "reopened": [],
    }
    assert accepted["node"]["content"] == "new"
    assert client.get("/proposals").json() == []


@pytest.mark.parametrize("value", ["true", 1, None])
def test_proposal_accept_requires_a_boolean_clear_flag(initialized, value) -> None:
    backend, client = initialized
    _node(backend, "A", content="old")
    proposal = backend.store.propose_node_edit(label="A", content="new", rationale="fixed")
    result = client.post(f"/proposal/{proposal['id']}/accept", json={"clear_flag": value}).json()
    assert result == {"ok": False, "errors": [{"message": "clear_flag must be a boolean."}]}
    assert backend.store.get_node("A").node.content == "old"
    assert client.get("/proposals").json()[0]["id"] == proposal["id"]


@pytest.mark.parametrize("clear_flag", [False, True])
def test_proposal_accept_refuses_undeclared_keys_before_applying_the_edit(initialized, clear_flag):
    backend, client = initialized
    _node(backend, "A", content="old")
    backend.store.flag_node(label="A", reason="shown concern", actor="human")
    proposal = backend.store.propose_node_edit(label="A", content="new", rationale="fixed")
    token = client.get("/proposals").json()[0]["subject_flag_token"]
    response = client.post(
        f"/proposal/{proposal['id']}/accept",
        json={"clear_flag": clear_flag, "flag_token": token, "actor": "human"},
    ).json()
    assert response["ok"] is False
    assert "'actor'" in response["errors"][0]["message"]
    assert backend.store.get_node("A").node.content == "old"
    assert backend.store.get_node("A").node.flagged
    assert client.get("/proposals").json()[0]["id"] == proposal["id"]


def test_inherited_only_clear_is_refused_by_both_routes(initialized) -> None:
    backend, client = initialized
    _node(backend, "A")
    _node(backend, "B", content="old", dependencies=["A"])
    backend.store.flag_node(label="A", reason="upstream", actor="human")
    proposal = backend.store.propose_node_edit(label="B", dependencies=[], rationale="rewire")
    reply = client.post("/node/B/unflag")
    assert reply.status_code == 400
    assert "B inherits its flag from A" in reply.json()["detail"]
    combined = client.post(f"/proposal/{proposal['id']}/accept", json={"clear_flag": True}).json()
    assert combined["ok"] is False
    assert "B inherits its flag from A" in combined["errors"][0]["message"]
    assert backend.store.get_node("B").node.dependencies == ["A"]
