"""`graph.delete_node` as the Curator calls it, over a real store.

The Curator holds the tool (`tool_group.graph_repair`) and calls it bound to
its brief. Under the effective `workflow.auto_node_edits` it deletes a verified
node; without the setting each refusal reaches it rendered by the tool's own
formatter, whole.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from mcp.server.fastmcp.utilities.func_metadata import func_metadata

from openphysics.formatting import format_delete_node_human
from openphysics.mcp import comm_tools, graph_tools
from openphysics.mcp.server import build_registry
from openphysics.service import BackendService
from tests.conftest import bind_brief

NODE_FIELDS = {"variables_introduced": [], "variables_used": [], "assumptions": []}
SESSION = "curator-session"


@pytest.fixture()
def service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(label="Repair", deliverables=["a repair"], actor="human")
    bind_brief(service.store, session_id=SESSION, target_id=target["id"], role_set="curator")
    return service


def _mk(service: BackendService, label: str, deps: tuple[str, ...] = (), *, verified: bool = True) -> None:
    service.store.store_node(
        label=label, description=label.lower(), content=f"${label.lower()}$",
        dependencies=list(deps), actor="human", **NODE_FIELDS,
    )
    if verified:
        service.store.judge_node(label=label, verdict="NOISSUE", feedback="stands")


def _delete(service: BackendService, label: str, **kwargs: object) -> str:
    return graph_tools.graph_delete_node(service, label=label, subagent_session_id=SESSION, **kwargs)


def test_the_curator_deletes_a_verified_node_under_the_setting(service: BackendService) -> None:
    _mk(service, "LEAF")
    _mk(service, "BASE")
    _mk(service, "ABOVE", ("BASE",))
    service.store.flag_node(label="ABOVE", reason="wrong sign", actor="human")
    service.store.patch_config("workflow.auto_node_edits", True)

    assert _delete(service, "LEAF") == "Deleted LEAF. No dependents affected."
    assert _delete(service, "BASE", repair=True) == (
        "Deleted BASE. Removed this dependency from ABOVE."
    )
    above = service.store.get_node("ABOVE").node
    assert (above.status, above.flagged, above.dependencies) == ("provisional", True, [])
    assert above.flag_reason == "wrong sign"


def _draft_with_dependency(service: BackendService, dependency: str) -> tuple[str, str]:
    target = service.store.target_create(label="Draft author")
    handle = service.store.store_prenode(
        label_stem="live", description="draft", content="sketch",
        dependencies=[dependency], target=target["id"],
    ).draft.draft_handle
    return handle, target["id"]


def test_the_curators_receipt_names_drafts_even_without_stable_dependents(
    service: BackendService,
) -> None:
    _mk(service, "BASE")
    handle, _ = _draft_with_dependency(service, "BASE")
    service.store.patch_config("workflow.auto_node_edits", True)

    assert _delete(service, "BASE", repair=True) == (
        f"Deleted BASE. Removed this dependency from {handle}."
    )


@pytest.mark.parametrize("surface", ["detail", "worklist", "brief"])
def test_the_author_reads_why_the_prenode_lost_its_dependency(
    service: BackendService, surface: str,
) -> None:
    _mk(service, "BASE")
    handle, target_id = _draft_with_dependency(service, "BASE")
    brief = bind_brief(service.store, session_id="author-session", target_id=target_id)
    service.store.delete_node(label="BASE", actor="human", repair=True)

    if surface == "detail":
        rendered = graph_tools.graph_get_prenode(service, label=handle)
        assert "Dependencies: none" in rendered
    elif surface == "worklist":
        rendered = graph_tools.graph_get_my_prenodes(service, subagent_session_id="author-session")
    else:
        rendered = comm_tools.get_brief(
            service, brief_id=brief["id"], subagent_session_id="author-session",
        )

    assert "Repair deletion removed BASE from this draft's dependencies." in rendered


def test_the_cli_receipt_names_drafts() -> None:
    assert format_delete_node_human({
        "deleted_label": "BASE", "affected_dependents": ["STABLE"],
        "affected_drafts": ["draft:LIVE"],
    }) == "Deleted BASE. Affected dependents: STABLE. Removed this dependency from draft:LIVE."


def test_each_refusal_reaches_the_curator_whole(service: BackendService) -> None:
    _mk(service, "VERIFIED")
    _mk(service, "UP", verified=False)
    _mk(service, "DOWN", ("UP",), verified=False)
    _mk(service, "SEALED")
    service.store.lock_node(label="SEALED", actor="human")
    _mk(service, "HELD")
    _mk(service, "HOLDER", ("HELD",))
    service.store.lock_node(label="HOLDER", actor="human")

    def refused(label: str, sentence: str, **kwargs: object) -> None:
        assert _delete(service, label, **kwargs) == f"graph.delete_node rejected:\n  - {sentence}"

    # Without the setting.
    gate = "workflow.auto_node_edits is off (workflow.full_auto also turns it on). Until the user enables it, put the deletion to them."
    for repair in (False, True):
        refused("VERIFIED", f"Deleting the verified node VERIFIED is the user's decision, and {gate}", repair=repair)
    refused(
        "UP",
        f"Deleting UP with repair=true rewrites every node that declares it as a dependency, and {gate}",
        repair=True,
    )
    refused(
        "UP",
        "UP has 1 dependent: DOWN. A repair delete removes that dependency from each; the graph "
        "nodes among them lose their review pass and receive their own flag if they lack one. "
        "Nodes directly below them lose their review pass too, and verified nodes at or "
        "below them return to provisional.",
    )
    # A lock refuses with or without the setting, ahead of it.
    for enabled in (False, True):
        service.store.patch_config("workflow.auto_node_edits", enabled)
        refused(
            "SEALED",
            "SEALED is locked, and a locked node is not deleted. It has to be unlocked first.",
            repair=True,
        )
        refused(
            "HELD",
            "HELD is not deleted while a locked node depends on it: HOLDER. A locked node has to be unlocked first.",
            repair=True,
        )
    assert {label: service.store.get_node(label).node.status for label in ("VERIFIED", "UP", "SEALED", "HELD")} == {
        "VERIFIED": "verified", "UP": "provisional", "SEALED": "locked", "HELD": "verified",
    }


def test_a_call_asking_for_a_dry_run_is_refused_and_deletes_nothing(service: BackendService) -> None:
    """The arguments pass through the model the MCP layer builds from the
    registered signature, which drops what the signature does not declare; the
    tool declares `dry_run`, so the call reaches it and is refused."""
    _mk(service, "LEAF", verified=False)
    _mk(service, "BASE", verified=False)
    _mk(service, "ABOVE", ("BASE",), verified=False)
    metadata, handler = build_registry()["graph.delete_node"]

    def declared(**kwargs: object) -> None:
        return None

    declared.__signature__ = metadata.signature  # type: ignore[attr-defined]
    arguments = func_metadata(declared).arg_model

    for label, repair in (("LEAF", False), ("BASE", True)):
        call = arguments.model_validate(
            {"label": label, "repair": repair, "dry_run": True, "subagent_session_id": SESSION}
        ).model_dump_one_level()
        assert handler(service, **call) == (
            "graph.delete_node rejected:\n  - graph.delete_node takes no dry run: call it "
            "without repair, and the refusal names what depends on the node."
        )
    assert [service.store.get_node(label).node.dependencies for label in ("LEAF", "BASE", "ABOVE")] == [
        [], [], ["BASE"],
    ]
