"""Architecture contract: ``cartography.enabled`` gates the ``cluster.*``
MCP tool surface.

`architecture.md` §"Capability plugins" requires that "Capability tools
enter the MCP surface only when the capability is enabled. Disabled
tools do not appear in the live tool list." The pipeline ships a real
``CartographyCapability`` whose `mcp_tools()` surface owns the four
``cluster.*`` tools; ``cartography.enabled=false`` must remove them
from the dispatcher's emitted tool list.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.mcp.server import _enabled_tools, build_registry
from openphysics.service import BackendService


_CLUSTER_TOOL_IDS = frozenset(
    {
        "cluster.get_index",
        "cluster.get_cluster",
        "cluster.store_cluster",
        "cluster.delete_cluster",
    }
)


def _backend(project_root: Path) -> BackendService:
    backend = BackendService(project_root, process="daemon")
    backend.initialize_project()
    return backend


def _cluster_tool_ids_in_live_set(backend: BackendService) -> set[str]:
    registry = build_registry()
    return {
        metadata.tool_id
        for metadata, _ in _enabled_tools(registry, backend)
        if metadata.tool_id in _CLUSTER_TOOL_IDS
    }


def test_default_config_hides_all_cluster_tools(project_root: Path) -> None:
    """``cartography.enabled`` defaults to False; the gate is closed."""
    backend = _backend(project_root)
    exposed = _cluster_tool_ids_in_live_set(backend)
    assert exposed == set(), (
        "default config should expose no cluster.* tool; exposed: "
        f"{sorted(exposed)}"
    )


def test_enabled_cartography_exposes_all_cluster_tools(project_root: Path) -> None:
    """Flipping ``cartography.enabled=true`` adds the four cluster.* tools
    to the live dispatcher set."""
    backend = _backend(project_root)
    backend.store.update_workflow_feature_settings(**{"cartography.enabled": True})

    fresh = BackendService(project_root, process="daemon")
    exposed = _cluster_tool_ids_in_live_set(fresh)
    assert exposed == _CLUSTER_TOOL_IDS, (
        "cartography.enabled=true must expose every cluster.* tool; missing: "
        f"{sorted(_CLUSTER_TOOL_IDS - exposed)}"
    )


def test_disabled_cartography_hides_all_cluster_tools(project_root: Path) -> None:
    """Flipping ``cartography.enabled=false`` removes the four cluster.*
    tools from the live dispatcher set."""
    backend = _backend(project_root)
    backend.store.update_workflow_feature_settings(**{"cartography.enabled": True})
    backend.store.update_workflow_feature_settings(**{"cartography.enabled": False})

    fresh = BackendService(project_root, process="daemon")
    exposed = _cluster_tool_ids_in_live_set(fresh)
    assert exposed == set(), (
        "cartography.enabled=false must drop the cluster.* tools from the "
        f"live MCP tool list; still exposed: {sorted(exposed)}"
    )


def test_re_enabling_cartography_restores_cluster_tools(project_root: Path) -> None:
    """The gate is symmetric: re-enabling brings the tools back."""
    backend = _backend(project_root)
    backend.store.update_workflow_feature_settings(**{"cartography.enabled": False})
    backend.store.update_workflow_feature_settings(**{"cartography.enabled": True})

    fresh = BackendService(project_root, process="daemon")
    exposed = _cluster_tool_ids_in_live_set(fresh)
    assert exposed == _CLUSTER_TOOL_IDS
