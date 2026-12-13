"""``GET /attention`` + ``POST /attention/ack`` — the inbox backend (#88)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService


def _client(project_root: Path) -> tuple[BackendService, TestClient]:
    service = BackendService(project_root)
    service.initialize_project()
    return service, TestClient(create_app(service=service))


def test_attention_endpoint_returns_full_list(project_root: Path) -> None:
    service, client = _client(project_root)
    service.store.store_node(label="A", description="a", content=r"$a$",
                             variables_introduced=["a"], variables_used=[], assumptions=[])
    service.store.flag_node(label="A", reason="suspect", actor="human")

    body = client.get("/attention").json()
    assert body["total"] == 1
    assert body["top_tier"] == 3
    assert body["items"][0]["id"] == "flag:A"
    assert body["counts_by_tier"] == {"3": 1}


def test_attention_ack_dismisses_fyi_item(project_root: Path) -> None:
    service, client = _client(project_root)
    service.store.propose_guidance_entries(
        [{"title": "lesson", "content": "c"}], actor="agent"
    )
    body = client.get("/attention").json()
    lesson = next(it for it in body["items"] if it["type"] == "lesson")

    acked = client.post("/attention/ack", json={"item_id": lesson["id"]}).json()
    assert not any(it["type"] == "lesson" for it in acked["items"])

    # Restore via unack.
    restored = client.post(
        "/attention/ack", json={"item_id": lesson["id"], "unack": True}
    ).json()
    assert any(it["type"] == "lesson" for it in restored["items"])
