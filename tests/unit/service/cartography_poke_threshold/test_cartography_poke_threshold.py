"""Cartography poke surfaces above the unclustered threshold.

When the count of stable nodes with no cluster assignment exceeds
``cartography.suggest_when_unclustered_count_exceeds`` (DEFAULT_CONFIG:
50), ``workflow.get_status`` surfaces a ``pokes.cartography`` hint so
the Orchestrator end-of-launch wrap-up knows to propose a Cartographer
pass. Below the threshold the key is omitted. When
``cartography.enabled`` is false — the default — the poke is suppressed
regardless of count, so every test of the enabled behavior turns the
capability on first.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.common import cartography_enabled, effective_staff
from openphysics.service import BackendService
from openphysics.store import ensure_project


def _pokes(status: dict) -> dict:
    return status["subscriptions"]["pokes"]["data"]["pokes"]


def _seed_stable_nodes(backend: BackendService, count: int) -> None:
    for i in range(count):
        backend.store.store_node(
            label=f"NODE_{i:03d}",
            description=f"node {i}",
            content=f"content {i}",
            variables_introduced=[],
            variables_used=[],
            assumptions=[],
            actor="human",
        )


def _enable_cartography(backend: BackendService) -> None:
    backend.store.update_workflow_feature_settings(**{"cartography.enabled": True})


def _set_threshold(backend: BackendService, threshold: int) -> None:
    config = backend.store.load_config()
    config.setdefault("capabilities", {}).setdefault("cartography", {})[
        "suggest_when_unclustered_count_exceeds"
    ] = threshold
    backend.store.save_config(config)


def test_count_under_threshold_omits_cartography_poke(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    _enable_cartography(backend)
    _set_threshold(backend, threshold=10)
    _seed_stable_nodes(backend, count=3)

    status = backend.get_workflow_status()
    assert "cartography" not in _pokes(status)


def test_count_over_threshold_emits_cartography_poke(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    _enable_cartography(backend)
    _set_threshold(backend, threshold=2)
    _seed_stable_nodes(backend, count=4)

    status = backend.get_workflow_status()
    poke = _pokes(status)["cartography"]
    assert poke["suggested"] is True
    assert poke["count"] == 4
    assert poke["threshold"] == 2
    # The reason states the condition only (data/instruction split): no
    # imperative tail in producer strings.
    assert "no cluster assignment" in poke["reason"]
    assert "Cartographer" not in poke["reason"]


def _produce_cluster_graph_summary(backend: BackendService) -> dict:
    return backend._produce_subscription(
        "cluster_graph_summary", role="cartographer", targets=[], scope=None
    )


def test_cluster_graph_summary_lists_clusters_and_unclustered(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    _enable_cartography(backend)
    _seed_stable_nodes(backend, count=4)
    backend.store.store_cluster_node(
        cluster_id="cluster:grouped",
        summary="",  # no summary -> a missing_summary warning
        member_ids=["NODE_000", "NODE_001"],
    )

    result = _produce_cluster_graph_summary(backend)
    assert result["status"] == "available"
    data = result["data"]
    assert data["cluster_count"] == 1
    cluster = data["clusters"][0]
    assert cluster["cluster_id"] == "cluster:grouped"
    assert cluster["has_summary"] is False
    assert cluster["member_count"] == 2
    assert any(
        w["kind"] == "missing_summary" for w in cluster["computed_quality_warnings"]
    )
    # NODE_002 and NODE_003 are not in any cluster -> the worklist names them.
    assert data["unclustered_count"] == 2
    assert set(data["unclustered_stable_nodes"]) == {"NODE_002", "NODE_003"}


def test_cluster_graph_summary_caps_unclustered_worklist(project_root: Path) -> None:
    """The worklist is truncated to summaries.unclustered_display_cap; the full
    count rides alongside so a renderer can surface overflow (like the other
    summaries)."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    _enable_cartography(backend)
    config = backend.store.load_config()
    config.setdefault("summaries", {})["unclustered_display_cap"] = 2
    backend.store.save_config(config)
    _seed_stable_nodes(backend, count=5)  # all unclustered

    data = _produce_cluster_graph_summary(backend)["data"]
    assert data["unclustered_count"] == 5
    assert len(data["unclustered_stable_nodes"]) == 2


def test_cluster_graph_summary_unavailable_in_a_default_project(
    project_root: Path,
) -> None:
    """Cartography ships off: a fresh project's summary reports unavailable."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")

    assert _effective_enabled(backend) is False
    result = _produce_cluster_graph_summary(backend)
    assert result["status"] == "unavailable"
    assert "disabled" in result["summary"].lower()


def test_cluster_graph_summary_unavailable_when_cartography_disabled(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    _enable_cartography(backend)
    config = backend.store.load_config()
    config.setdefault("capabilities", {}).setdefault("cartography", {})["enabled"] = False
    backend.store.save_config(config)

    result = _produce_cluster_graph_summary(backend)
    assert result["status"] == "unavailable"
    assert "disabled" in result["summary"].lower()


# --- §7: cartography-enabled is the capability flag, period (hard rule) ---
#
# The flag is the single source of truth. Staffing a Cartographer does not turn
# cartography on; with the capability off the Cartographer is dropped from the
# composed roster. The role and the capability cannot deviate.


def _effective_enabled(backend: BackendService) -> bool:
    return cartography_enabled(backend.get_settings())


def _staff_entry(role: str, *, enabled: bool = True) -> dict:
    return {
        "uid": f"sub-{role}",
        "slot": "subagent",
        "enabled": enabled,
        "roles": [role],
        "model": None,
        "effort": None,
    }


def _main_orchestrator() -> dict:
    # A valid main staffing requires the Orchestrator on a main slot; these tests
    # are about the cartography roster lock, so they staff the minimal valid main.
    return {
        "uid": "main-orch",
        "slot": "main",
        "enabled": True,
        "roles": ["orchestrator"],
        "model": None,
        "effort": None,
    }


def _composed_roles(backend: BackendService) -> set[str]:
    return {
        role
        for member in effective_staff(backend.get_settings())
        for role in (member.get("roles") or [])
    }


def test_flag_is_authoritative_staffing_cartographer_does_not_enable(
    project_root: Path,
) -> None:
    """Staffing a Cartographer does not turn cartography on — the capability
    flag is the single source of truth, not the roster."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    backend.store.update_workflow_feature_settings(**{"cartography.enabled": False})

    backend.update_staff_setting([_main_orchestrator(), _staff_entry("cartographer")])
    assert _effective_enabled(backend) is False
    # The subscription stays unavailable: the capability gates it, not the roster.
    assert _produce_cluster_graph_summary(backend)["status"] == "unavailable"


def test_disabled_cartography_drops_cartographer_from_composed_roster(
    project_root: Path,
) -> None:
    """The other direction of the lock: cartography off strips the Cartographer
    from the composed roster even though it sits in config; other roles stay."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    _enable_cartography(backend)
    backend.update_staff_setting(
        [_main_orchestrator(), _staff_entry("cartographer"), _staff_entry("calculator")]
    )
    assert "cartographer" in _composed_roles(backend)
    backend.store.update_workflow_feature_settings(**{"cartography.enabled": False})

    composed = _composed_roles(backend)
    assert "cartographer" not in composed
    assert "calculator" in composed


def test_enabled_cartography_keeps_cartographer_in_composed_roster(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    _enable_cartography(backend)
    backend.update_staff_setting([_main_orchestrator(), _staff_entry("cartographer")])
    assert "cartographer" in _composed_roles(backend)


def test_disabled_cartography_suppresses_poke_above_threshold(project_root: Path) -> None:
    """When the capability is disabled the poke is silent — suggesting
    Cartographer when the user has turned the pipeline off would be
    noise."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    _set_threshold(backend, threshold=2)
    backend.store.update_workflow_feature_settings(**{"cartography.enabled": False})
    _seed_stable_nodes(backend, count=4)

    status = backend.get_workflow_status()
    assert "cartography" not in _pokes(status)


def test_clustered_nodes_do_not_count_toward_threshold(project_root: Path) -> None:
    """Stable nodes already inside a cluster are not "unclustered" and
    should not bump the poke count."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    _enable_cartography(backend)
    _set_threshold(backend, threshold=2)
    _seed_stable_nodes(backend, count=4)
    backend.store.store_cluster_node(
        cluster_id="cluster:left",
        summary="grouped",
        member_ids=["NODE_000", "NODE_001", "NODE_002"],
    )

    status = backend.get_workflow_status()
    # Only one stable node remains unclustered → 1 ≤ threshold 2 → no poke.
    assert "cartography" not in _pokes(status)
