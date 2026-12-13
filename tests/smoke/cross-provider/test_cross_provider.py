"""Cross-provider portability smoke.

Exercises both provider adapters end-to-end through the surfaces that
make their behavior portable: capability reporting, readiness checks
(including the ``mcp_transport`` row on Codex), and hook
matchers / envelope translation. No live harness install is required.

Pytest-driven smoke fixture; runs alongside the unit/integration suites.
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path

import pytest

from openphysics.adapters import claude_code as claude_code_adapter
from openphysics.adapters import codex as codex_adapter
from openphysics.hooks._envelopes import claude_code as claude_envelope
from openphysics.hooks._envelopes import codex as codex_envelope
from openphysics.providers.base import ProviderAdapter, ProviderCapabilities
from openphysics.providers.claude_code import ClaudeCodeAdapter
from openphysics.providers.codex import CodexAdapter


_PROVIDERS: tuple[tuple[str, type[ProviderAdapter]], ...] = (
    ("claude_code", ClaudeCodeAdapter),
    ("codex", CodexAdapter),
)


@pytest.mark.parametrize("provider_name,provider_cls", _PROVIDERS)
def test_provider_capabilities_round_trip(
    tmp_path: Path, provider_name: str, provider_cls: type[ProviderAdapter]
) -> None:
    """Both adapters return a populated ``ProviderCapabilities`` envelope
    with non-empty status fields and stable provider_name."""
    if provider_name == "claude_code":
        adapter = ClaudeCodeAdapter(claude_home=tmp_path / "claude")
    else:
        adapter = CodexAdapter(codex_home=tmp_path / "codex")
    caps = adapter.capabilities()
    assert isinstance(caps, ProviderCapabilities)
    assert caps.skills in {
        "exact",
        "approximate",
        "advisory_only",
        "unsupported",
        "invalid",
    }
    assert adapter.provider_name == provider_name


@pytest.mark.parametrize(
    "envelope_module,strategy",
    [
        (claude_envelope, "updated_input"),
        (codex_envelope, "updated_input"),
    ],
)
def test_layer_1_envelope_translators_round_trip(envelope_module, strategy):
    """Both Layer-1 harness translators map ``agent_id`` →
    ``subagent_session_id`` and declare the ``updated_input`` strategy.
    """
    assert envelope_module.pre_call_strategy() == strategy
    raw = {
        "hook_event_name": "PreToolUse",
        "tool_name": "mcp__openphysics__comm_get_brief",
        "tool_input": {"brief_id": "brief-1"},
        "agent_id": "agent-X",
    }
    envelope = envelope_module.translate(raw)
    assert envelope.subagent_session_id == "agent-X"
    assert envelope.event == "PreToolUse"


def test_both_adapters_invoke_pre_call_with_harness_flag(tmp_path: Path) -> None:
    """The shared hook command shape (`<interp> -m <module> --harness <name>`)
    is byte-stable across adapters; only the ``--harness`` flag differs.
    """
    cc_cmd = claude_code_adapter._hook_command("openphysics.hooks.pre_call")
    cx_cmd = codex_adapter._hook_command("openphysics.hooks.pre_call")
    interp = shlex.quote(sys.executable)
    assert cc_cmd.startswith(interp + " ")
    assert cx_cmd.startswith(interp + " ")
    assert cc_cmd.endswith("--harness claude_code")
    assert cx_cmd.endswith("--harness codex")
    assert "openphysics.hooks.pre_call" in cc_cmd
    assert "openphysics.hooks.pre_call" in cx_cmd


def test_codex_readiness_includes_transport_row(tmp_path: Path) -> None:
    """Contract: Codex readiness output exposes
    ``mcp_transport`` so the capability-matrix backstop is observable.
    """
    adapter = CodexAdapter(codex_home=tmp_path / "codex")
    adapter.run_setup_action("fix_mcp_routing", tmp_path)
    transport = next(
        c for c in adapter.readiness_checks(tmp_path) if c.id == "mcp_transport"
    )
    assert transport.status == "ready"


def test_claude_code_readiness_blocks_on_missing_config_with_setup_action(
    tmp_path: Path,
) -> None:
    """When no ``.mcp.json`` exists yet, readiness reports ``blocking``
    with a setup_action_id — a recoverable block the wizard surfaces as a
    one-click fix.
    """
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / "claude")
    project_root = tmp_path / "project"
    project_root.mkdir()
    checks = adapter.readiness_checks(project_root)
    config_check = next(c for c in checks if c.id == "mcp_config")
    assert config_check.status == "blocking"
    assert config_check.setup_action_id == (
        f"{adapter.provider_name}.{adapter.create_mcp_config_action_id}"
    )
