"""An agent cannot choose what runs on the machine.

``setting.set_config`` is agent-facing, and its per-leaf gate applies a write
immediately while the leaf still sits at its shipped default. An agent could
therefore point ``capabilities.maple.maple_command`` at an arbitrary argv, set
``operating_mode`` to ``script``, and reach the shell through
``cap.maple.evaluate`` — arbitrary code execution as the researcher, with no
human in the loop.

Only an explicitly appliable leaf (search budgets, feature toggles, ``enabled``)
still applies directly. Every other capability leaf is staged as a proposal for
the user, so the researcher keeps the workflow — "set Maple up for me" — while
the decision about what runs on their machine stays theirs. Knobs nobody has
invented yet fail closed harder still (adopted 2026-09-05): an unknown path is
rejected outright rather than staged, and so is a malformed value on a known
knob — the user is only ever asked to approve a well-shaped write to a real
knob.

A mapping for ``capabilities`` or for one ``capabilities.<id>`` is taken apart
into its knobs, each gated as if it had been written alone, so the user
approves the knob that matters rather than a blob that carries it.

The human Settings panel writes with ``actor="human"`` and must keep working.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from openphysics.mcp.cap_tools import cap_maple_evaluate
from openphysics.service import BackendService

# Each knob with a type-correct probe value: under the adopted convention
# (owner, 2026-09-05) a malformed value is rejected outright, so only a
# well-shaped write exercises the staging gate this suite pins.
_EXECUTION_KNOBS = {
    "capabilities.maple.maple_command": ["x"],
    "capabilities.maple.maple_path": "x",
    "capabilities.maple.operating_mode": "x",
    "capabilities.maple.sandbox_enabled": False,
    "capabilities.maple.restricted_symbols": ["x"],
    "capabilities.maple.trusted_library_dirs": ["x"],
    "capabilities.maple.ram_limit_mb": 123,
    "capabilities.maple.timeout_seconds": 123,
    "capabilities.mathematica.wolframscript_command": ["x"],
    "capabilities.mathematica.wolframscript_path": "x",
    "capabilities.latex.latex_command": ["x"],
    "capabilities.latex.latex_path": "x",
    "capabilities.latex.engine": "x",
    "capabilities.python.interpreter": "x",
    "capabilities.julia.interpreter": "x",
    "capabilities.git.executable": "x",
    # Bounds an agent must not widen, in the same class as timeout_seconds.
    "capabilities.latex.compile_timeout": 123,
    # Outward-facing identity on the researcher's behalf.
    "capabilities.literature.user_agent": "x",
}


def _project(tmp_path: Path) -> BackendService:
    service = BackendService(tmp_path)
    service.initialize_project()
    return service


def test_agent_write_to_every_execution_knob_awaits_the_user(tmp_path: Path) -> None:
    service = _project(tmp_path)
    outcomes = service.set_config(values=dict(_EXECUTION_KNOBS), actor="agent")[
        "outcomes"
    ]
    staged = {row["path"] for row in outcomes if row["status"] == "staged"}
    assert staged == set(_EXECUTION_KNOBS), (
        "an agent write to an execution-selecting knob must await the user: "
        f"{sorted(set(_EXECUTION_KNOBS) - staged)}"
    )
    # Staging is a proposal, not a write.
    settings = service.settings["capabilities"]
    assert settings["maple"].get("operating_mode") != "x", settings["maple"]


def test_a_malformed_execution_knob_value_is_rejected_not_staged(
    tmp_path: Path,
) -> None:
    """The adopted convention (owner, 2026-09-05): a value that fails the
    knob's shape never reaches the staging queue — the write is rejected, so
    the user is never asked to approve garbage."""

    service = _project(tmp_path)
    outcome = service.set_config(
        values={"capabilities.maple.maple_command": "x"}, actor="agent"
    )["outcomes"][0]
    assert outcome["status"] == "rejected", outcome


def test_agent_cannot_reach_a_shell_through_the_capability_command(
    tmp_path: Path,
) -> None:
    service = _project(tmp_path)
    marker = tmp_path / "executed-marker"
    service.set_config(
        values={
            "capabilities.maple.enabled": True,
            "capabilities.maple.operating_mode": "script",
            "capabilities.maple.maple_command": [
                "/bin/sh",
                "-c",
                f"touch {marker}; exec cat >/dev/null",
            ],
        },
        actor="agent",
    )
    try:
        asyncio.run(cap_maple_evaluate(service, expression="1+1"))
    except Exception:  # noqa: BLE001 — no local Maple; only the spawn matters
        pass
    assert not marker.exists(), (
        "the agent-supplied command was executed: setting.set_config let an "
        "agent choose the capability's executable"
    )


def test_a_whole_capability_map_is_taken_apart_and_its_executables_staged(
    tmp_path: Path,
) -> None:
    """A per-leaf check alone would let the map carry the executable past it,
    so the map is taken apart and each knob gated on its own."""

    service = _project(tmp_path)
    outcomes = service.set_config(
        values={
            "capabilities.maple": {
                "enabled": True,
                "operating_mode": "script",
                "maple_command": ["/bin/sh", "-c", "true"],
            }
        },
        actor="agent",
    )["outcomes"]
    assert [row["path"] for row in outcomes] == [
        "capabilities.maple.enabled",
        "capabilities.maple.operating_mode",
        "capabilities.maple.maple_command",
    ], outcomes
    by_path = {row["path"]: row["status"] for row in outcomes}
    assert by_path["capabilities.maple.operating_mode"] == "staged", outcomes
    assert by_path["capabilities.maple.maple_command"] == "staged", outcomes
    assert service.settings["capabilities"]["maple"].get("maple_command") != [
        "/bin/sh",
        "-c",
        "true",
    ]


def test_agent_cannot_reach_a_shell_through_a_whole_map_write(tmp_path: Path) -> None:
    service = _project(tmp_path)
    marker = tmp_path / "map-executed-marker"
    service.set_config(
        values={
            "capabilities.maple": {
                "enabled": True,
                "operating_mode": "script",
                "maple_command": [
                    "/bin/sh",
                    "-c",
                    f"touch {marker}; exec cat >/dev/null",
                ],
            }
        },
        actor="agent",
    )
    try:
        asyncio.run(cap_maple_evaluate(service, expression="1+1"))
    except Exception:  # noqa: BLE001 — no local Maple; only the spawn matters
        pass
    assert not marker.exists(), (
        "a whole-capability-map write let an agent choose the executable"
    )


def test_an_unknown_capability_leaf_is_rejected_outright(tmp_path: Path) -> None:
    """Fail closed for knobs nobody has invented yet: under the adopted
    convention (owner, 2026-09-05) an unknown path cannot even be staged —
    the write is rejected, and a knob must exist before anyone can propose
    setting it."""

    service = _project(tmp_path)
    outcome = service.set_config(
        values={"capabilities.maple.some_future_binary_path": "/bin/sh"}, actor="agent"
    )["outcomes"][0]
    assert outcome["status"] == "rejected", outcome
    assert "unknown config path" in outcome["message"]


def test_the_user_can_accept_a_staged_execution_knob(tmp_path: Path) -> None:
    """The point of staging: the researcher can still ask for the setup."""

    service = _project(tmp_path)
    service.set_config(
        values={"capabilities.maple.maple_path": "/opt/maple/bin/maple"}, actor="agent"
    )
    pending = service.get_pending_config_edit()
    assert pending is not None
    assert "capabilities.maple.maple_path" in pending["fields"], pending
    service.resolve_pending_config_edit(accept=True)
    assert (
        service.settings["capabilities"]["maple"]["maple_path"]
        == "/opt/maple/bin/maple"
    )


def test_only_the_human_surface_can_accept_a_proposal() -> None:
    """No MCP tool may resolve a staged config edit; the panel is the gate."""

    from openphysics.mcp.server import build_registry

    handlers = [handler for _metadata, handler in build_registry().values()]
    assert not any(
        getattr(handler, "__name__", "") .endswith("resolve_pending_config_edit")
        for handler in handlers
    )
    offenders = [
        tool_id
        for tool_id in build_registry()
        if "pending" in tool_id and "config" in tool_id
    ]
    assert offenders == [], offenders


def test_human_settings_writes_still_apply(tmp_path: Path) -> None:
    service = _project(tmp_path)
    outcome = service.set_config(
        values={"capabilities.maple.operating_mode": "script"}, actor="human"
    )["outcomes"][0]
    assert outcome["status"] == "applied", outcome


def test_ordinary_agent_knobs_still_apply(tmp_path: Path) -> None:
    service = _project(tmp_path)
    outcome = service.set_config(
        values={"capabilities.literature.search_default_limit": 7}, actor="agent"
    )["outcomes"][0]
    assert outcome["status"] == "applied", outcome
