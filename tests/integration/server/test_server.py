from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.errors import NotFoundError, ValidationError
from openphysics.mcp.server import build_registry, create_mcp_server
from openphysics.service import BackendService, resolve_project_root


class _RecordingMCP:
    """Stand-in FastMCP factory that records every ``server.tool(name=...)`` call."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.tools: dict[str, object] = {}

    def tool(
        self,
        *,
        name: str | None = None,
        description: str | None = None,
        structured_output: bool | None = None,
    ):
        def decorator(func):
            self.tools[name or func.__name__] = func
            self.structured_output = structured_output
            return func
        return decorator


def test_resolve_project_root_prefers_explicit(project_root: Path) -> None:
    assert resolve_project_root(project_root) == project_root.resolve()


def test_create_mcp_server_registers_every_universal_tool(project_root: Path) -> None:
    """Capability-disabled project still exposes the universal (non-capability) tools."""

    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(
        path="capabilities",
        value={"mathematica": {"enabled": False}, "literature": {"enabled": False}},
    )

    server = create_mcp_server(service=service, mcp_factory=_RecordingMCP)
    registered = set(server.tools)
    registry = build_registry()
    universal = {
        tool_id
        for tool_id, (metadata, _) in registry.items()
        if metadata.capability_owner is None
    }
    assert universal <= registered, sorted(universal - registered)
    # Capability-gated tools must not be present when their capabilities are off.
    assert not any(tool_id.startswith("cap.mathematica.") for tool_id in registered)
    assert not any(tool_id.startswith("lit.") for tool_id in registered)


def test_mcp_registers_enabled_capability_tools(project_root: Path) -> None:
    """Enabling literature surfaces every ``lit.*`` tool; mathematica disabled drops ``cap.mathematica.*``."""

    from openphysics.capabilities.literature.capability import LITERATURE_TOOL_NAMES

    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(
        path="capabilities",
        value={
            "mathematica": {"enabled": False},
            "literature": {"enabled": True, "scholar_enabled": False},
        },
    )

    server = create_mcp_server(service=service, mcp_factory=_RecordingMCP)

    dotted_lit = {f"lit.{name}" for name in LITERATURE_TOOL_NAMES} - {"lit.search_scholar"}
    assert dotted_lit <= set(server.tools)
    assert "lit.search_scholar" not in server.tools
    assert "cap.mathematica.evaluate" not in server.tools


def test_mcp_registers_scholar_only_when_enabled(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(
        path="capabilities",
        value={
            "mathematica": {"enabled": False},
            "literature": {"enabled": True, "scholar_enabled": True},
        },
    )

    server = create_mcp_server(service=service, mcp_factory=_RecordingMCP)

    assert "lit.search_scholar" in server.tools


def test_mcp_omits_mathematica_when_disabled(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(
        path="capabilities", value={"mathematica": {"enabled": False}}
    )

    server = create_mcp_server(service=service, mcp_factory=_RecordingMCP)

    assert "cap.mathematica.evaluate" not in server.tools
    assert "cap.mathematica.run_script" not in server.tools


def test_capabilities_report_is_pure_read_pre_init(project_root: Path) -> None:
    """The wizard serves capabilities_report BEFORE init (page-1 capability
    section). Literature ships enabled, but pre-init screening must not create a
    stray literature/ dir or fire network probes — those are activation concerns.
    """
    service = BackendService(project_root)  # NOT initialized
    report = service.capabilities_report()
    lit = next(r for r in report if r["capability_id"] == "literature")
    # The checkbox still renders (enabled + host-available), but the enabled
    # branch's write-probe / reachability checks are skipped pre-init.
    assert lit["enabled"] is True
    check_ids = {c["id"] for c in lit["readiness_checks"]}
    assert check_ids == {"capability_literature_enabled"}
    assert not (project_root / "literature").exists()


def test_mcp_registers_maple_tools_when_enabled_and_available(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Maple is default-enabled; tool inclusion is gated on ``enabled &&
    available`` (architecture.md §Capability plugins), so the kernel must also
    resolve. The host's own Maple install is irrelevant to the assertion, hence
    the faked resolution."""
    import openphysics.capabilities.maple as maple_module
    from openphysics.capabilities.maple_paths import MapleKernel

    kernel = MapleKernel(cmaple="/opt/maple/bin.X/cmaple", root="/opt/maple", bindir="/opt/maple/bin.X")
    monkeypatch.setattr(maple_module, "resolve_maple_kernel", lambda *a, **k: kernel)

    service = BackendService(project_root)
    service.initialize_project()

    server = create_mcp_server(service=service, mcp_factory=_RecordingMCP)

    assert "cap.maple.evaluate" in server.tools
    assert "cap.maple.run_script" in server.tools
    assert "cap.maple.list_libraries" in server.tools


def test_mcp_omits_maple_when_the_kernel_is_unavailable(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An enabled capability whose host dependency is confidently absent
    contributes no tools: the agent is never offered ``cap.maple.evaluate`` with
    no kernel installed, only for the call to fail at dispatch time."""
    import openphysics.capabilities.maple as maple_module

    monkeypatch.setattr(maple_module, "resolve_maple_kernel", lambda *a, **k: None)

    service = BackendService(project_root)
    service.initialize_project()

    server = create_mcp_server(service=service, mcp_factory=_RecordingMCP)

    assert not any(tool_id.startswith("cap.maple.") for tool_id in server.tools)


def test_mcp_omits_maple_when_disabled(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(path="capabilities", value={"maple": {"enabled": False}})

    server = create_mcp_server(service=service, mcp_factory=_RecordingMCP)

    assert not any(tool_id.startswith("cap.maple.") for tool_id in server.tools)


def test_mcp_registers_cap_latex_tools_when_enabled(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``cap.latex.*`` ships when the LaTeX capability is enabled and its engine
    resolves, and drops out when it is disabled. The engine resolution is faked so
    the assertion does not depend on whether this host has a TeX install."""
    import openphysics.capabilities.latex.version as latex_module

    monkeypatch.setattr(latex_module, "find_executable", lambda name, **k: f"/usr/bin/{name}")
    monkeypatch.setattr(latex_module, "probe_executable_usable", lambda path: True)

    service = BackendService(project_root)
    service.initialize_project()

    # Default-enabled.
    server = create_mcp_server(service=service, mcp_factory=_RecordingMCP)
    assert "cap.latex.compile" in server.tools
    assert "cap.latex.new_document" in server.tools

    service.patch_config_setting(path="capabilities", value={"latex": {"enabled": False}})
    server = create_mcp_server(service=service, mcp_factory=_RecordingMCP)
    assert not any(t.startswith("cap.latex.") for t in server.tools)


def test_disabled_literature_backend_call_fails_clearly(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    # Literature ships enabled by default; disable it to exercise the
    # disabled-capability error path this test guards.
    service.patch_config_setting(path="capabilities.literature.enabled", value=False)

    with pytest.raises(ValidationError, match="Literature capability is disabled"):
        service.search_inspire("higgs")


def test_backend_health_works_pre_init(project_root: Path) -> None:
    service = BackendService(project_root)
    health = service.health()
    assert health["ok"] is True
    assert health["initialized"] is False
    # The extension's update flow compares this against its bundled wheel.
    assert isinstance(health["version"], str) and health["version"]


def test_readiness_degrades_instead_of_raising_when_provider_check_fails(project_root: Path) -> None:
    from openphysics.capabilities.base import CapabilityRegistry

    class BrokenProvider:
        provider_name = "broken"

        def readiness_checks(self, project_root: Path):
            raise ValueError("boom")

    service = BackendService(project_root)
    service.initialize_project()
    service._provider = BrokenProvider()
    # Keep the capability side empty so this test isolates provider failure,
    # while retaining the registry protocol consumed by the shared host probe.
    service._capabilities = CapabilityRegistry()

    payload = service.readiness()

    assert payload["project_root"] == str(project_root)
    assert payload["provider"] == "broken"
    assert payload["overall_status"] in {"warning", "blocking", "unknown"}
    checks = payload["checks"]
    by_id = {check["id"]: check for check in checks}
    assert "provider_runtime" in by_id
    runtime = by_id["provider_runtime"]
    assert runtime["status"] == "blocking"
    assert runtime["severity"] == "error"
    assert "boom" in runtime["message"]
    assert isinstance(payload["setup_actions"], list)


def test_agent_get_node_hides_notes_but_includes_annotations(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="SECRET_NODE",
        description="Private detail node",
        content=r"\alpha",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
        notes="PRIVATE_NOTES",
        actor="human",
    )
    with sqlite3.connect(service.paths.db_path) as conn:
        node_id = conn.execute("SELECT node_id FROM nodes WHERE label = 'SECRET_NODE'").fetchone()[0]
        conn.execute(
            """
            INSERT INTO node_annotations (uid, node_id, content, actor, created_at, updated_at)
            VALUES ('ann-test-visible', ?, 'Visible annotation', 'human', '2026-04-23T18:00:00Z', '2026-04-23T18:00:00Z')
            """,
            (node_id,),
        )
        conn.commit()

    from openphysics.mcp import graph_tools

    rendered = graph_tools.graph_get_node(service, label="SECRET_NODE")

    assert "Visible annotation" in rendered
    assert "PRIVATE_NOTES" not in rendered


def test_agent_store_node_rejects_notes_and_recent_summaries_do_not_leak(project_root: Path) -> None:
    from openphysics.mcp import graph_tools

    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="RECENT_NODE",
        description="Recent node",
        content=r"\beta",
        variables_introduced=["beta"],
        variables_used=[],
        assumptions=[],
        notes="TOP_SECRET",
        actor="human",
    )

    # The MCP signature for graph.store_node does not declare a ``notes``
    # parameter; passing one raises TypeError. The dedicated rejection for
    # graph.store_nodes_batch (where each node is a dict) lives in the handler.
    with pytest.raises(TypeError):
        graph_tools.graph_store_node(  # type: ignore[call-arg]
            service,
            label="RECENT_NODE",
            content=r"\beta_1",
            notes="AGENT_SECRET",
        )
    refused = graph_tools.graph_store_nodes_batch(
        service,
        nodes=[{"label": "RECENT_NODE", "content": r"\beta_1", "notes": "AGENT_SECRET"}],
    )
    assert "graph.store_nodes_batch rejected" in refused
    assert "notes are human-only" in refused

    recent = graph_tools.graph_get_recent(service, limit=5)

    assert "RECENT_NODE" in recent
    assert "TOP_SECRET" not in recent
    assert r"\beta" not in recent


def test_store_node_mcp_signature_matches_partial_update_contract() -> None:
    """`graph.store_node` must accept a partial update keyed on label only."""

    import inspect as _inspect

    metadata, _ = build_registry()["graph.store_node"]
    required = [
        name
        for name, parameter in metadata.signature.parameters.items()
        if parameter.default is _inspect.Parameter.empty
    ]
    assert required == ["label"]


def test_agent_store_node_partial_update_still_validates_create(project_root: Path) -> None:
    from openphysics.mcp import graph_tools

    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="PARTIAL_NODE",
        description="Partial update target",
        content=r"\alpha",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
        actor="human",
    )

    rendered = graph_tools.graph_store_node(
        service, label="PARTIAL_NODE", content=r"\alpha_1", may_update=True
    )

    assert rendered.startswith("Updated PARTIAL_NODE [provisional].")
    assert service.store.get_node("PARTIAL_NODE").node.content == r"\alpha_1"
    refused = graph_tools.graph_store_node(
        service, label="INCOMPLETE_NEW_NODE", content=r"\gamma"
    )
    assert "graph.store_node rejected" in refused
    assert "Cannot create stable node" in refused


def test_flag_node_action_unflag_actually_unflags(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="N",
        description="d",
        content=r"\alpha",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="human",
    )
    service.daemon_call("flag_node", label="N", action="flag", reason="wrong")
    assert service.store.get_node("N").node.flagged is True

    service.daemon_call("flag_node", label="N", action="unflag")
    assert service.store.get_node("N").node.flagged is False

    with pytest.raises(ValidationError):
        service.daemon_call("flag_node", label="N", action="clear")


def test_get_nodes_by_status_browses_the_stable_graph_only(project_root: Path) -> None:
    """The status browse addresses stable nodes at every filter setting;
    prenode discovery is ``graph.get_prenode_queue`` and the content read is
    ``graph.get_prenode``."""
    from openphysics.mcp import graph_tools

    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_prenode(
        label_stem="DRAFT_LABEL",
        description="d",
        content=r"\alpha",
        actor="human",
    )
    service.store.store_node(
        label="STABLE",
        description="d",
        content=r"\beta",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="human",
    )

    no_filter = graph_tools.graph_get_nodes_by_status(service)
    assert "STABLE" in no_filter
    assert "DRAFT_LABEL" not in no_filter

    provisional = graph_tools.graph_get_nodes_by_status(service, status="provisional")
    assert "STABLE" in provisional
    assert "DRAFT_LABEL" not in provisional

    queue = graph_tools.graph_get_prenode_queue(service)
    assert "draft:DRAFT_LABEL" in queue
    read = graph_tools.graph_get_prenode(service, label="draft:DRAFT_LABEL")
    assert "draft:DRAFT_LABEL" in read
    assert r"\alpha" in read


def test_daemon_node_detail_and_graph_include_full_human_fields(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="BASE",
        description="Base node",
        content=r"\gamma",
        variables_introduced=["gamma"],
        variables_used=[],
        assumptions=[],
        notes="BASE_NOTES",
        paper_references=["sample2024:paper.tex:12"],
        actor="human",
    )
    service.store.store_node(
        label="DERIVED",
        description="Derived node",
        content=r"\delta = \gamma^2 " * 40,
        dependencies=["BASE"],
        variables_introduced=["delta"],
        variables_used=["gamma"],
        assumptions=[],
        actor="human",
    )
    service.store.record_provenance(
        label="BASE",
        backend="mathematica",
        input_text="Integrate[x, x]",
        output_text=r"\frac{x^2}{2}",
    )
    service.store.flag_node(label="BASE", reason="Needs review", actor="human")
    with sqlite3.connect(service.paths.db_path) as conn:
        node_id = conn.execute("SELECT node_id FROM nodes WHERE label = 'BASE'").fetchone()[0]
        conn.execute(
            """
            INSERT INTO node_annotations (uid, node_id, content, actor, created_at, updated_at)
            VALUES ('ann-test-inspector', ?, 'Inspector annotation', 'human', '2026-04-23T18:00:00Z', '2026-04-23T18:00:00Z')
            """,
            (node_id,),
        )
        conn.execute(
            """
            INSERT INTO node_layout (node_id, x, y, updated_at)
            VALUES (?, 12.5, -3.0, '2026-04-23T18:00:00Z')
            """,
            (node_id,),
        )
        conn.commit()

    detail = service.daemon_call("get_node_full", "BASE")
    graph = service.daemon_call("get_full_graph")

    assert detail["node"]["notes"] == "BASE_NOTES"
    assert detail["annotations"][0]["content"] == "Inspector annotation"
    assert detail["provenance"][0]["backend"] == "mathematica"
    assert detail["flag_history"][0]["reason"] == "Needs review"
    assert detail["change_history"]
    assert detail["dependent_details"][0]["label"] == "DERIVED"
    base_entry = next(node for node in graph["nodes"] if node["label"] == "BASE")
    assert base_entry["x"] == 12.5
    assert base_entry["y"] == -3.0
    assert base_entry["description"] == "Base node"
    assert base_entry["review_state"] == "unreviewed"
    # graph-viewer layout/lens inputs (graph-viewer-design.md §5)
    assert base_entry["created_at"]
    assert base_entry["paper_references"] == ["sample2024:paper.tex:12"]
    # Every node belongs to a target, and the viewer reads the node→target
    # attribution off this key (`graph-viewer-design.md` §5).
    assert base_entry["target_id"] == service.store.get_node("BASE").node.target_id
    assert base_entry["content_preview"] == "\\gamma"
    derived_entry = next(node for node in graph["nodes"] if node["label"] == "DERIVED")
    assert derived_entry["paper_references"] == []
    # long statements truncate at a word boundary with an ellipsis
    assert derived_entry["content_preview"].endswith(" …")
    assert len(derived_entry["content_preview"]) <= 462


def test_graph_fold_state_round_trip(project_root: Path) -> None:
    # The graph viewer's fold blob (daemon-api-contract.md §Layout): opaque
    # JSON under the extension-source project-state key; absent → null.
    service = BackendService(project_root)
    service.initialize_project()
    assert service.daemon_call("get_graph_fold_state") == {"fold_state": None}
    blob = {
        "version": 1,
        "strands": [{"idx": 0, "parent": None, "lit": False, "start": 0, "end": 2, "nodes": ["A"]}],
        "laneOf": {"0": 0},
        "frozenOff": {"A": -28.0},
        "primParent": {},
        "contChild": {},
        "bumps": 0,
        "stage": 1,
    }
    assert service.daemon_call("save_graph_fold_state", blob) == {"saved": True}
    assert service.daemon_call("get_graph_fold_state") == {"fold_state": blob}
    updated = {**blob, "stage": 2}
    service.daemon_call("save_graph_fold_state", updated)
    assert service.daemon_call("get_graph_fold_state") == {"fold_state": updated}


def test_browse_nodes_defaults_to_every_stable_node_label_ordered(
    project_root: Path,
) -> None:
    # The suggested-node picker (GET /nodes) source: unfiltered, label-ordered.
    service = BackendService(project_root)
    service.initialize_project()
    for label in ("Zeta", "Alpha", "Mu"):
        service.store.store_node(
            label=label,
            description=label,
            content=r"\alpha",
            variables_introduced=[label.lower()],
            variables_used=[],
            assumptions=[],
            actor="human",
        )
    # Node labels are stored upper-cased; the picker source is label-ordered.
    rows = service.daemon_call("browse_nodes")
    assert [row["label"] for row in rows] == ["ALPHA", "MU", "ZETA"]


def _target_and_draft_fixture(project_root: Path) -> BackendService:
    """A graph carrying both new-filter relations.

    Two targets. Alpha carries two prenodes — one promoted into two stable
    nodes, one into a third — so ``target`` is strictly wider than
    ``from_draft``. Beta carries a fourth, off both filters. A node's
    ``target_id`` is inherited from the prenode it resolves, which is the only
    way one is stamped, so every fixture node comes through a promotion.
    """
    service = BackendService(project_root)
    service.initialize_project()
    alpha = service.store.target_create(label="Alpha target")
    beta = service.store.target_create(label="Beta target")

    def _promote(stem: str, target_id: str, labels: tuple[str, ...]) -> str:
        draft = service.store.store_prenode(
            label_stem=stem,
            description=stem,
            content=r"\alpha",
            target=target_id,
            actor="human",
        )
        assert draft.draft is not None
        handle = draft.draft.draft_handle
        for label in labels:
            service.store.store_node(
                label=label,
                description=label,
                content=r"\beta",
                variables_introduced=[],
                variables_used=[],
                assumptions=[],
                draft_handle=handle,
                actor="human",
                # No critic runs in this fixture; the override is the documented
                # human path past the APPROVED gate.
                override_review=True,
            )
        service.store.mark_draft_resolved(
            draft_handle=handle, resolution_state="resolved", actor="human"
        )
        return handle

    handle = _promote("promoted work", alpha["id"], ("FromDraftOne", "FromDraftTwo"))
    _promote("sibling work", alpha["id"], ("AlphaSibling",))
    _promote("beta work", beta["id"], ("BetaNode",))
    service._fixture_handle = handle  # type: ignore[attr-defined]
    return service


def test_browse_nodes_filters_by_target_and_originating_draft(
    project_root: Path,
) -> None:
    service = _target_and_draft_fixture(project_root)
    handle = service._fixture_handle  # type: ignore[attr-defined]

    by_target = service.daemon_call("browse_nodes", target="Alpha target")
    assert [row["label"] for row in by_target] == [
        "ALPHASIBLING",
        "FROMDRAFTONE",
        "FROMDRAFTTWO",
    ]
    # The id addresses the same target as its label.
    by_id = service.daemon_call(
        "browse_nodes", target=service.store.resolve_target_ref("Alpha target")
    )
    assert [row["label"] for row in by_id] == [row["label"] for row in by_target]

    by_draft = service.daemon_call("browse_nodes", from_draft=handle)
    assert [row["label"] for row in by_draft] == ["FROMDRAFTONE", "FROMDRAFTTWO"]

    # The HTTP pipeline's own sort/limit model composes with the new filters:
    # the cap applies to the filtered set, and the row it keeps is on-target.
    # (The fixture writes within one timestamp tick, so which of the three the
    # recency sort ranks first is the label tiebreak's business, not this
    # test's.)
    limited = service.daemon_call(
        "browse_nodes", target="Alpha target", sort_by="created_at", limit=1
    )
    assert len(limited) == 1
    assert limited[0]["label"] in {"ALPHASIBLING", "FROMDRAFTONE", "FROMDRAFTTWO"}


def test_browse_nodes_refuses_an_unknown_target_or_draft(project_root: Path) -> None:
    service = _target_and_draft_fixture(project_root)
    with pytest.raises(NotFoundError):
        service.browse_nodes(target="Ghost target")
    with pytest.raises(NotFoundError):
        service.browse_nodes(from_draft="draft:GHOST")


def test_both_node_listing_pipelines_agree_on_the_new_filters(
    project_root: Path,
) -> None:
    """The MCP tool and the HTTP browse are independently implemented; on one
    fixture they must select the same rows for the same filter."""
    from openphysics.mcp import graph_tools

    service = _target_and_draft_fixture(project_root)
    handle = service._fixture_handle  # type: ignore[attr-defined]

    for kwargs in (
        {"target": "Alpha target"},
        {"from_draft": handle},
        {"target": "Alpha target", "from_draft": handle},
    ):
        http_labels = [row["label"] for row in service.browse_nodes(**kwargs)]
        rendered = graph_tools.graph_get_nodes_by_status(service, **kwargs)
        assert http_labels, f"fixture selected nothing for {kwargs}"
        for label in http_labels:
            assert label in rendered, f"{label} missing from the MCP render for {kwargs}"
        for absent in {
            "ALPHASIBLING",
            "FROMDRAFTONE",
            "FROMDRAFTTWO",
            "BETANODE",
        } - set(http_labels):
            assert absent not in rendered, (
                f"{absent} rendered by the MCP tool but excluded by the HTTP "
                f"browse for {kwargs}"
            )


def test_full_graph_includes_prenode_drafts_with_context_and_layout(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="STABLE",
        description="Stable input",
        content=r"\alpha",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
        actor="human",
    )
    parent = service.store.store_prenode(
        label_stem="parent draft",
        description="Parent draft",
        content="Parent semantic draft.",
        dependencies=["STABLE"],
        actor="human",
    )
    assert parent.draft is not None
    child = service.store.store_prenode(
        label_stem="child draft",
        description="Child draft",
        content="Child semantic draft.",
        dependencies=[parent.draft.draft_handle],
        actor="human",
    )
    assert child.draft is not None

    layout = service.daemon_call(
        "save_node_layouts",
        [{"label": parent.draft.draft_handle, "x": 7.0, "y": 8.0}],
    )
    graph = service.daemon_call("get_full_graph")
    by_label = {node["label"]: node for node in graph["nodes"]}

    assert layout["saved"] == [parent.draft.draft_handle]
    assert {"STABLE", parent.draft.draft_handle, child.draft.draft_handle} <= set(by_label)
    assert by_label[parent.draft.draft_handle]["status"] == "prenode"
    assert by_label[parent.draft.draft_handle]["draft_handle"] == parent.draft.draft_handle
    assert by_label[parent.draft.draft_handle]["draft_resolution_state"] == "open"
    assert by_label[parent.draft.draft_handle]["draft_target_labels"] == []
    assert by_label[parent.draft.draft_handle]["x"] == 7.0
    assert by_label[parent.draft.draft_handle]["y"] == 8.0
    assert {"label": parent.draft.draft_handle, "depends_on": "STABLE"} in graph["edges"]
    assert {"label": child.draft.draft_handle, "depends_on": parent.draft.draft_handle} in graph["edges"]

    detail = service.daemon_call("get_node_full", parent.draft.draft_handle)
    assert detail["node"]["label"] == parent.draft.draft_handle
    assert detail["node"]["content"] == "Parent semantic draft."
    assert detail["draft_handle"] == parent.draft.draft_handle
    assert detail["draft_resolution_state"] == "open"


def test_human_layout_annotation_lock_and_blame_surfaces(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="READY_NODE",
        description="Ready node",
        content=r"\eta",
        variables_introduced=["eta"],
        variables_used=[],
        assumptions=[],
        actor="human",
    )
    service.store.judge_node(verdict="NOISSUE", feedback="review pass", label="READY_NODE", actor="human")

    layout = service.daemon_call("save_node_layouts", [{"label": "READY_NODE", "x": 4.0, "y": 5.0}])
    annotation = service.daemon_call("annotate_node", label="READY_NODE", content="Check notation.")
    updated = service.daemon_call("update_annotation", annotation_id=annotation["annotation_id"], content="Updated note.")
    locked = service.daemon_call("lock_node", label="READY_NODE")
    unlocked = service.daemon_call("unlock_node", label="READY_NODE")
    blame = service.daemon_call("get_blame", "READY_NODE")

    assert layout["count"] == 1
    assert updated["content"] == "Updated note."
    assert locked["node"]["status"] == "locked"
    assert unlocked["node"]["status"] == "verified"
    assert blame["label"] == "READY_NODE"
    assert blame["created"]["change"]["operation"] == "create"

    service.daemon_call("delete_annotation", annotation_id=annotation["annotation_id"])
    detail = service.daemon_call("get_node_full", "READY_NODE")
    assert detail["annotations"] == []


def test_settings_updates_invalidate_provider_capability_and_transcript_caches(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()

    assert service.provider.provider_name == "claude_code"
    assert any(item["capability_id"] == "mathematica" and item["enabled"] is True for item in service.capabilities_report())

    service.update_provider_setting("codex")
    provider_report = service.provider_capabilities()

    assert provider_report["provider"] == "codex"
    assert service.transcripts.adapter.provider_name == "codex"

    service.patch_config_setting(
        path="capabilities", value={"mathematica": {"enabled": False}}
    )
    capabilities = service.capabilities_report()
    mathematica = next(item for item in capabilities if item["capability_id"] == "mathematica")
    assert mathematica["enabled"] is False


def test_graph_get_nodes_reads_batch_with_soft_missing(project_root: Path) -> None:
    from openphysics.mcp import graph_tools

    service = BackendService(project_root)
    service.initialize_project()
    for label in ("A", "B"):
        service.store.store_node(
            label=label, description=f"{label} desc", content=f"{label} body",
            variables_introduced=[], variables_used=[], assumptions=[], actor="human",
        )
    rendered = graph_tools.graph_get_nodes(service, labels=["A", "GHOST", "B"])
    assert "Node: A" in rendered
    assert "A body" in rendered
    assert "Node: B" in rendered
    assert "Node not found: GHOST" in rendered


def test_graph_store_prenodes_batch_stores_all_items(project_root: Path) -> None:
    from openphysics.mcp import graph_tools

    from tests.conftest import bind_brief

    service = BackendService(project_root)
    service.initialize_project()
    # One brief resolution for the whole batch, as a real dispatch has: the
    # target every item's prenode belongs to comes off that binding.
    target = service.store.target_create(label="Batch goal", deliverables=["prenodes"])
    bind_brief(service.store, session_id="sess-batch", target_id=target["id"])
    rendered = graph_tools.graph_store_prenodes_batch(
        service,
        prenodes=[
            {"label_stem": "alpha", "description": "a", "content": "A"},
            {"label_stem": "beta", "description": "b", "content": "B", "dependencies": ["draft:ALPHA"]},
        ],
        subagent_session_id="sess-batch",
    )
    assert "draft:ALPHA" in rendered
    assert "draft:BETA" in rendered
    beta = service.store.get_node("draft:BETA")
    assert beta.dependencies == ["draft:ALPHA"]


def test_graph_delete_prenode_owner_gate_end_to_end(project_root: Path) -> None:
    """Real store: emit under an injected session id, list mine, delete mine,
    and refuse a delete from a different session."""
    from openphysics.mcp import graph_tools

    from tests.conftest import bind_brief

    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(label="Owner gate", deliverables=["a prenode"])
    bind_brief(service.store, session_id="sess-a", target_id=target["id"])
    graph_tools.graph_store_prenode(
        service,
        label_stem="dead branch", description="d", content="c",
        subagent_session_id="sess-a",
    )

    mine = graph_tools.graph_get_my_prenodes(service, subagent_session_id="sess-a")
    assert "draft:DEAD_BRANCH" in mine
    assert "No open prenodes remain on the queue." in graph_tools.graph_get_my_prenodes(
        service, subagent_session_id="sess-b"
    )

    refused = graph_tools.graph_delete_prenode(
        service, label="draft:DEAD_BRANCH", subagent_session_id="sess-b"
    )
    assert "graph.delete_prenode rejected" in refused
    rendered = graph_tools.graph_delete_prenode(
        service, label="draft:DEAD_BRANCH", subagent_session_id="sess-a"
    )
    assert rendered.startswith("Deleted draft:DEAD_BRANCH.")
    assert all(
        entry.draft_handle != "draft:DEAD_BRANCH"
        for entry in service.navigation.get_prenode_queue()
    )


def test_enabling_agent_flag_clearing_sweeps_qualifying_flags(project_root: Path) -> None:
    """Flipping the toggle on runs the judgment sweep through both write paths
    (typed setter and the generic scoped patch) and surfaces what cleared."""
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="SWEPT", description="d", content="c",
        variables_introduced=[], variables_used=[], assumptions=[], actor="human",
    )
    service.store.judge_node(verdict="WARNING", feedback="broken", label="SWEPT")
    service.store.judge_node(verdict="NOISSUE", feedback="fixed", label="SWEPT")
    with service.store._write_transaction() as conn:
        conn.execute(
            "UPDATE node_review_judgments SET created_at = "
            "strftime('%Y-%m-%dT%H:%M:%SZ', created_at, '+5 seconds')"
        )
    assert service.store.get_node("SWEPT").node.flagged

    config = service.update_agent_flag_clearing(True)
    assert config["agent_flag_clearing_sweep"] == {"cleared": ["SWEPT"]}
    assert service.store.get_node("SWEPT").node.flagged is False

    # The generic scoped patch triggers the same sweep on a fresh off→on flip.
    service.update_agent_flag_clearing(False)
    service.store.judge_node(verdict="WARNING", feedback="regressed", label="SWEPT")
    service.store.judge_node(verdict="NOISSUE", feedback="re-fixed", label="SWEPT")
    with service.store._write_transaction() as conn:
        conn.execute(
            "UPDATE node_review_judgments SET created_at = "
            "strftime('%Y-%m-%dT%H:%M:%SZ', created_at, '+5 seconds')"
        )
    result = service.patch_config_setting(
        path="workflow.auto_flag_clearing", value=True
    )
    assert result["agent_flag_clearing_sweep"] == {"cleared": ["SWEPT"]}


def test_list_skill_substitutions_includes_mathematica(
    project_root: Path,
    monkeypatch,
) -> None:
    """Workshop's substitution catalog reports the Mathematica entry with a
    formatted current_value when the source callable succeeds."""
    from openphysics.capabilities import mathematica as mathematica_module

    monkeypatch.setattr(
        mathematica_module,
        "list_libraries",
        lambda: [{"id": "DemoLib", "display_name": "DemoLib", "context": "DemoLib`"}],
    )
    service = BackendService(project_root)
    entries = service.list_skill_substitutions()
    by_token = {entry["token"]: entry for entry in entries}
    assert "mathematica:libraries" in by_token
    entry = by_token["mathematica:libraries"]
    assert entry["owning_capability"] == "mathematica"
    assert entry["error"] is None
    assert "DemoLib" in entry["current_value"]


def test_list_skill_substitutions_records_source_error(
    project_root: Path,
    monkeypatch,
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    def _broken() -> list[dict]:
        raise RuntimeError("boom")

    monkeypatch.setattr(mathematica_module, "list_libraries", _broken)
    service = BackendService(project_root)
    entries = service.list_skill_substitutions()
    by_token = {entry["token"]: entry for entry in entries}
    entry = by_token["mathematica:libraries"]
    assert entry["current_value"] is None
    assert entry["error"] is not None
    assert "boom" in entry["error"]


def test_list_skill_substitutions_includes_mathematica_version(
    project_root: Path,
    monkeypatch,
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    monkeypatch.setattr(
        mathematica_module,
        "get_version",
        lambda: {"version": "14.0.1", "raw": "Wolfram Language 14.0.1 ..."},
    )
    service = BackendService(project_root)
    entries = service.list_skill_substitutions()
    by_token = {entry["token"]: entry for entry in entries}
    assert "mathematica:version" in by_token
    entry = by_token["mathematica:version"]
    assert entry["owning_capability"] == "mathematica"
    assert entry["error"] is None
    assert entry["current_value"] == "14.0.1"


def test_skill_authoring_catalog_payload_shape(project_root: Path) -> None:
    service = BackendService(project_root)
    catalog = service.get_skill_authoring_catalog()
    assert set(catalog.keys()) == {
        "registry_revision",
        "fragments",
        "skill_blocks",
        "tools",
        "state_subscriptions",
        "substitutions",
        "source_roots",
    }
    assert isinstance(catalog["registry_revision"], int)
    assert len(catalog["fragments"]) > 0
    assert len(catalog["skill_blocks"]) > 0
    assert len(catalog["tools"]) > 0
    assert len(catalog["state_subscriptions"]) > 0

    fragment_ids = [row["id"] for row in catalog["fragments"]]
    assert fragment_ids == sorted(fragment_ids)
    for row in catalog["fragments"]:
        assert {"kind", "id", "display_name", "summary"} <= set(row)

    skill_block_kinds = {row["kind"] for row in catalog["skill_blocks"]}
    assert {"role", "capability"} <= skill_block_kinds

    state_sub_paths = {row["source_path"] for row in catalog["state_subscriptions"]}
    assert state_sub_paths == {"src/openphysics/skills/state_subscriptions.py"}


def test_skill_authoring_catalog_source_roots_locate_the_schemas(
    project_root: Path,
) -> None:
    """The extension resolves the JSON Schemas through this field rather than a
    hardcoded layout, so both roots must be present and land on real dirs."""
    from openphysics.skills.roots import schemas_root, skill_source_root

    catalog = BackendService(project_root).get_skill_authoring_catalog()
    roots = catalog["source_roots"]
    assert set(roots) == {"skill_source", "schemas"}

    # ``project_root`` is a tmp dir, not the checkout, so the built-in roots sit
    # outside it and the values come through absolute.
    for key, expected in (
        ("skill_source", skill_source_root()),
        ("schemas", schemas_root()),
    ):
        resolved = Path(roots[key])
        assert resolved.is_absolute(), f"{key} should be absolute outside the workspace"
        assert resolved == expected
        assert resolved.is_dir()


def test_skill_authoring_catalog_source_roots_are_workspace_relative_inside(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inside the workspace — the authoring case — the values are relative, so a
    client can join them onto its own workspace root."""
    from shutil import copytree

    from openphysics.skills._source_cache import reset_source_cache
    from openphysics.skills.roots import skill_source_root

    inside = project_root / "src" / "openphysics" / "skill-source"
    # The catalog loads the whole source tree, not only its schema paths.
    # Start cold so a previous test's cached library cannot mask missing data.
    copytree(skill_source_root(), inside)
    reset_source_cache()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(
                "openphysics.skills.roots.builtin_root",
                lambda name, **kwargs: (project_root / "src" / "openphysics" / name, "checkout"),
            )
            catalog = BackendService(project_root).get_skill_authoring_catalog()
    finally:
        # The next test must reload from the restored package root.
        reset_source_cache()

    assert catalog["fragments"]
    assert catalog["skill_blocks"]
    assert catalog["source_roots"] == {
        "skill_source": "src/openphysics/skill-source",
        "schemas": "src/openphysics/skill-source/schemas",
    }


def test_skill_authoring_catalog_substitutions_includes_mathematica(
    project_root: Path,
) -> None:
    service = BackendService(project_root)
    catalog = service.get_skill_authoring_catalog()
    by_token = {row["token"]: row for row in catalog["substitutions"]}
    assert "capabilities" in by_token
    assert by_token["capabilities"]["owning_capability"] is None
    assert "mathematica:libraries" in by_token
    assert by_token["mathematica:libraries"]["owning_capability"] == "mathematica"


def test_get_scoped_backend_returns_ambient_for_none(
    project_root: Path,
) -> None:
    from openphysics.service import get_scoped_backend

    ambient = BackendService(project_root)
    assert get_scoped_backend(ambient, None) is ambient


def test_get_scoped_backend_returns_ambient_when_path_matches(
    project_root: Path,
) -> None:
    from openphysics.service import get_scoped_backend

    ambient = BackendService(project_root)
    same = get_scoped_backend(ambient, str(project_root))
    assert same is ambient


def test_get_scoped_backend_caches_secondary(
    project_root: Path,
) -> None:
    from openphysics.service import _SCOPED_BACKENDS, get_scoped_backend

    # A secondary scope must be contained within the ambient root — the
    # authoring flow targets ``<ambient>/authoring-target``.
    secondary_root = project_root / "secondary-project"
    secondary_root.mkdir(parents=True)
    ambient = BackendService(project_root)
    _SCOPED_BACKENDS.clear()
    first = get_scoped_backend(ambient, str(secondary_root))
    second = get_scoped_backend(ambient, str(secondary_root))
    assert first is second
    assert first is not ambient
    assert first.paths.root == secondary_root.resolve()


def test_get_scoped_backend_rejects_out_of_scope_root(
    project_root: Path, tmp_path: Path,
) -> None:
    """A project_root outside the ambient tree is refused (surfaced as a
    400 by the scoped daemon routes)."""
    from openphysics.errors import ValidationError
    from openphysics.service import get_scoped_backend

    outside = tmp_path / "somewhere-else"
    outside.mkdir()
    ambient = BackendService(project_root)
    with pytest.raises(ValidationError):
        get_scoped_backend(ambient, str(outside))


def test_catalog_endpoint_works_on_uninitialized_project(tmp_path: Path) -> None:
    """First-time setup: a collaborator opens the OpenPhysics repo before
    running ``initialize_project``. Authoring-mode language features must
    work — the catalog endpoint reads built-in skill source only and
    must not require ambient project state."""
    fresh = tmp_path / "fresh-clone"
    fresh.mkdir()
    service = BackendService(fresh)
    assert not service.initialized()
    catalog = service.daemon_call("get_skill_authoring_catalog")
    assert "fragments" in catalog
    assert len(catalog["fragments"]) > 0


def test_get_scoped_backend_initializes_secondary_independently(
    project_root: Path,
) -> None:
    """Initializing a secondary scope must not affect the ambient scope's
    .openphysics/ state (or vice versa)."""
    from openphysics.service import _SCOPED_BACKENDS, get_scoped_backend

    # Contained within the ambient root, like the Workshop's
    # ``authoring-target``.
    secondary_root = project_root / "secondary-fixture"
    secondary_root.mkdir(parents=True)
    ambient = BackendService(project_root)
    _SCOPED_BACKENDS.clear()
    secondary = get_scoped_backend(ambient, str(secondary_root))
    assert secondary is not ambient
    secondary.initialize_project()
    assert secondary.initialized()
    # Secondary's .openphysics/ lives under the secondary root, not ambient's.
    assert (secondary_root / ".openphysics").is_dir()
    assert secondary.paths.root == secondary_root.resolve()


def test_get_skill_authoring_catalog_bumps_revision_on_change(
    project_root: Path,
) -> None:
    """A catalog fetch detects an out-of-band skill source change and bumps
    ``registry_revision``, even with no SSE listener attached."""
    import os
    import time


    from openphysics.skills.roots import skill_source_root
    fragment_path = (
        skill_source_root()
        / "fragments"
        / "behavior_rule"
        / "escalate_on_unbounded_work.md"
    )

    service = BackendService(project_root)
    first = service.get_skill_authoring_catalog()
    new_mtime = max(time.time(), fragment_path.stat().st_mtime) + 5.0
    os.utime(fragment_path, (new_mtime, new_mtime))
    second = service.get_skill_authoring_catalog()
    assert second["registry_revision"] > first["registry_revision"]


def test_skill_source_signature_changes_when_skill_source_changes(tmp_path: Path) -> None:
    """Touching a fragment file changes the signature so SSE emits a reload."""
    import time

    from openphysics.daemon import skill_source_signature

    from openphysics.skills.roots import skill_source_root
    fragment_path = (
        skill_source_root()
        / "fragments"
        / "behavior_rule"
        / "escalate_on_unbounded_work.md"
    )
    before = skill_source_signature()
    new_mtime = max(before[1], time.time()) + 5.0
    import os

    os.utime(fragment_path, (new_mtime, new_mtime))
    after = skill_source_signature()
    assert after != before


def test_bump_registry_revision_is_monotonic() -> None:
    from openphysics.service import bump_registry_revision, _registry_revision

    before = _registry_revision()
    after = bump_registry_revision()
    assert after == before + 1
    again = bump_registry_revision()
    assert again == after + 1
