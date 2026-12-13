"""Cross-provider intent parity (parity of intent, not of paths).

Every registered adapter composes the same source bundles and must satisfy the
same intents — a main persona, a native subagent definition, a discoverable
skill per capability, and root guidance — even though each renders to a
different harness-native location and format, under a different artifact kind.

Hook registration is the one intent that is not universal in shape: Claude Code
and Codex each write a hook registry of their own, while OpenCode's hooks ride
the same file as its MCP routing (one `plugin` entry), so it satisfies that
intent through `harness_mcp_routing` rather than through a separate target.
"""

from __future__ import annotations

import copy
from pathlib import Path

from openphysics.adapters import regenerate
from openphysics.project import DEFAULT_CONFIG

_HARNESSES = ("claude_code", "codex", "opencode")


def _regenerate(tmp_path: Path):
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [m for m in config["staff"] if m.get("slot") == "main"] + [
        {
            "uid": "sub-calculator",
            "slot": "subagent",
            "enabled": True,
            "roles": ["calculator"],
            "model": None,
            "effort": None,
        }
    ]
    return regenerate(
        tmp_path, staff=staff, capabilities=config["capabilities"], harnesses=_HARNESSES
    )


def _kinds(result, harness: str) -> set[str]:
    return {t.artifact_kind for t in result.per_harness[harness].targets}


def test_each_intent_satisfied_by_both_harnesses(tmp_path: Path) -> None:
    result = _regenerate(tmp_path)
    # intent → the artifact_kind each harness uses to satisfy it (different paths,
    # same intent).
    intent_kinds = {
        "main persona": {
            "claude_code": "main_agent_persona",
            "codex": "main_agent_persona",
            "opencode": "main_agent_persona",
        },
        "subagent definition": {
            "claude_code": "custom_agent_definition",
            "codex": "codex_custom_agent",
            "opencode": "custom_agent_definition",
        },
        "root guidance": {
            "claude_code": "canon_project_instructions",
            "codex": "root_project_instructions",
            "opencode": "root_project_instructions",
        },
        "attribution hooks": {
            "claude_code": "harness_hooks_settings",
            "codex": "harness_hooks_settings",
            # OpenCode registers its plugin as a key of the same config file
            # that carries the MCP routing, so one target satisfies both.
            "opencode": "harness_mcp_routing",
        },
    }
    for intent, per_harness in intent_kinds.items():
        for harness, kind in per_harness.items():
            assert kind in _kinds(result, harness), f"{harness} missing intent: {intent}"


def test_subagent_definition_covers_same_roles(tmp_path: Path) -> None:
    result = _regenerate(tmp_path)

    def subagent_bundles(harness: str, kind: str) -> set[str]:
        return {
            t.bundle_id
            for t in result.per_harness[harness].targets
            if t.artifact_kind == kind and t.bundle_id and t.bundle_id.startswith("staff.")
        }

    claude = subagent_bundles("claude_code", "custom_agent_definition")
    codex = subagent_bundles("codex", "codex_custom_agent")
    # OpenCode renders the main persona as an agent definition too, so its set is
    # the subagents plus the main slot; the subagent half must match the others.
    opencode = subagent_bundles("opencode", "custom_agent_definition")
    main_bundles = {
        t.bundle_id
        for t in result.per_harness["opencode"].targets
        if t.artifact_kind == "main_agent_persona"
    }
    # Same subagent roles rendered natively on all three (a calculator subagent
    # composes its paired critic, so the set is non-trivial).
    assert claude == codex and claude
    assert opencode - main_bundles == claude
    assert main_bundles <= opencode


def test_same_capabilities_surface_as_skills(tmp_path: Path) -> None:
    result = _regenerate(tmp_path)

    def capability_bundles(harness: str) -> set[str]:
        return {
            t.bundle_id
            for t in result.per_harness[harness].targets
            if t.bundle_id and t.bundle_id.startswith("capability.")
        }

    assert capability_bundles("claude_code") == capability_bundles("codex")
    assert capability_bundles("codex") == capability_bundles("opencode")
    assert capability_bundles("codex")  # capabilities are actually rendered
