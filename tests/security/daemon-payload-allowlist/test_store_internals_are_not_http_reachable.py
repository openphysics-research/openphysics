"""A store parameter is not published by being written.

``_splat`` forwards a JSON body into a backend method as keyword arguments. It
used to derive what a body may carry by introspecting the resolved method's
signature — so every parameter the store grew became an HTTP field, whether or
not anyone meant it to be one.

``store_node.override_review`` is the case that made this concrete: it is the
user's recorded decision to promote a prenode over a Critic's objection, the
store refuses it for ``actor='agent'``, and the MCP tool exposes neither it nor
``actor``. Over ``POST /node`` both passed, and ``daemon_call`` fills
``actor="human"`` when the caller omits it — so a body carrying
``override_review: true`` promoted an unapproved prenode belonging to a target
still running its loop, and ``actor: "agent"`` reattributed the write.

The fix is an explicit table (``daemon._HTTP_PAYLOAD_KEYS``): what a client may
send, stated per endpoint, rather than derived from what the backend can take.
That is the general form, so these tests assert the general property — no
daemon-reachable endpoint accepts a key it does not declare — alongside the
reproduced ``actor`` bypass.

``override_review`` is now *declared* on ``POST /node``, and that is what the
table exists to make sayable: the route is the human's, the refusal names the
override, and following that instruction has to work. The property that still
holds is per-endpoint — the batch route does not declare it, and ``actor``
remains undeclared everywhere.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics import daemon as daemon_module
from openphysics.daemon import create_app
from openphysics.service import BackendService


_TOKEN = "test-token"
_AUTH = {"Authorization": f"Bearer {_TOKEN}"}


def _node_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "label": "promoted",
        "description": "d",
        "content": "c",
        "status": "provisional",
        "draft_handle": "draft:UNAPPROVED",
        "variables_introduced": [],
        "variables_used": [],
        "assumptions": [],
    }
    body.update(overrides)
    return body


@pytest.fixture()
def unapproved(project_root: Path) -> tuple[BackendService, TestClient]:
    """A prenode that clears neither curation gate: no Critic verdict at all,
    and its target is still ``draft`` rather than ``completed``."""
    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(label="Live target")
    service.store.store_prenode(
        label_stem="UNAPPROVED",
        description="d",
        content="c",
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    )
    return service, TestClient(create_app(service=service, auth_token=_TOKEN))


def _labels(service: BackendService) -> list[str]:
    with service.store._connect() as conn:
        return [row["label"] for row in conn.execute("SELECT label FROM nodes")]


def test_post_node_honours_override_review(unapproved) -> None:
    """The user's arbitration over a Critic's objection, taken and recorded.

    The refusal in ``test_the_gates_still_refuse_the_honest_request`` names this
    key; the instruction and the endpoint have to agree."""
    service, client = unapproved

    response = client.post(
        "/node", json=_node_body(override_review=True), headers=_AUTH
    )

    assert response.status_code == 200, response.text
    assert "PROMOTED" in _labels(service)
    operations = [entry.operation for entry in service.store.get_change_log(limit=30)]
    assert "curate_review_override" in operations


@pytest.mark.parametrize("value", ["false", "true", 1, 0])
def test_post_node_refuses_an_override_review_that_is_not_a_boolean(
    unapproved, value: object
) -> None:
    """Declaring the key on this route publishes a *boolean*. Both curation
    conditions read it for bare truthiness, so a JSON string — `"false"` above
    all, a caller's explicit no — reached them as permission and promoted the
    prenode. The store's shape guard answers every non-bool instead."""
    service, client = unapproved

    response = client.post(
        "/node", json=_node_body(override_review=value), headers=_AUTH
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "override_review must be a boolean."
    assert _labels(service) == ["draft:UNAPPROVED"]
    operations = [entry.operation for entry in service.store.get_change_log(limit=30)]
    assert "curate_review_override" not in operations


def test_post_node_refuses_a_client_declared_actor(unapproved) -> None:
    """``actor`` is the daemon's to fill. A client that could declare it could
    also declare itself human — which is exactly what the store checks
    ``override_review`` against."""
    _, client = unapproved

    response = client.post("/node", json=_node_body(actor="agent"), headers=_AUTH)

    assert response.status_code == 400
    assert "actor" in response.json()["detail"]


def test_the_tags_edit_refuses_a_client_declared_actor(project_root: Path) -> None:
    """The user's edit of a node's tags is the user's alone, a locked node's
    too: the store method takes no actor, and a body that names one is refused
    before anything is written."""
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="tagged",
        description="d",
        content="c",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        tags=["kept"],
        actor="human",
    )
    client = TestClient(create_app(service=service, auth_token=_TOKEN))

    response = client.post(
        "/node/TAGGED/tags", json={"remove": ["kept"], "actor": "agent"}, headers=_AUTH
    )

    assert response.status_code == 400
    assert "actor" in response.json()["detail"]
    assert service.store.get_node("TAGGED").node.tags == ["kept"]


def test_the_batch_route_does_not_declare_the_override(unapproved) -> None:
    """``POST /nodes/batch`` splats each entry into the same store writer, so it
    carried the same leak with no allowlist at all. It still does not declare
    the override: the key answers one refusal about one prenode, and a bulk
    write has no such refusal to answer."""
    service, client = unapproved

    response = client.post(
        "/nodes/batch",
        json={"nodes": [_node_body(label="batched", override_review=True)]},
        headers=_AUTH,
    )

    assert response.status_code == 400
    assert "override_review" in response.json()["detail"]
    assert _labels(service) == ["draft:UNAPPROVED"]


def test_the_gates_still_refuse_the_honest_request(unapproved) -> None:
    """The control: a promotion that does not claim the override reaches the
    store and the curation gate does its job. The refusal names the override,
    because this route is the human's and the user can act on it."""
    service, client = unapproved

    response = client.post("/node", json=_node_body(), headers=_AUTH)

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "not Critic-APPROVED" in detail
    assert "override_review=true" in detail
    assert _labels(service) == ["draft:UNAPPROVED"]


def test_the_mcp_path_refuses_and_never_names_the_override(unapproved) -> None:
    """The agent's promotion runs as ``actor='agent'``: the gate refuses it, and
    the refusal must not put the override in the agent's context — an agent that
    could wave the gate away has no gate."""
    from openphysics.mcp import graph_tools

    service, _ = unapproved

    text = graph_tools.graph_store_node(
        service,
        label="PROMOTED",
        description="d",
        content="c",
        draft_handle="draft:UNAPPROVED",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
    )

    assert "not Critic-APPROVED" in text
    assert "override_review" not in text
    assert _labels(service) == ["draft:UNAPPROVED"]


def test_the_mcp_tool_does_not_publish_the_override(unapproved) -> None:
    """The key is a route declaration, not a store parameter that leaks upward:
    ``graph.store_node`` neither accepts it nor mentions it."""
    import inspect

    from openphysics.mcp import graph_tools

    parameters = inspect.signature(graph_tools.graph_store_node).parameters
    assert "override_review" not in parameters
    assert "actor" not in parameters


@pytest.mark.parametrize("route", ["/node", "/target/create"])
def test_a_key_with_a_lone_surrogate_is_refused_at_decoding(unapproved, route: str) -> None:
    service, client = unapproved
    targets_before = service.store.list_targets()

    response = client.post(
        route,
        content=b'{"\\ud800": 1}',
        headers={**_AUTH, "content-type": "application/json"},
    )

    assert response.status_code == 400, response.text
    assert response.json() == {"detail": "Text must be valid Unicode."}
    assert _labels(service) == ["draft:UNAPPROVED"]
    assert service.store.list_targets() == targets_before


def test_a_batch_entry_key_with_a_lone_surrogate_is_refused_at_decoding(unapproved) -> None:
    service, client = unapproved

    response = client.post(
        "/nodes/batch",
        content=b'{"nodes": [{"\\ud800": 1}]}',
        headers={**_AUTH, "content-type": "application/json"},
    )

    assert response.status_code == 400, response.text
    assert response.json() == {"detail": "Text must be valid Unicode."}
    assert _labels(service) == ["draft:UNAPPROVED"]


def test_an_ordinary_write_still_works(project_root: Path) -> None:
    """A declared payload passes through untouched."""
    service = BackendService(project_root)
    service.initialize_project()
    client = TestClient(create_app(service=service, auth_token=_TOKEN))

    response = client.post(
        "/node",
        json={
            "label": "ordinary",
            "description": "d",
            "content": "c",
            "status": "provisional",
            "variables_introduced": [],
            "variables_used": [],
            "assumptions": [],
            "tags": ["t"],
        },
        headers=_AUTH,
    )

    assert response.status_code == 200
    assert response.json()["node"]["label"] == "ORDINARY"


def test_every_declared_key_is_a_real_backend_parameter(project_root: Path) -> None:
    """The table is hand-written, so it can be wrong in the other direction: a
    key nobody accepts would 500 at call time instead of 400-ing at the
    boundary. Every declared key must be reachable on its method."""
    import inspect

    service = BackendService(project_root)
    service.initialize_project()
    for method_name, keys in daemon_module._HTTP_PAYLOAD_KEYS.items():
        method = service.resolve_component_method(method_name)
        parameters = inspect.signature(method).parameters
        takes_var_keyword = any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()
        )
        if takes_var_keyword:
            # Its own key validation is the authority; the table narrows it.
            continue
        named = {
            name
            for name, p in parameters.items()
            if p.kind
            in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            )
        }
        assert keys <= named, (
            f"{method_name} declares HTTP key(s) it does not accept: "
            f"{sorted(keys - named)}"
        )


def test_the_table_and_the_routes_name_the_same_methods() -> None:
    """A route reaching a method with no entry 500s by design rather than
    guessing its key set — this catches that at build time instead. The other
    direction keeps the table from accumulating entries for routes that are
    gone, where a stale key would read as reviewed."""
    import inspect
    import re

    source = inspect.getsource(daemon_module)
    routed = set(re.findall(r'(?:_splat|_target_payload_refusal)\(\s*"([a-z_]+)"', source))
    declared = set(daemon_module._HTTP_PAYLOAD_KEYS)
    assert routed == declared


def test_no_endpoint_publishes_actor() -> None:
    """Stated as a property of the whole table rather than of the one route that
    leaked it: a client that could declare the actor could declare itself human,
    which is what every actor-gated store check is asking about."""
    for method_name, keys in daemon_module._HTTP_PAYLOAD_KEYS.items():
        assert "actor" not in keys, f"{method_name} publishes actor"


def test_override_review_is_declared_on_post_node_only() -> None:
    """The one route the user's arbitration is reachable through."""
    declaring = {
        method_name
        for method_name, keys in daemon_module._HTTP_PAYLOAD_KEYS.items()
        if "override_review" in keys
    }
    assert declaring == {"store_node"}
    assert "override_review" not in daemon_module._HTTP_BATCH_NODE_KEYS


@pytest.mark.parametrize(
    ("route", "body", "unknown", "allowed"),
    [
        ("complete", {"reason": "done", "actor": "agent"}, "actor", "reason"),
        ("accept-blocked", {"reasn": "accepted"}, "reasn", "reason"),
        ("resume", {"reasn": "continue"}, "reasn", "reason"),
        ("delete", {"dryRun": True}, "dryRun", "dry_run"),
        ("active", {"activ": True}, "activ", "active"),
    ],
)
def test_human_target_routes_refuse_unknown_keys_before_writing(
    project_root: Path, route: str, body: dict[str, object], unknown: str, allowed: str,
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(label="Hand-completed")
    revision = service.store.get_revision("targets")
    client = TestClient(create_app(service=service, auth_token=_TOKEN))

    response = client.post(f"/target/{target['id']}/{route}", json=body, headers=_AUTH)

    assert [row["id"] for row in service.store.list_targets()] == [target["id"]]
    assert service.store.get_revision("targets") == revision
    assert response.status_code == 200
    assert response.json() == {
        "ok": False,
        "errors": [{
            "message": f"Unknown key(s) for this endpoint: {unknown!r}. Accepted: {allowed}.",
        }],
    }


def test_hand_complete_records_the_human_actor(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(label="Hand-completed")
    client = TestClient(create_app(service=service, auth_token=_TOKEN))

    response = client.post(f"/target/{target['id']}/complete", json={}, headers=_AUTH)
    assert response.status_code == 200
    assert response.json()["ok"] is True
    with service.store._connect() as conn:
        rows = conn.execute(
            "SELECT actor, operation FROM change_log WHERE operation = 'hand_complete'"
        ).fetchall()
    assert rows, "the hand-complete did not reach the audit log"
    assert all(row["actor"] == "human" for row in rows), [
        dict(row) for row in rows
    ]
