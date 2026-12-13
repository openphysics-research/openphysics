from __future__ import annotations

import hashlib
import json
from pathlib import Path

from openphysics.graph_hierarchy import _stage_provenance
from openphysics.service import BackendService


def _stage(
    handle: str,
    *,
    created_at: str,
    updated_at: str | None = None,
    resolved_at: str | None = None,
    origin_report: str | None = None,
) -> dict[str, object]:
    return {
        "handle": handle,
        "created_at": created_at,
        "updated_at": updated_at,
        "resolved_at": resolved_at,
        "origin_provenance_report_id": origin_report,
    }


def _provenance(
    node_created_at: str | None,
    *,
    origin_report: str | None,
    stages: list[dict[str, object]],
    handles: list[str],
) -> dict[str, object]:
    by_handle = {stage["handle"]: stage for stage in stages}
    return _stage_provenance(
        node={"created_at": node_created_at, "origin_report_id": origin_report},
        handles=handles,
        stages_by_handle=by_handle,
        stage_origin_reports={
            stage["handle"]: stage["origin_provenance_report_id"]
            for stage in stages
        },
    )


def test_stage_provenance_uses_exact_report_and_keeps_repairs_as_updates() -> None:
    stages = [
        _stage(
            "draft:EARLY",
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-02T00:00:00Z",
            resolved_at="2026-01-03T00:00:00Z",
            origin_report="report-early",
        ),
        _stage(
            "draft:ORIGIN",
            created_at="2026-02-01T00:00:00Z",
            updated_at="2026-02-02T00:00:00Z",
            resolved_at="2026-02-03T00:00:00Z",
            origin_report="report-origin",
        ),
        _stage(
            "draft:REPAIR",
            created_at="2026-03-01T00:00:00Z",
            updated_at="2026-03-02T00:00:00Z",
            resolved_at="2026-03-03T00:00:00Z",
            origin_report="report-repair",
        ),
    ]

    result = _provenance(
        "2026-02-01T12:00:00Z",
        origin_report="report-origin",
        stages=stages,
        handles=["draft:REPAIR", "draft:ORIGIN", "draft:EARLY"],
    )

    assert result == {
        "stage_handles": ["draft:EARLY", "draft:ORIGIN", "draft:REPAIR"],
        "origin_stage_handle": "draft:ORIGIN",
        "origin_stage_method": "origin-report-match",
        "origin_stage_ambiguous": False,
        "origin_stage_candidate_handles": ["draft:ORIGIN"],
        "update_stage_handles": ["draft:REPAIR"],
        "pre_origin_stage_handles": ["draft:EARLY"],
    }


def test_stage_provenance_preserves_ambiguity_window_and_legacy_fallbacks() -> None:
    stages = [
        _stage(
            "draft:A",
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-04T00:00:00Z",
            resolved_at="2026-01-05T00:00:00Z",
        ),
        _stage(
            "draft:B",
            created_at="2026-01-03T00:00:00Z",
            updated_at="2026-01-04T00:00:00Z",
            resolved_at="2026-01-06T00:00:00Z",
        ),
    ]

    window = _provenance(
        "2026-01-03T12:00:00Z",
        origin_report=None,
        stages=stages,
        handles=["draft:B", "draft:A"],
    )
    assert window["origin_stage_method"] == "creation-window-fallback"
    assert window["origin_stage_ambiguous"] is True
    assert window["origin_stage_candidate_handles"] == ["draft:A", "draft:B"]
    assert window["pre_origin_stage_handles"] == []
    assert window["update_stage_handles"] == ["draft:B"]

    predates = _provenance(
        "2025-01-01T00:00:00Z",
        origin_report=None,
        stages=stages,
        handles=["draft:B", "draft:A"],
    )
    assert predates["origin_stage_handle"] is None
    assert predates["origin_stage_method"] == "predates-all-membership-stages"
    assert predates["update_stage_handles"] == ["draft:A", "draft:B"]

    fallback = _provenance(
        "2026-02-01T00:00:00Z",
        origin_report=None,
        stages=stages,
        handles=["draft:B", "draft:A"],
    )
    assert fallback["origin_stage_method"] == "earliest-resolved-at-fallback"
    assert fallback["origin_stage_handle"] == "draft:A"
    assert fallback["update_stage_handles"] == ["draft:B"]


def test_get_full_graph_includes_versioned_hierarchy_and_stable_identity(
    project_root: Path, make_curatable) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    draft_result = service.store.store_prenode(
        label_stem="origin draft",
        description="Origin stage",
        content="A draft",
        actor="human",
    )
    assert draft_result.draft is not None
    make_curatable(service.store, draft_result.draft.draft_handle)
    service.store.store_node(
        label="CANONICAL",
        description="Canonical product",
        content="A product",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        draft_handle=draft_result.draft.draft_handle,
        actor="human",
    )
    service.store.mark_draft_resolved(
        draft_handle=draft_result.draft.draft_handle,
        resolution_state="resolved",
        actor="human",
    )

    graph = service.get_full_graph()
    hierarchy = graph["hierarchy"]
    # One Goal: the target the Stage and its product belong to.
    assert [target["id"] for target in graph["targets"]] == [
        goal["id"] for goal in hierarchy["goals"]
    ]
    assert set(hierarchy) == {"schema_version", "identity", "goals", "stages", "node_homes"}
    assert hierarchy["schema_version"] == 1
    assert len(hierarchy["stages"]) == 1
    stage = hierarchy["stages"][0]
    assert stage["handle"] == draft_result.draft.draft_handle
    assert stage["products"] == [
        {"label": "CANONICAL", "label_snapshot": "CANONICAL", "sort_order": 0}
    ]
    assert stage["update_products"] == []
    assert stage["pre_origin_products"] == []
    assert stage["unclassified_products"] == []
    assert hierarchy["node_homes"][0]["origin_stage_handle"] == stage["handle"]

    without_identity = {key: value for key, value in hierarchy.items() if key != "identity"}
    expected = hashlib.sha256(
        json.dumps(without_identity, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert hierarchy["identity"] == expected


def test_get_full_graph_keeps_nodes_and_homes_on_one_wal_snapshot(
    project_root: Path,
    monkeypatch,
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="OLD_NODE",
        description="Old node",
        content="old content",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="human",
    )

    original_source_loader = service.store._load_graph_hierarchy_source
    writes = 0

    def write_after_nodes_are_loaded(connection):
        nonlocal writes
        writes += 1
        service.store.store_node(
            label="NEW_NODE",
            description="Concurrent node",
            content="new content",
            variables_introduced=[],
            variables_used=[],
            assumptions=[],
            actor="human",
        )
        return original_source_loader(connection)

    monkeypatch.setattr(
        service.store, "_load_graph_hierarchy_source", write_after_nodes_are_loaded
    )

    graph = service.get_full_graph()

    assert writes == 1
    assert [node["label"] for node in graph["nodes"]] == ["OLD_NODE"]
    assert [home["label"] for home in graph["hierarchy"]["node_homes"]] == [
        "OLD_NODE"
    ]
    assert [node.label for node in service.store.list_nodes()] == [
        "NEW_NODE",
        "OLD_NODE",
    ]


def test_get_full_graph_emits_target_dependency_ids(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    dependency = service.store.target_create(
        label="Foundations",
        target_id="target-0123456789abcdef",
        actor="human",
    )
    dependent = service.store.target_create(
        label="Applications",
        dependencies=[dependency["label"]],
        target_id="target-fedcba9876543210",
        actor="human",
    )

    graph = service.get_full_graph()
    goals = {goal["id"]: goal for goal in graph["hierarchy"]["goals"]}
    targets = {target["id"]: target for target in graph["targets"]}

    assert goals[dependency["id"]]["dependencies"] == []
    assert goals[dependent["id"]]["dependencies"] == [dependency["id"]]
    assert targets[dependent["id"]] == {
        "id": dependent["id"],
        "label": dependent["label"],
        "state": dependent["state"],
        "deliverables": [],
        "stageCount": 0,
    }


def test_target_dependency_label_wins_over_legacy_id_collision(
    project_root: Path,
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    id_owner = service.store.target_create(
        label="ID owner",
        target_id="target-aaaaaaaaaaaaaaaa",
        actor="human",
    )
    label_owner = service.store.target_create(
        label=id_owner["id"],
        target_id="target-bbbbbbbbbbbbbbbb",
        actor="human",
    )
    dependent = service.store.target_create(
        label="Dependent",
        dependencies=[label_owner["label"]],
        target_id="target-cccccccccccccccc",
        actor="human",
    )

    goals = {
        goal["id"]: goal for goal in service.get_full_graph()["hierarchy"]["goals"]
    }

    assert goals[dependent["id"]]["dependencies"] == [label_owner["id"]]


def _curated_stage(service: BackendService, make_curatable, *, stem: str, product: str):
    draft = service.store.store_prenode(
        label_stem=stem, description="Origin stage", content="A draft", actor="human"
    )
    handle = draft.draft.draft_handle
    make_curatable(service.store, handle)
    service.store.store_node(
        label=product, description="Product", content="A product",
        variables_introduced=[], variables_used=[], assumptions=[],
        draft_handle=handle, actor="human",
    )
    service.store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", actor="human"
    )
    return handle


def _uid(service: BackendService, label: str) -> str:
    with service.store._connect() as conn:
        return service.store._node_uid(
            conn, service.store._resolve_node_id(conn, label, allow_drafts=False)
        )


def _pokes(service: BackendService) -> dict:
    return (service._subscription_pokes()["data"] or {}).get("pokes") or {}


def test_a_product_joined_to_a_resolved_stage_drifts_it_and_lands_in_it(
    project_root: Path, make_curatable
) -> None:
    """An agent's replacement on a resolved Stage: the Stage counts among the
    drifted ones, the drift poke names it, and the hierarchy places the
    replacement among the Stage's products by the origin report it took."""
    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(label="Joined goal", deliverables=["x"], actor="human")
    report = service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"],
        revision=target["revision"], round=0, payload={"summary": "the stage"},
    )
    handle = service.store.store_prenode(
        label_stem="joined", description="Origin stage", content="A draft",
        target=target["id"], revision=target["revision"], role_set="calculator",
        provenance_report_id=report["id"], actor="agent",
    ).draft.draft_handle
    make_curatable(service.store, handle)
    fields = {
        "description": "Product", "content": "A product",
        "variables_introduced": [], "variables_used": [], "assumptions": [],
    }
    service.store.store_node(label="FIRST", draft_handle=handle, actor="agent", **fields)
    service.store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved")
    assert service.store.count_stale_stages() == 0
    assert "stage_drift" not in _pokes(service)

    service.store.store_node(label="REPLACEMENT", draft_handle=handle, actor="agent", **fields)

    assert service.store.count_stale_stages() == 1
    poke = _pokes(service)["stage_drift"]
    assert (poke["count"], poke["handles"]) == (1, [handle])
    hierarchy = service.get_full_graph()["hierarchy"]
    stage = next(stage for stage in hierarchy["stages"] if stage["handle"] == handle)
    assert [product["label"] for product in stage["products"]] == ["FIRST", "REPLACEMENT"]
    home = next(home for home in hierarchy["node_homes"] if home["label"] == "REPLACEMENT")
    assert (home["origin_stage_handle"], home["origin_stage_method"]) == (
        handle, "origin-report-match"
    )


def test_get_full_graph_carries_derived_stage_staleness(
    project_root: Path, make_curatable
) -> None:
    """The viewer's Stage marker reads the graph payload, so the derived flag
    and the products it names have to arrive with the nodes rather than behind a
    second call."""
    service = BackendService(project_root)
    service.initialize_project()
    handle = _curated_stage(service, make_curatable, stem="drifted", product="MOVED_ON")
    service.store.store_node(
        label="MOVED_ON", content="moved on", actor="human", may_update=True
    )

    nodes = {node["label"]: node for node in service.get_full_graph()["nodes"]}

    assert nodes[handle]["stale"] is True
    assert nodes[handle]["stale_products"] == [
        {
            "uid": _uid(service, "MOVED_ON"),
            "label": "MOVED_ON",
            "label_snapshot": "MOVED_ON",
            "reason": "moved",
        }
    ]


def test_get_full_graph_marks_a_fresh_stage_not_stale(
    project_root: Path, make_curatable
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    handle = _curated_stage(service, make_curatable, stem="current", product="STILL_TRUE")

    nodes = {node["label"]: node for node in service.get_full_graph()["nodes"]}

    assert nodes[handle]["stale"] is False
    assert nodes[handle]["stale_products"] == []


def test_get_full_graph_omits_staleness_for_an_open_stage(
    project_root: Path,
) -> None:
    """An open Stage has curated nothing; ``stale`` would be a claim about a
    relationship that does not exist yet."""
    service = BackendService(project_root)
    service.initialize_project()
    draft = service.store.store_prenode(
        label_stem="still open", description="d", content="c", actor="human"
    )
    handle = draft.draft.draft_handle

    nodes = {node["label"]: node for node in service.get_full_graph()["nodes"]}

    assert nodes[handle]["draft_resolution_state"] == "open"
    assert "stale" not in nodes[handle]
    assert "stale_products" not in nodes[handle]
