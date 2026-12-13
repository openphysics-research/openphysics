"""`POST /node/{label}/delete` as the extension and the command line call it.

The route runs as the human: it deletes a verified node, answers a refusal as
HTTP 400 carrying its sentence whole, and with `dry_run: true` writes nothing
and replies with the inventory the Node Inspector's confirmation is built from
(`daemon-api-contract.md` § Graph Writes).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService

NODE_FIELDS = {"variables_introduced": [], "variables_used": [], "assumptions": []}


@pytest.fixture()
def initialized(project_root: Path) -> tuple[BackendService, TestClient]:
    backend = BackendService(project_root)
    backend.initialize_project()
    return backend, TestClient(create_app(service=backend))


def _mk(backend: BackendService, label: str, deps: tuple[str, ...] = (), *, verified: bool = True) -> None:
    backend.store.store_node(
        label=label, description=label.lower(), content=f"${label.lower()}$",
        dependencies=list(deps), actor="human", **NODE_FIELDS,
    )
    if verified:
        backend.store.judge_node(label=label, verdict="NOISSUE", feedback="stands")


def _counts(backend: BackendService) -> tuple[int, int, int]:
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        return (
            conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM dependencies").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0],
        )


def test_the_human_deletes_a_verified_node(initialized) -> None:
    backend, client = initialized
    _mk(backend, "A")
    _mk(backend, "B", ("A",))

    response = client.post("/node/A/delete", json={"repair": True})

    assert response.status_code == 200, response.text
    assert response.json() == {
        "warnings": [], "deleted_label": "A", "affected_dependents": ["B"], "affected_drafts": [],
    }
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        (actor,) = conn.execute(
            "SELECT actor FROM change_log WHERE operation = 'delete' AND target_label_snapshot = 'A'"
        ).fetchone()
    assert actor == "human"


def test_repair_delete_returns_the_open_drafts_that_lost_their_edge(initialized) -> None:
    backend, client = initialized
    _mk(backend, "A")
    target = backend.store.target_create(label="Draft author")
    for stem in ("second", "first"):
        backend.store.store_prenode(
            label_stem=stem, description="draft", content="sketch",
            dependencies=["A"], target=target["id"],
        )

    response = client.post("/node/A/delete", json={"repair": True})

    assert response.status_code == 200, response.text
    assert response.json() == {
        "warnings": [], "deleted_label": "A", "affected_dependents": [],
        "affected_drafts": ["draft:FIRST", "draft:SECOND"],
    }


def test_the_refusal_without_repair_is_a_400_carrying_its_sentence(initialized) -> None:
    backend, client = initialized
    _mk(backend, "A")
    _mk(backend, "B", ("A",))
    before = _counts(backend)

    response = client.post("/node/A/delete", json={})

    assert response.status_code == 400
    assert response.json() == {
        "detail": (
            "A has 1 dependent: B. A repair delete removes that dependency from each; the "
            "graph nodes among them lose their review pass and receive their own flag if they lack one. "
            "Nodes directly below them lose their review pass too, and "
            "verified nodes at or below them return to provisional."
        )
    }
    assert _counts(backend) == before


def test_the_dry_run_replies_with_the_inventory_and_writes_nothing(initialized) -> None:
    backend, client = initialized
    _mk(backend, "A")
    _mk(backend, "B", ("A",))
    _mk(backend, "C", ("B",))
    _mk(backend, "P", ("A",), verified=False)
    before = _counts(backend)

    response = client.post("/node/A/delete", json={"dry_run": True})

    assert response.status_code == 200, response.text
    assert response.json() == {
        "dry_run": True,
        "label": "A",
        "dependents": [{"label": "B", "status": "verified"}, {"label": "P", "status": "provisional"}],
        "downstream": 1,
    }
    assert _counts(backend) == before


def test_the_dry_run_answers_a_refusal_as_the_delete_does(initialized) -> None:
    backend, client = initialized
    _mk(backend, "SEALED")
    backend.store.lock_node(label="SEALED", actor="human")
    sentence = "SEALED is locked, and a locked node is not deleted. It has to be unlocked first."

    for body in ({"dry_run": True}, {"repair": True}):
        response = client.post("/node/SEALED/delete", json=body)
        assert (response.status_code, response.json()) == (400, {"detail": sentence})


@pytest.mark.parametrize(("key", "value"), [("repair", "false"), ("dry_run", "true")])
def test_a_flag_that_is_no_boolean_is_refused(initialized, key: str, value: str) -> None:
    backend, client = initialized
    _mk(backend, "A")
    _mk(backend, "B", ("A",))
    before = _counts(backend)

    response = client.post("/node/A/delete", json={key: value})

    assert (response.status_code, response.json()) == (400, {"detail": f"{key} must be true or false."})
    assert _counts(backend) == before
