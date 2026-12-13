"""Verify ``POST /target/{id}/delete`` — the dashboard's human-exclusive
target disposal (UI/UX overhaul, plan 3b).

``active`` aside, delete is the one target write with no agent-facing
counterpart: agents propose / update target content, the human disposes. The
route returns ``{ok:true, id, label, deleted:true, dry_run:false, removes:{...}}``
on success and the standard ``{ok:false, errors:[...]}`` envelope (HTTP 200) when
the target is absent or still carries live work. ``{dry_run: true}`` answers with
the same ``removes`` inventory and writes nothing (`daemon-api-contract.md`
§Targets).
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService, targets_revision


def _initialized_client(project_root):
    backend = BackendService(project_root)
    backend.initialize_project()
    return TestClient(create_app(service=backend)), backend


def test_delete_removes_row_and_bumps_targets_revision(project_root) -> None:
    client, backend = _initialized_client(project_root)
    target_id = backend.store.target_create(label="disposable")["id"]
    before = targets_revision(backend)

    response = client.post(f"/target/{target_id}/delete")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {
        "ok": True,
        "id": target_id,
        "label": "disposable",
        "deleted": True,
        "dry_run": False,
        "removes": {"husks": [], "stages": []},
    }

    listed = client.get("/targets").json()
    assert all(row["id"] != target_id for row in listed)
    assert targets_revision(backend) > before

    deletes = [
        entry
        for entry in backend.store.get_change_log()
        if entry.target_kind == "target" and entry.operation == "delete"
    ]
    assert any(entry.target_id == target_id for entry in deletes)


def test_delete_unknown_target_returns_error_envelope(project_root) -> None:
    client, _ = _initialized_client(project_root)
    response = client.post("/target/no-such-target/delete")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert body["errors"]
    assert "not found" in str(body["errors"]).lower()


def _abandoned_husk(backend, target_id: str) -> str:
    """Emit a prenode under ``target_id`` and abandon it; returns its handle."""
    result = backend.store.store_prenode(
        label_stem="area law sketch",
        description="d",
        content="c",
        target=target_id,
        actor="human",
    )
    handle = result.draft.draft_handle
    backend.store.mark_draft_resolved(
        draft_handle=handle,
        resolution_state="abandoned",
        note="a dead end",
        actor="human",
    )
    return handle


def test_dry_run_reports_what_the_delete_removes_and_writes_nothing(
    project_root,
) -> None:
    client, backend = _initialized_client(project_root)
    target_id = backend.store.target_create(label="disposable")["id"]
    handle = _abandoned_husk(backend, target_id)
    before = targets_revision(backend)

    preview = client.post(f"/target/{target_id}/delete", json={"dry_run": True})
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["ok"] is True
    assert (body["deleted"], body["dry_run"]) == (False, True)
    assert [husk["label"] for husk in body["removes"]["husks"]] == [handle]
    assert [stage["draft_handle"] for stage in body["removes"]["stages"]] == [handle]
    # Nothing was written: the row, its husk and the revision all stand.
    assert any(row["id"] == target_id for row in client.get("/targets").json())
    assert targets_revision(backend) == before

    deleted = client.post(f"/target/{target_id}/delete", json={"dry_run": False})
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["removes"] == body["removes"]
    assert all(row["id"] != target_id for row in client.get("/targets").json())


def test_dry_run_answers_the_refusal_the_delete_would_give(project_root) -> None:
    """The dashboard confirms against the preview, so a target it cannot delete
    has to refuse the preview too rather than offering an empty confirmation."""
    client, backend = _initialized_client(project_root)
    target_id = backend.store.target_create(label="live work")["id"]
    backend.store.store_prenode(
        label_stem="open sketch",
        description="d",
        content="c",
        target=target_id,
        actor="human",
    )

    response = client.post(f"/target/{target_id}/delete", json={"dry_run": True})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is False
    assert "open prenode" in str(body["errors"])
    assert any(row["id"] == target_id for row in client.get("/targets").json())


def test_a_non_boolean_dry_run_is_a_malformed_request(project_root) -> None:
    client, backend = _initialized_client(project_root)
    target_id = backend.store.target_create(label="disposable")["id"]

    response = client.post(f"/target/{target_id}/delete", json={"dry_run": "true"})

    assert response.status_code == 400, response.text
    assert "dry_run" in response.json()["detail"]
    assert any(row["id"] == target_id for row in client.get("/targets").json())


def test_no_agent_tool_reaches_the_delete() -> None:
    """Deletion is the human's alone (`data-model.md` §Targets). Every other
    target write has an agent counterpart, so the property worth pinning is that
    no registered tool reaches the store method — not merely that none is named
    for it."""
    import inspect

    from openphysics.mcp.server import build_registry

    reaching = [
        tool_id
        for tool_id, (_, handler) in build_registry().items()
        if "target_delete" in inspect.getsource(handler)
    ]
    assert reaching == []
