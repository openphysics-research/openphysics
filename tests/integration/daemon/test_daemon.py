from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.store import ensure_project


class FakeService:
    def __init__(self) -> None:
        self.daemon_calls: list[tuple[str, tuple, dict]] = []

    def health(self):
        return {"ok": True, "initialized": False, "project_root": "/tmp/project", "db_path": ".openphysics/graph.db"}

    def initialize_project(self):
        return {"ok": True, "initialized": True, "project_root": "/tmp/project", "db_path": ".openphysics/graph.db"}

    def initialized(self) -> bool:
        return False

    def reconcile_derivations(self, revisions) -> list:
        # The daemon recomposes after recompose-trigger methods; the stub
        # records nothing and never recomposes.
        return []

    def daemon_call(self, method_name: str, *args, **kwargs):
        self.daemon_calls.append((method_name, args, kwargs))
        return {"method": method_name, "args": list(args), "kwargs": kwargs}

    def resolve_component_method(self, method_name: str):
        # Permissive stand-in: a ``**kwargs`` signature makes ``_splat`` skip
        # unknown-key validation, so routing tests exercise forwarding only.
        # The real unknown-key behavior is covered against a real backend in
        # test_unknown_key_rejection.py.
        def _any_signature(**kwargs):  # pragma: no cover - never invoked
            raise AssertionError("resolved method is inspected, not called")

        return _any_signature


def _route_endpoint(path: str, method: str, *, service: FakeService) -> Callable:
    app = create_app(service=service)
    for route in app.routes:
        if getattr(route, "path", None) == path and method.upper() in getattr(route, "methods", set()):
            return route.endpoint
    raise AssertionError(f"Route {method} {path} not found")


def test_health_endpoint() -> None:
    endpoint = _route_endpoint("/health", "GET", service=FakeService())
    response = endpoint()
    assert response["ok"] is True


def test_initialize_endpoint(project_root) -> None:
    # Uses a real backend (not FakeService) because /project/initialize
    # now writes the validated payload through ``backend.paths.update_config``
    # before dispatching to initialize_project.
    client = TestClient(create_app(project_root=project_root))
    response = client.post(
        "/project/initialize",
        json={
            "provider": "claude_code",
            "assistant_orchestrator": "split",
        },
    )
    assert response.status_code == 200
    assert response.json()["initialized"] is True


def test_initialize_endpoint_rejects_missing_step1_bedrock(project_root) -> None:
    client = TestClient(create_app(project_root=project_root))
    response = client.post("/project/initialize", json={})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    missing = {e["field"] for e in body["errors"]}
    assert missing >= {"provider", "assistant_orchestrator"}


def test_search_endpoint_routes_to_backend() -> None:
    service = FakeService()
    endpoint = _route_endpoint("/search", "GET", service=service)
    response = endpoint(q="beta", scope="all", fields="label,description")
    assert response["method"] == "search_graph"
    assert service.daemon_calls[0][0] == "search_graph"
    assert response["kwargs"]["scope_direction"] == "upstream"


def test_frontier_endpoint_passes_kind_as_keyword() -> None:
    service = FakeService()
    endpoint = _route_endpoint("/frontier/{kind}", "GET", service=service)
    response = endpoint(kind="roots")
    assert response["method"] == "get_frontier"
    assert response["args"] == []
    assert response["kwargs"] == {"kind": "roots"}


def test_delete_endpoint_routes_payload() -> None:
    service = FakeService()
    endpoint = _route_endpoint("/node/{label}/delete", "POST", service=service)
    response = endpoint(label="A_NODE", payload={"repair": True})
    assert response["kwargs"]["repair"] is True


def test_rename_endpoint_routes_payload() -> None:
    service = FakeService()
    endpoint = _route_endpoint("/node/{label}/rename", "POST", service=service)
    response = endpoint(label="A_NODE", payload={"new_label": "B_NODE"})
    assert response["method"] == "rename_node"
    assert response["kwargs"] == {"label": "A_NODE", "new_label": "B_NODE"}


def test_flag_endpoint_routes_action_and_reason() -> None:
    service = FakeService()
    endpoint = _route_endpoint("/node/{label}/flag", "POST", service=service)
    response = endpoint(label="A_NODE", payload={"reason": "needs review"})
    assert response["method"] == "flag_node"
    assert response["kwargs"] == {"label": "A_NODE", "action": "flag", "reason": "needs review"}


def test_unflag_endpoint_routes_action() -> None:
    service = FakeService()
    endpoint = _route_endpoint("/node/{label}/unflag", "POST", service=service)
    response = endpoint(label="A_NODE", payload=None)
    assert response["method"] == "flag_node"
    assert response["kwargs"] == {"label": "A_NODE", "action": "unflag"}


def test_sessions_endpoint_routes_to_backend() -> None:
    service = FakeService()
    endpoint = _route_endpoint("/sessions", "GET", service=service)
    response = endpoint(limit=7)
    assert response["method"] == "list_sessions"
    assert response["kwargs"]["limit"] == 7


def test_skill_manifest_endpoint_routes_to_backend() -> None:
    service = FakeService()
    endpoint = _route_endpoint("/skills/manifests", "GET", service=service)
    response = endpoint(limit=3)
    assert response["method"] == "list_skill_manifests"
    assert response["kwargs"]["limit"] == 3


def test_skill_authoring_endpoints_route_to_backend() -> None:
    service = FakeService()

    _route_endpoint("/skills/source-blocks", "GET", service=service)()
    _route_endpoint("/skills/source-block/{block_id}", "GET", service=service)(block_id="role.calculator")
    _route_endpoint("/skills/diagnostics", "GET", service=service)()
    _route_endpoint("/skills/artifact-preview", "GET", service=service)(
        manifest_id="manifest-1",
        target_id="codex.skill.main",
    )

    assert [call[0] for call in service.daemon_calls[-4:]] == [
        "list_skill_source_blocks",
        "get_skill_source_block",
        "get_skill_diagnostics",
        "get_skill_artifact_preview",
    ]
    assert service.daemon_calls[-1][2] == {
        "manifest_id": "manifest-1",
        "target_id": "codex.skill.main",
    }


def test_skill_authoring_endpoints_accept_project_root(monkeypatch) -> None:
    service = FakeService()
    scoped_roots: list[str | None] = []

    def fake_scoped(ambient, project_root):
        scoped_roots.append(project_root)
        return ambient

    monkeypatch.setattr("openphysics.service.get_scoped_backend", fake_scoped)

    _route_endpoint("/skills/source-blocks", "GET", service=service)(project_root="/tmp/fixture")
    _route_endpoint("/skills/source-block/{block_id}", "GET", service=service)(
        block_id="role.calculator",
        project_root="/tmp/fixture",
    )
    _route_endpoint("/skills/state-subscriptions", "GET", service=service)(
        project_root="/tmp/fixture"
    )
    _route_endpoint("/skills/references/{fragment_id}", "GET", service=service)(
        fragment_id="state_subscription.target_state",
        project_root="/tmp/fixture",
    )

    assert scoped_roots == ["/tmp/fixture"] * 4
    assert [call[0] for call in service.daemon_calls[-4:]] == [
        "list_skill_source_blocks",
        "get_skill_source_block",
        "list_skill_state_subscriptions",
        "list_skill_block_references",
    ]


def test_skill_compose_endpoint_routes_to_backend() -> None:
    service = FakeService()
    endpoint = _route_endpoint("/skills/compose", "POST", service=service)
    response = endpoint()
    assert response["method"] == "compose_skills"


def test_startup_brief_endpoint_routes_query() -> None:
    service = FakeService()
    endpoint = _route_endpoint("/startup-brief", "GET", service=service)
    response = endpoint(role_set="curator", brief_id="brief-1", targets="draft:TMP")
    assert response["method"] == "get_startup_brief"
    assert response["args"] == ["curator"]
    assert response["kwargs"]["brief_id"] == "brief-1"
    assert response["kwargs"]["targets"] == "draft:TMP"


def test_workflow_status_endpoint_routes_query() -> None:
    service = FakeService()
    endpoint = _route_endpoint("/workflow-status", "GET", service=service)
    response = endpoint(
        scope="all",
        baseline_token="rev-tok",
        session_id="sess-1",
        full=True,
    )
    assert response["method"] == "get_workflow_status"
    assert response["kwargs"] == {
        "scope": "all",
        "baseline_token": "rev-tok",
        "session_id": "sess-1",
        "full": True,
    }


def test_staff_endpoint_routes_payload() -> None:
    service = FakeService()
    endpoint = _route_endpoint("/settings/staff", "POST", service=service)
    payload_staff = [
        {"uid": "u1", "slot": "main", "enabled": True, "roles": ["orchestrator"]}
    ]
    response = endpoint(payload={"staff": payload_staff})
    assert response["method"] == "save_staff_members"
    assert response["kwargs"]["staff"] == payload_staff


def test_staff_preview_induction_endpoint_routes_payload() -> None:
    service = FakeService()
    endpoint = _route_endpoint("/settings/staff/preview-induction", "POST", service=service)
    payload_staff = [
        {"uid": "a", "slot": "subagent", "enabled": True, "roles": ["calculator", "coder"]}
    ]
    response = endpoint(payload={"staff": payload_staff})
    assert response["method"] == "preview_critic_induction"
    assert response["kwargs"]["staff"] == payload_staff


def test_turn_diff_endpoint_routes_to_backend() -> None:
    service = FakeService()
    endpoint = _route_endpoint("/turns/{turn_id}/diff", "GET", service=service)
    response = endpoint(turn_id="turn-1")
    assert response["method"] == "get_turn_diff"
    assert response["args"] == ["turn-1"]


def test_layout_lock_and_annotation_endpoints_route_to_backend() -> None:
    service = FakeService()

    _route_endpoint("/layout", "POST", service=service)(payload={"positions": [{"label": "A", "x": 1, "y": 2}]})
    _route_endpoint("/node/{label}/lock", "POST", service=service)(label="A")
    _route_endpoint("/node/{label}/unlock", "POST", service=service)(label="A")
    _route_endpoint("/node/{label}/annotate", "POST", service=service)(label="A", payload={"content": "note"})
    _route_endpoint("/node/{label}/annotation/{annotation_id}/update", "POST", service=service)(
        label="A", annotation_id=1, payload={"content": "updated"}
    )
    _route_endpoint("/node/{label}/annotation/{annotation_id}/delete", "POST", service=service)(
        label="A", annotation_id=1
    )
    _route_endpoint("/blame/{label}", "GET", service=service)(label="A")

    assert [call[0] for call in service.daemon_calls[-7:]] == [
        "save_node_layouts",
        "lock_node",
        "unlock_node",
        "annotate_node",
        "update_annotation",
        "delete_annotation",
        "get_blame",
    ]


def test_mcp_handshake_endpoint_forwards_started_at_and_tools() -> None:
    # GUI #11: the MCP-server startup handshake routes to record_mcp_handshake
    # with the posted start time and registered tool list.
    service = FakeService()
    endpoint = _route_endpoint("/mcp/handshake", "POST", service=service)
    response = endpoint({"started_at": "2026-07-19T00:00:00Z", "tools": ["graph.get_node"]})
    assert response["method"] == "record_mcp_handshake"
    assert response["kwargs"] == {
        "started_at": "2026-07-19T00:00:00Z",
        "tools": ["graph.get_node"],
    }


def test_subgraph_endpoint_passes_direction_as_keyword() -> None:
    # navigation.get_subgraph declares `direction` as keyword-only; the daemon
    # endpoint must forward it as a kwarg, not positionally. The route
    # destructures the (lines, cycle_warnings) return into named keys, so the
    # stub returns that shape rather than the generic recording dict.
    class _SubgraphService(FakeService):
        def daemon_call(self, method_name: str, *args, **kwargs):
            self.daemon_calls.append((method_name, args, kwargs))
            return ([], [])

    service = _SubgraphService()
    endpoint = _route_endpoint("/subgraph/{label}", "GET", service=service)
    endpoint(label="NODE_A", direction="upstream", depth=3)
    method, args, kwargs = service.daemon_calls[-1]
    assert method == "get_subgraph"
    assert args == ("NODE_A",)
    assert kwargs == {"direction": "upstream", "depth": 3}


def test_layout_endpoint_accepts_json_body() -> None:
    service = FakeService()
    app = create_app(service=service)
    client = TestClient(app)
    response = client.post("/layout", json={"positions": [{"label": "A", "x": 1.0, "y": 2.0}]})
    assert response.status_code == 200
    assert service.daemon_calls[-1][0] == "save_node_layouts"


def test_frontier_search_and_rename_endpoints_work_with_real_backend(project_root) -> None:
    store = ensure_project(project_root)
    store.store_node(
        label="ROOT",
        description="Root checkpoint",
        content=r"\alpha",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
    )
    store.store_node(
        label="CHILD",
        description="Depends on root",
        content=r"\beta = \alpha",
        dependencies=["ROOT"],
        variables_introduced=["beta"],
        variables_used=["alpha"],
        assumptions=[],
    )
    store.update_labels_locked(False)

    client = TestClient(create_app(project_root=project_root))

    frontier = client.get("/frontier/roots")
    assert frontier.status_code == 200
    assert [entry["label"] for entry in frontier.json()] == ["ROOT"]

    search = client.get("/search", params={"q": "checkpoint", "scope": "CHILD"})
    assert search.status_code == 200
    assert [entry["label"] for entry in search.json()] == ["ROOT"]

    renamed = client.post("/node/ROOT/rename", json={"new_label": "RENAMED_ROOT"})
    assert renamed.status_code == 200
    assert renamed.json()["operation"] == "rename"
    assert renamed.json()["node"]["label"] == "RENAMED_ROOT"


def test_subgraph_endpoint_returns_named_keys(project_root) -> None:
    # `/subgraph` emitted a raw serialized tuple — a positional two-element
    # array — where its neighbours `/chain` and `/grep-upstream` spell the same
    # (walk, warnings) shape with named keys.
    store = ensure_project(project_root)
    store.store_node(
        label="ROOT",
        description="Root",
        content=r"\alpha",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
    )
    store.store_node(
        label="CHILD",
        description="Child",
        content=r"\beta",
        dependencies=["ROOT"],
        variables_introduced=["beta"],
        variables_used=[],
        assumptions=[],
    )

    client = TestClient(create_app(project_root=project_root))
    response = client.get("/subgraph/CHILD", params={"direction": "upstream"})

    assert response.status_code == 200
    payload = response.json()
    assert isinstance(payload, dict)
    assert set(payload) == {"lines", "cycle_warnings"}
    assert [line["label"] for line in payload["lines"]] == ["CHILD", "ROOT"]
    assert payload["cycle_warnings"] == []


def test_frontier_payload_carries_flag_state(project_root) -> None:
    store = ensure_project(project_root)
    store.store_node(
        label="ROOT",
        description="Root",
        content=r"\alpha",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
    )
    store.flag_node(label="ROOT", flagged=True, reason="suspect algebra")

    client = TestClient(create_app(project_root=project_root))
    entry = client.get("/frontier/roots").json()[0]

    assert entry["flagged"] is True
    assert entry["flag_reason"] == "suspect algebra"


def test_search_and_grep_reject_unknown_field_names(project_root) -> None:
    # A typo used to return 200 with an empty list, indistinguishable from a
    # genuine miss.
    store = ensure_project(project_root)
    store.store_node(
        label="ROOT",
        description="Root",
        content=r"\alpha",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
    )

    client = TestClient(create_app(project_root=project_root))

    bad_search = client.get("/search", params={"q": "root", "fields": "descriptoin"})
    assert bad_search.status_code == 400
    assert "descriptoin" in bad_search.json()["detail"]
    assert "description" in bad_search.json()["detail"]

    bad_grep = client.get(
        "/grep-upstream", params={"label": "ROOT", "q": "alpha", "fields": "contnet"}
    )
    assert bad_grep.status_code == 400
    assert "contnet" in bad_grep.json()["detail"]

    # A present-but-empty param is a mis-built request, not a default request.
    empty_fields = client.get("/search", params={"q": "root", "fields": ""})
    assert empty_fields.status_code == 400
    assert "non-empty" in empty_fields.json()["detail"]


def test_grep_upstream_returns_a_snippet_not_the_whole_field(project_root) -> None:
    body = "x" * 400 + "needle" + "y" * 400
    store = ensure_project(project_root)
    store.store_node(
        label="ROOT",
        description="Root",
        content=body,
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
    )

    client = TestClient(create_app(project_root=project_root))
    matches = client.get(
        "/grep-upstream", params={"label": "ROOT", "q": "needle", "fields": "content"}
    ).json()["matches"]

    context = matches[0]["contexts"][0]
    assert "needle" in context
    assert len(context) < len(body)


def test_nodes_invalid_status_message_suits_the_value(project_root) -> None:
    # `status=prenode` is a valid status this surface does not serve, so it gets
    # the queue pointer; any other bad value gets the plain enumeration, where
    # the pointer would be a non-sequitur.
    ensure_project(project_root)
    client = TestClient(create_app(project_root=project_root))

    prenode = client.get("/nodes", params={"status": "prenode"})
    assert prenode.status_code == 400
    assert "GET /prenode-queue" in prenode.json()["detail"]

    bogus = client.get("/nodes", params={"status": "bogus"})
    assert bogus.status_code == 400
    assert "GET /prenode-queue" not in bogus.json()["detail"]
    assert "status must be one of" in bogus.json()["detail"]


def _stable_body(label: str, **overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "label": label,
        "description": f"{label} description",
        "content": r"\alpha",
        "variables_introduced": [],
        "variables_used": [],
        "assumptions": [],
    }
    body.update(overrides)
    return body


def test_node_write_routes_refuse_an_existing_label_without_may_update(
    project_root,
) -> None:
    """HTTP parity with the MCP surface: both routes reach the same writer, so
    both refuse a label that already stands and both take the flag. The batch
    answers per entry, as it does for every other per-item failure."""
    ensure_project(project_root)
    client = TestClient(create_app(project_root=project_root))
    assert client.post("/node", json=_stable_body("HORIZON_AREA")).status_code == 200

    refused = client.post(
        "/node", json=_stable_body("HORIZON_AREA", description="a second thought")
    )
    assert refused.status_code == 400
    assert (
        "Label HORIZON_AREA already exists — pass may_update: true to modify it."
        in refused.json()["detail"]
    )

    accepted = client.post(
        "/node",
        json=_stable_body(
            "HORIZON_AREA", description="a second thought", may_update=True
        ),
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["operation"] == "update"

    batched = client.post(
        "/nodes/batch",
        json={
            "nodes": [
                _stable_body("HORIZON_AREA"),
                _stable_body("BRAND_NEW", may_update=True),
            ]
        },
    )
    assert batched.status_code == 200, batched.text
    body = batched.json()
    assert [entry["label"] for entry in body["failed"]] == ["HORIZON_AREA"]
    assert (
        body["failed"][0]["reason"]
        == "Label HORIZON_AREA already exists — pass may_update: true to modify it."
    )
    assert [node["label"] for node in body["nodes"]] == ["BRAND_NEW"]


@pytest.mark.explicit_node_target
def test_node_write_routes_require_a_target(project_root) -> None:
    """Every node and prenode belongs to a target, so the human routes take one.

    The marker turns off the harness's default target: these routes' own
    requirement is the subject.
    """
    ensure_project(project_root)
    client = TestClient(create_app(project_root=project_root))

    refused = client.post("/node", json=_stable_body("HORIZON_AREA"))
    assert refused.status_code == 400
    assert "belongs to a target" in refused.json()["detail"]

    refused_prenode = client.post(
        "/prenode-node",
        json={"label_stem": "area law stage", "description": "d", "content": "c"},
    )
    assert refused_prenode.status_code == 400
    assert "belongs to a target" in refused_prenode.json()["detail"]

    created = client.post(
        "/target/create",
        json={"label": "Horizon thermodynamics", "deliverables": ["a deliverable"]},
    )
    assert created.status_code == 200, created.text

    accepted = client.post(
        "/node", json=_stable_body("HORIZON_AREA", target="Horizon thermodynamics")
    )
    assert accepted.status_code == 200, accepted.text

    batched = client.post(
        "/nodes/batch",
        json={"nodes": [_stable_body("BRAND_NEW", target="Horizon thermodynamics")]},
    )
    assert batched.status_code == 200, batched.text
    assert [node["label"] for node in batched.json()["nodes"]] == ["BRAND_NEW"]

    prenode = client.post(
        "/prenode-node",
        json={
            "label_stem": "area law stage",
            "description": "d",
            "content": "c",
            "target": "Horizon thermodynamics",
        },
    )
    assert prenode.status_code == 200, prenode.text


def test_node_route_records_a_replacement_on_a_resolved_stage(
    project_root, make_curatable
) -> None:
    """`POST /node` naming a resolved draft's handle records the node as one
    more product of that Stage: created, its link marked, the join the human's,
    and the Stage's origin report carried onto it."""
    store = ensure_project(project_root)
    target = store.target_create(
        label="Horizon thermodynamics", deliverables=["a deliverable"], actor="human"
    )
    report_id = store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"],
        revision=target["revision"], round=0, payload={"summary": "the area law"},
    )["id"]
    handle = store.store_prenode(
        label_stem="area law stage", description="d", content="the narrative",
        target=target["id"], revision=target["revision"], role_set="calculator",
        provenance_report_id=report_id, actor="agent",
    ).draft.draft_handle
    make_curatable(store, handle)
    store.store_node(draft_handle=handle, actor="agent", **_stable_body("CURATED"))
    store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved")
    client = TestClient(create_app(project_root=project_root))

    response = client.post(
        "/node", json=_stable_body("REPLACEMENT", draft_handle=handle)
    )

    assert response.status_code == 200, response.text
    assert response.json()["operation"] == "create"
    assert store.get_prenode(handle).target_labels == ["CURATED", "REPLACEMENT"]
    entry = store.stage_staleness()[handle]
    assert [
        (product["label"], product["reason"]) for product in entry["stale_products"]
    ] == [("REPLACEMENT", "moved")]
    rows = {
        row.operation: (row.new_value, row.actor)
        for row in store.get_change_log(limit=50)
        if row.node_label_snapshot == "REPLACEMENT"
    }
    assert rows["join_stage"] == (handle, "human")
    assert rows["carry_origin_report"] == (report_id, "system")


def test_node_route_answers_an_off_shape_label_with_a_typed_refusal(
    project_root,
) -> None:
    """A non-string `label` reached `.strip()` as a bare `AttributeError`, which
    is not an `OpenPhysicsError`, so the route answered `500` with no detail
    body — outside the response shapes the contract publishes for this
    surface."""
    ensure_project(project_root)
    client = TestClient(create_app(project_root=project_root))

    refused = client.post("/node", json=dict(_stable_body("HORIZON_AREA"), label=5))

    assert refused.status_code == 400
    assert refused.json()["detail"] == "label must be a string."
