"""A roster write is rendered before its response returns.

The daemon's write boundary recomposes synchronously for the config writes it
owns, so no response hands back a manifest the harness has not been given yet
(`daemon.py` (A), and the background reconciler (B) as the out-of-band net).
The roster reaches the harness as its agent definitions — a subagent's
`model:` and `effort:` live there — so the trigger is the `staffing` revision
rather than the method name: the member patch through `patch_config_setting`
and the staged accept through `resolve_pending_config_edit` are both roster
writes under method names the recompose set does not carry, while an ordinary
leaf patch on the same route is not one.

The client is deliberately built without the lifespan (no `with`), so the
background reconcile loop never runs and what these tests observe is the
request itself. The first recompose of a process only primes the derivation
memo (`DerivationManager.reconcile` records and returns), so each test makes
one priming write through a method the recompose set already names.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService


def _client(project_root: Path) -> tuple[TestClient, BackendService]:
    backend = BackendService(project_root)
    backend.initialize_project()
    client = TestClient(create_app(service=backend))
    # Render once so there is an agent definition to read, then prime the
    # derivation memo through a write the recompose set already names.
    assert client.post("/skills/compose", json={}).json()["ok"] is True
    assert client.post("/settings/workflow", json={"max_rounds": 5}).status_code == 200
    return client, backend


def _rendered_model(project_root: Path) -> str | None:
    agent = project_root / ".claude" / "agents" / "openphysics-calculator.md"
    for line in agent.read_text().splitlines():
        if line.startswith("model:"):
            return line.split(":", 1)[1].strip()
    return None


def test_a_member_patch_is_rendered_before_the_response_returns(project_root) -> None:
    client, _ = _client(project_root)
    # Whatever the seeded roster gives the calculator — the harness default
    # preset moves, and the boundary these tests pin does not depend on which
    # model it lands on. What has to hold is that the write replaced it.
    seeded = _rendered_model(project_root)
    assert seeded is not None and seeded != "fable"

    response = client.post(
        "/settings/patch",
        json={"path": "staff", "value": {"calculator": {"model": "fable"}}, "scope": "project"},
    )

    assert response.status_code == 200, response.text
    assert _rendered_model(project_root) == "fable"


def test_a_staged_patch_is_rendered_when_the_user_accepts_it(project_root) -> None:
    client, backend = _client(project_root)
    staged = backend.set_config(values={"staff": {"calculator": {"model": "fable"}}})
    assert staged["outcomes"][0]["status"] == "staged"
    # Staging renders nothing: the roster on disk is still the seeded one.
    seeded = _rendered_model(project_root)
    assert seeded is not None and seeded != "fable"

    token = client.get("/settings/pending-edit").json()["pending_edit"]["edit_token"]
    response = client.post(
        "/settings/pending-edit", json={"accept": True, "edit_token": token}
    )

    assert response.status_code == 200, response.text
    assert _rendered_model(project_root) == "fable"


def test_an_ordinary_leaf_patch_stays_on_the_background_reconciler(project_root) -> None:
    client, backend = _client(project_root)
    calls: list[object] = []
    reconcile = backend.reconcile_derivations
    backend.reconcile_derivations = lambda revisions: (  # type: ignore[method-assign]
        calls.append(revisions) or reconcile(revisions)
    )

    assert client.post(
        "/settings/patch",
        json={"path": "workflow.max_rounds", "value": 7, "scope": "project"},
    ).status_code == 200
    assert calls == []

    assert client.post(
        "/settings/patch",
        json={"path": "staff", "value": {"calculator": {"effort": "high"}}, "scope": "project"},
    ).status_code == 200
    assert len(calls) == 1
