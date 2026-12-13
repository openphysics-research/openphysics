"""A clearing's reason stands on its `unflag` row.

``POST /node/{label}/unflag`` with a ``reason`` records it, trimmed, on the
`unflag` change-log row's ``reason``; a blank one or none records none. The
cleared flag's own reason stays the row's ``old_value``. An agent's clearing
and a judgment's give no reason.
"""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.mcp import graph_tools
from openphysics.service import BackendService


def _flagged(project_root) -> tuple[TestClient, BackendService]:
    backend = BackendService(project_root)
    backend.initialize_project()
    backend.store.store_node(
        label="A_NODE", actor="human", description="d", content="c",
        variables_introduced=[], variables_used=[], assumptions=[],
    )
    backend.store.flag_node(label="A_NODE", reason="sign error in (3)", actor="human")
    return TestClient(create_app(service=backend)), backend


def _unflag_rows(backend: BackendService) -> list[dict]:
    with sqlite3.connect(backend.paths.db_path) as conn:
        conn.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM change_log WHERE operation = 'unflag' ORDER BY id"
            )
        ]


def test_a_reason_given_stands_on_the_row_trimmed(project_root) -> None:
    client, backend = _flagged(project_root)

    response = client.post(
        "/node/A_NODE/unflag", json={"reason": "  the sign is fixed in (3)  "}
    )

    assert response.status_code == 200, response.text
    assert backend.store.get_node("A_NODE").node.flagged is False
    (row,) = _unflag_rows(backend)
    assert row["reason"] == "the sign is fixed in (3)"
    assert row["old_value"] == "sign error in (3)"
    assert row["actor"] == "human"
    # The node's flag history keeps the cleared flag's own reason.
    with sqlite3.connect(backend.paths.db_path) as conn:
        events = conn.execute(
            "SELECT action, reason FROM flag_history ORDER BY flag_event_id"
        ).fetchall()
    assert events == [("flagged", "sign error in (3)"), ("unflagged", "sign error in (3)")]


def test_the_detail_token_authorizes_only_that_flag_generation(project_root) -> None:
    client, backend = _flagged(project_root)
    store = backend.store
    label = "A_NODE"
    store.apply_shared_flag_events([{
        "uid": "flagev-0000000000000001", "node_id": store.get_node(label).node.uid,
        "action": "flagged", "reason": "sign error in (3)", "actor": "human",
        "author_user": "", "created_at": "2099-01-02T00:00:00Z",
    }])
    path = "/node/A_NODE"
    old = client.get(path).json()["flag_token"]
    store.flag_node(label=label, reason="separate concern", actor="human")
    store.flag_node(label=label, reason="sign error in (3)", actor="human")
    current = client.get(path).json()["flag_token"]
    assert current != old
    for token in (old, ""):
        assert client.post(f"{path}/unflag", json={"flag_token": token}).status_code == 400
    assert _unflag_rows(backend) == []
    assert client.post(f"{path}/flag", json={"reason": "otherwise valid", "flag_token": current}).status_code == 400
    response = client.post(f"{path}/unflag", json={"flag_token": current})
    assert response.status_code == 200
    assert response.json()["clear"]["outcome"] == "cleared"


@pytest.mark.parametrize(
    "body", [{"reason": "   "}, {"reason": ""}, {"reason": None}, {}, None],
    ids=["blank", "empty", "null", "absent", "no-body"]
)
def test_a_blank_or_absent_reason_records_none(project_root, body) -> None:
    client, backend = _flagged(project_root)

    response = (
        client.post("/node/A_NODE/unflag")
        if body is None
        else client.post("/node/A_NODE/unflag", json=body)
    )

    assert response.status_code == 200, response.text
    (row,) = _unflag_rows(backend)
    assert row["reason"] is None
    assert row["old_value"] == "sign error in (3)"


def test_an_agents_clearing_records_no_reason(project_root) -> None:
    _, backend = _flagged(project_root)
    backend.store.patch_config("workflow.auto_flag_clearing", True)

    graph_tools.graph_unflag_node(backend, label="A_NODE")

    assert backend.store.get_node("A_NODE").node.flagged is False
    (row,) = _unflag_rows(backend)
    assert (row["actor"], row["reason"]) == ("agent", None)


def test_a_judgments_clearing_records_no_reason(project_root) -> None:
    _, backend = _flagged(project_root)

    backend.store.judge_node(
        label="A_NODE", verdict="NOISSUE", feedback="the sign is right now", actor="human"
    )

    assert backend.store.get_node("A_NODE").node.flagged is False
    (row,) = _unflag_rows(backend)
    assert row["reason"] is None
    assert row["old_value"] == "sign error in (3)"


@pytest.mark.parametrize("reason", [5, ["a", "b"], {"a": 1}, False])
def test_an_unflag_reason_must_be_text(project_root, reason) -> None:
    client, backend = _flagged(project_root)

    response = client.post("/node/A_NODE/unflag", json={"reason": reason})

    assert response.status_code == 400, (_unflag_rows(backend), response.text)
    assert response.json() == {"detail": "The reason must be a string."}
    assert backend.store.get_node("A_NODE").node.flagged is True
    assert _unflag_rows(backend) == []



def test_a_flag_reason_must_be_text(project_root) -> None:
    client, backend = _flagged(project_root)

    response = client.post("/node/A_NODE/flag", json={"reason": 5})

    assert response.status_code == 400, response.text
    assert response.json() == {"detail": "The reason must be a string."}
    assert backend.store.get_node("A_NODE").node.flag_reason == "sign error in (3)"


def test_mcp_and_cli_refuse_an_inherited_only_clear(project_root, monkeypatch, capsys):
    import argparse
    from contextlib import nullcontext

    from openphysics import cli_node
    from openphysics.cli_client import DaemonHTTPError

    client, backend = _flagged(project_root)
    backend.store.store_node(
        label="CHILD", actor="human", description="d", content="c", dependencies=["A_NODE"],
        variables_introduced=[], variables_used=[], assumptions=[],
    )
    backend.store.update_agent_flag_clearing(True)
    message = "CHILD inherits its flag from A_NODE."
    assert message in graph_tools.graph_unflag_node(backend, label="CHILD")

    def request(endpoint, method, path, *, body):
        response = client.request(method, path, json=body)
        raise DaemonHTTPError(response.status_code, response.json()["detail"])

    monkeypatch.setattr(cli_node, "daemon_endpoint", lambda root: nullcontext())
    monkeypatch.setattr(cli_node, "request", request)
    parser = argparse.ArgumentParser()
    cli_node.add_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["node", "unflag", "CHILD", "--project-root", str(project_root)])
    assert cli_node.run(args) == 1
    assert message in capsys.readouterr().err
    assert _unflag_rows(backend) == []
