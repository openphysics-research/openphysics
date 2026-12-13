"""Cartography capability surface.

The four ``cluster.*`` MCP tools are owned by this capability so
that ``cartography.enabled=false`` removes them from the live MCP tool list
(disabled capability tools do not appear). The compute / render helpers
themselves live in
:mod:`cluster_compute` and :mod:`cluster_render` and are reachable by
daemon-side code regardless of the capability gate; only the agent-facing
MCP surface is gated here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from openphysics.common import ReadyCheck, cartography_config, cartography_enabled
from openphysics.logging import ProjectLogger
from openphysics.project import DEFAULT_CONFIG, ProjectPaths

from ..base import (
    CapabilityDefinition,
    CapabilityPlugin,
    CapabilityTool,
)


# All four cluster tools are enumerated here so the ``cartography.enabled``
# gate (``mcp/server.py:_enabled_tools`` matches ``capability_tool_name``
# against this surface) drops the whole cluster surface when cartography is
# off. The read/author split (which roles may call which) lives in
# skill-source: the author tools in the cartography capability skill's
# ``provides_tools``, the read tools in ``tool_group.cluster_read``.
CARTOGRAPHY_TOOL_NAMES: tuple[str, ...] = (
    "get_index",
    "get_cluster",
    "store_cluster",
    "delete_cluster",
)

_CARTOGRAPHY_TOOL_DESCRIPTIONS: dict[str, str] = {
    "get_index": "Enumerate clusters (the map index): id, label, summary-present, member and warning counts.",
    "get_cluster": "Read one cluster: summary, members, derived-edge neighborhood, computed warnings.",
    "store_cluster": "Create or update a cluster (upsert): partial-merge of summary and member node-labels.",
    "delete_cluster": "Delete a cluster node from the cluster graph.",
}


def _cartography_defaults() -> dict[str, Any]:
    return dict(DEFAULT_CONFIG["capabilities"]["cartography"])


@dataclass(slots=True)
class CartographyConfig:
    enabled: bool = False
    suggest_when_unclustered_count_exceeds: int = 50

    @classmethod
    def from_project(cls, paths: ProjectPaths) -> "CartographyConfig":
        config = paths.load_config()
        raw = _cartography_defaults()
        raw.update(cartography_config(config))
        return cls(
            # The feature flag alone: the MCP gate surfaces the cluster tools
            # exactly when ``capabilities.cartography.enabled`` is on.
            enabled=cartography_enabled(config),
            suggest_when_unclustered_count_exceeds=int(
                raw.get("suggest_when_unclustered_count_exceeds", 50)
            ),
        )


class CartographyCapability(CapabilityPlugin):
    """Built-in Cartography capability wrapper (cluster-graph state)."""

    definition = CapabilityDefinition(
        capability_id="cartography",
        display_name="Cartography",
        description="Build and maintain a high-level map of your research graph.",
        tool_surface=tuple(
            CapabilityTool(
                name=name,
                description=_CARTOGRAPHY_TOOL_DESCRIPTIONS[name],
                surface="mcp",
            )
            for name in CARTOGRAPHY_TOOL_NAMES
        ),
        instruction_blocks=(),
        provider_constraints=(),
    )

    def __init__(
        self,
        paths: ProjectPaths,
        config: CartographyConfig | None = None,
        *,
        logger: ProjectLogger | None = None,
    ) -> None:
        self.paths = paths
        # Live config (read per access) so a config change — the feature flag
        # and the unclustered suggestion threshold — takes effect on the next
        # tool call with no MCP restart; an injected config pins the value.
        self._config_override = config
        self.logger = logger or ProjectLogger(paths, process="daemon")

    @property
    def config(self) -> CartographyConfig:
        return self._config_override or CartographyConfig.from_project(self.paths)

    def enabled(self) -> bool:
        return self.config.enabled

    def disabled_readiness_checks(self) -> list[ReadyCheck]:
        return [
            ReadyCheck(
                id="capability_cartography_enabled",
                label="Cartography",
                status="ready",
                message="Cartography capability is disabled for this project.",
            )
        ]

    def host_readiness_checks(self) -> list[ReadyCheck]:
        return [
            ReadyCheck(
                id="capability_cartography_enabled",
                label="Cartography",
                status="ready",
                message=(
                    "Cartography capability enabled; cluster-graph state "
                    "available to Cartographer."
                ),
            )
        ]
