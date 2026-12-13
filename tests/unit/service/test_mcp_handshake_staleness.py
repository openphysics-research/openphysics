"""GUI #11: MCP tool-list staleness affordance.

The MCP server posts a one-shot startup handshake (start time + registered tool
list); the daemon stores it and derives the ``mcp_tool_list_stale`` readiness
item when the config-enabled toolset drifts from the running server's set.
Absence of a handshake is absence of evidence — never staleness.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def test_handshake_stores_and_round_trips(project_root: Path) -> None:
    service = _service(project_root)
    result = service.record_mcp_handshake(
        started_at="2026-07-19T00:00:00Z", tools=["graph.get_node", "comm.write_brief"]
    )
    assert result["ok"] is True
    handshake = service._stored_mcp_handshake()
    assert handshake is not None
    assert handshake["started_at"] == "2026-07-19T00:00:00Z"
    assert service._running_server_tool_ids() == frozenset(
        {"graph.get_node", "comm.write_brief"}
    )


def test_no_handshake_yields_no_item_and_none_running_set(project_root: Path) -> None:
    service = _service(project_root)
    assert service._running_server_tool_ids() is None
    assert service._mcp_tool_list_readiness_checks() == []


def test_matching_handshake_yields_no_item(project_root: Path) -> None:
    service = _service(project_root)
    service.record_mcp_handshake(
        started_at="t", tools=sorted(service._config_enabled_tool_ids())
    )
    assert service._mcp_tool_list_readiness_checks() == []


def test_toggle_off_after_handshake_lists_removed_tools(project_root: Path) -> None:
    service = _service(project_root)
    before = service._config_enabled_tool_ids()
    assert "lit.search_inspire" in before  # literature on by default
    service.record_mcp_handshake(started_at="t", tools=sorted(before))

    # Disabling literature after the handshake removes its tools from the
    # config-enabled set; the running server still presents them.
    service.patch_config_setting(
        path="capabilities", value={"literature": {"enabled": False}}
    )
    checks = service._mcp_tool_list_readiness_checks()
    assert [c.id for c in checks] == ["mcp_tool_list_stale"]
    assert checks[0].status == "warning"
    assert "lit.search_inspire" in checks[0].message
    assert "removed" in checks[0].message


def test_toggle_on_after_handshake_lists_added_tools(project_root: Path) -> None:
    service = _service(project_root)
    # Start with literature OFF so the handshake omits its tools.
    service.patch_config_setting(
        path="capabilities", value={"literature": {"enabled": False}}
    )
    service.record_mcp_handshake(
        started_at="t", tools=sorted(service._config_enabled_tool_ids())
    )

    # Enabling literature adds its tools to the config-enabled set; the running
    # server has not registered them.
    service.patch_config_setting(
        path="capabilities", value={"literature": {"enabled": True}}
    )
    checks = service._mcp_tool_list_readiness_checks()
    assert [c.id for c in checks] == ["mcp_tool_list_stale"]
    assert "lit.search_inspire" in checks[0].message
    assert "added" in checks[0].message
