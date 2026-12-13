"""Codex-native subagents as custom-agent TOML.

Subagent staff render to ``<project>/.codex/agents/openphysics-<role>.toml`` where
Codex's agent loader discovers them in a trusted workspace (source map §3). Each
file is a standalone ``RawAgentRoleFileToml``: ``name`` / ``description`` /
``developer_instructions`` plus a transport-complete ``[mcp_servers.openphysics]``
entry — Codex validates each role-file ``mcp_servers`` entry's transport at parse
time (an entry without ``command``/``url`` fails as ``invalid transport`` and the
role file is dropped), so the entry mirrors the project config entry's
command/args/approval and adds ``enabled_tools``, the per-role visibility gate
over the openphysics MCP tools. ``enabled_tools`` carries the MCP-advertised
dotted tool ids directly (Codex's ToolFilter matches the bare advertised name; no
``mcp__openphysics__`` flattening). A staffing ``model`` is written verbatim
(a Codex slug, resolved by Codex at spawn) and an effort maps to
``model_reasoning_effort``; either is omitted when unset. The provider-independent
``.openphysics/agents/codex/<name>.md`` stays the contract artifact alongside it.
"""

from __future__ import annotations

import copy
import tomllib
from pathlib import Path

from openphysics.adapters import check_idempotent, regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.codex import CodexAdapter, _render_codex_agent_toml


def _staff(*, model: str | None = None, effort: str | None = None) -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    main = [m for m in config["staff"] if m.get("slot") == "main"]
    staff = main + [
        {
            "uid": "sub-calculator",
            "slot": "subagent",
            "enabled": True,
            "roles": ["calculator"],
            "model": model,
            "effort": effort,
        }
    ]
    return staff, config["capabilities"]


def _agent_toml(project: Path, name: str = "openphysics-calculator") -> dict:
    path = project / ".codex" / "agents" / f"{name}.toml"
    assert path.is_file()
    return tomllib.loads(path.read_text(encoding="utf-8"))


# --- discovery location + schema -----------------------------------------


def test_agent_toml_at_discovery_location_with_enabled_tools(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    parsed = _agent_toml(tmp_path)
    assert parsed["name"] == "openphysics-calculator"
    assert parsed["description"]
    assert "developer_instructions" in parsed and parsed["developer_instructions"].strip()
    tools = parsed["mcp_servers"]["openphysics"]["enabled_tools"]
    assert "comm.get_brief" in tools and "graph.search" in tools


def test_agent_toml_mcp_entry_is_transport_complete(tmp_path: Path) -> None:
    """The role's [mcp_servers.openphysics] entry carries its own transport and
    equals the project config entry plus enabled_tools — Codex validates the
    transport at role-file parse time, and a drifting entry would shadow the
    project one via the role's high-precedence config layer."""
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    role_entry = _agent_toml(tmp_path)["mcp_servers"]["openphysics"]
    assert role_entry["command"]
    assert "--project-root" in role_entry["args"]
    assert str(tmp_path.resolve()) in role_entry["args"]

    project_entry = tomllib.loads(
        (tmp_path / ".codex" / "config.toml").read_text(encoding="utf-8")
    )["mcp_servers"]["openphysics"]
    without_tools = {k: v for k, v in role_entry.items() if k != "enabled_tools"}
    assert without_tools == project_entry


def test_developer_instructions_match_provider_independent_md(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    md = (
        tmp_path / ".openphysics" / "agents" / "codex" / "openphysics-calculator.md"
    ).read_text(encoding="utf-8")
    parsed = _agent_toml(tmp_path)
    # The TOML carries the same composed body as the contract .md artifact.
    assert parsed["developer_instructions"].strip() == md.strip()


def test_enabled_tools_are_dotted_mcp_names_not_flattened(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    tools = _agent_toml(tmp_path)["mcp_servers"]["openphysics"]["enabled_tools"]
    # Codex matches the bare advertised name (mcp/server.py:174 registers
    # name=metadata.tool_id); the Claude-flattened mcp__openphysics__ form is wrong.
    assert all("." in t for t in tools)
    assert not any(t.startswith("mcp__") for t in tools)
    assert "cap.mathematica.evaluate" in tools  # capability tools scoped in


def test_enabled_tools_equal_composed_tool_ids(tmp_path: Path) -> None:
    """The role's enabled_tools are exactly its composed_tool_ids, in order."""
    from openphysics.skills import SkillCompositor, load_builtin_source_library
    from openphysics.skills.composer import known_tool_ids

    staff, capabilities = _staff()
    library = load_builtin_source_library()
    compositor = SkillCompositor(library, known_tool_ids=known_tool_ids())
    composition = compositor.compose(staff, capabilities)
    bundle = next(
        b for b in composition.bundles if getattr(b, "member_name", None) == "openphysics-calculator"
    )

    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))
    tools = _agent_toml(tmp_path)["mcp_servers"]["openphysics"]["enabled_tools"]
    assert tools == list(bundle.composed_tool_ids)


# --- model / effort handling ---------------------------------------------


def test_model_and_effort_mapped(tmp_path: Path) -> None:
    staff, capabilities = _staff(model="gpt-5.5", effort="high")
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    parsed = _agent_toml(tmp_path)
    # The slug reaches the role file verbatim; effort maps to the Codex key.
    assert parsed["model"] == "gpt-5.5"
    assert parsed["model_reasoning_effort"] == "high"


def test_model_and_effort_omitted_when_unset(tmp_path: Path) -> None:
    staff, capabilities = _staff(model=None, effort=None)
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    parsed = _agent_toml(tmp_path)
    # Unset inherits from the Codex session: the keys are absent, not empty.
    assert "model" not in parsed
    assert "model_reasoning_effort" not in parsed


def test_model_passthrough_is_verbatim(tmp_path: Path) -> None:
    # No alias vocabulary: an off-catalog value is written as typed, and Codex
    # is the one that resolves (or rejects) it at spawn.
    staff, capabilities = _staff(model="gpt-7-preview")
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))
    assert _agent_toml(tmp_path)["model"] == "gpt-7-preview"


def test_effort_lowercased_passthrough_for_custom_values(tmp_path: Path) -> None:
    # ReasoningEffort falls back to Custom(str) for unknown values, so a free-form
    # OpenPhysics effort is emitted lowercased rather than dropped.
    staff, capabilities = _staff(effort="Maximal")
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))
    assert _agent_toml(tmp_path)["model_reasoning_effort"] == "maximal"


# --- escaping / unit ------------------------------------------------------


def test_render_codex_agent_toml_escapes_adversarial_body() -> None:
    body = 'has """ triple quotes, a lone \\ backslash, "quotes"\nand a trailing quote"'
    out = _render_codex_agent_toml(
        name="openphysics-x",
        description='desc with "quote" and \\ slash',
        developer_instructions=body,
        model=None,
        effort=None,
        enabled_tools=["comm.get_brief"],
        mcp_command="/usr/bin/python3",
        mcp_args=["-m", "openphysics.mcp.server", "--project-root", "/tmp/p"],
        auto_whitelist=True,
    )
    parsed = tomllib.loads(out)
    assert parsed["developer_instructions"].strip() == body.strip()
    assert parsed["description"] == 'desc with "quote" and \\ slash'
    entry = parsed["mcp_servers"]["openphysics"]
    assert entry["enabled_tools"] == ["comm.get_brief"]
    assert entry["command"] == "/usr/bin/python3"
    assert entry["default_tools_approval_mode"] == "approve"


def test_render_codex_agent_toml_whitelist_declined_drops_approval_mode() -> None:
    out = _render_codex_agent_toml(
        name="openphysics-x",
        description="d",
        developer_instructions="body",
        model=None,
        effort=None,
        enabled_tools=["comm.get_brief"],
        mcp_command="/usr/bin/python3",
        mcp_args=["-m", "openphysics.mcp.server", "--project-root", "/tmp/p"],
        auto_whitelist=False,
    )
    entry = tomllib.loads(out)["mcp_servers"]["openphysics"]
    assert "default_tools_approval_mode" not in entry
    assert entry["command"] and entry["args"]


def test_an_agent_file_with_a_character_above_u_ffff_reads_back() -> None:
    """Every quoted string goes through the Codex TOML editor's string writer,
    which writes such a character as one ``\\U`` escape TOML reads, where
    ``json.dumps`` writes a surrogate pair TOML refuses."""
    astral = "\U0001d4d7 \U0001f9ea"
    out = _render_codex_agent_toml(
        name=f"openphysics-{astral}",
        description=f"Computes {astral}",
        developer_instructions=f"body {astral}",
        model=f"slug-{astral}",
        effort=f"high-{astral}",
        enabled_tools=[f"comm.{astral}"],
        mcp_command=f"/opt/{astral}/python3",
        mcp_args=["-m", "openphysics.mcp.server", "--project-root", f"/p/{astral}"],
        auto_whitelist=True,
        disabled_skills=[f"openphysics-{astral}"],
    )
    parsed = tomllib.loads(out)
    assert parsed["name"] == f"openphysics-{astral}"
    assert parsed["description"] == f"Computes {astral}"
    assert parsed["model"] == f"slug-{astral}"
    assert parsed["model_reasoning_effort"] == f"high-{astral}"
    assert parsed["skills"]["config"] == [{"name": f"openphysics-{astral}", "enabled": False}]
    entry = parsed["mcp_servers"]["openphysics"]
    assert entry["enabled_tools"] == [f"comm.{astral}"]
    assert entry["command"] == f"/opt/{astral}/python3"
    assert entry["args"][-1] == f"/p/{astral}"


def test_the_fixtures_agent_files_are_the_bytes_json_dumps_wrote(
    tmp_path: Path, monkeypatch
) -> None:
    """For a string without a character above U+FFFF the string writer's
    output is ``json.dumps``'s, so every agent file of the fixtures renders to
    the bytes it rendered to when the strings were written with it."""
    import json

    from openphysics.providers import codex_toml

    staff, capabilities = _staff(model="gpt-6-astra", effort="High")
    staff.append(
        {
            "uid": "sub-curator",
            "slot": "subagent",
            "enabled": True,
            "roles": ["curator"],
            "model": None,
            "effort": None,
        }
    )
    regenerate(tmp_path / "now", staff=staff, capabilities=capabilities, harnesses=("codex",))
    monkeypatch.setattr(codex_toml, "toml_string", json.dumps)
    regenerate(tmp_path / "then", staff=staff, capabilities=capabilities, harnesses=("codex",))

    now = sorted((tmp_path / "now" / ".codex" / "agents").glob("*.toml"))
    then = sorted((tmp_path / "then" / ".codex" / "agents").glob("*.toml"))
    assert [path.name for path in now] == [path.name for path in then]
    assert len(now) >= 2
    for current, earlier in zip(now, then):
        assert current.read_bytes() == earlier.read_bytes().replace(
            str((tmp_path / "then").resolve()).encode(), str((tmp_path / "now").resolve()).encode()
        )


# --- compatibility notes (report, don't drop) ----------------------------


def test_compatibility_notes_document_unenforceable_fields(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    result = regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))
    agent_targets = [
        t for t in result.per_harness["codex"].targets if t.target_id.startswith("codex.agent.")
    ]
    assert agent_targets
    notes = " ".join(n for t in agent_targets for n in t.compatibility_notes)
    assert "model and model_reasoning_effort are written verbatim" in notes
    assert "no role-level allowlist" in notes
    assert "spawn_agent" in notes


# --- main / capability bundles are not agents -----------------------------


def test_only_subagents_become_agent_toml(tmp_path: Path) -> None:
    from openphysics.skills import SkillCompositor, load_builtin_source_library
    from openphysics.skills.composer import known_tool_ids

    staff, capabilities = _staff()
    composition = SkillCompositor(
        load_builtin_source_library(), known_tool_ids=known_tool_ids()
    ).compose(staff, capabilities)
    # The agent-TOML set is exactly the subagent-slot bundles (a calculator
    # subagent composes its paired critic; neither mains nor capabilities appear).
    expected = {
        f"{b.member_name}.toml"
        for b in composition.bundles
        if getattr(b, "member_slot", None) == "subagent"
    }
    assert "openphysics-calculator.toml" in expected  # sanity on the fixture

    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))
    agents = {p.name for p in (tmp_path / ".codex" / "agents").glob("*.toml")}
    assert agents == expected


# --- stale cleanup --------------------------------------------------------


def test_stale_agent_toml_removed_user_files_preserved(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    agents_dir = tmp_path / ".codex" / "agents"
    (agents_dir / "openphysics-ghost.toml").write_text("name = 'ghost'\n", encoding="utf-8")
    (agents_dir / "my-own-agent.toml").write_text("name = 'mine'\n", encoding="utf-8")

    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    assert not (agents_dir / "openphysics-ghost.toml").exists()  # swept
    assert (agents_dir / "my-own-agent.toml").exists()  # user file preserved
    assert (agents_dir / "openphysics-calculator.toml").is_file()


# --- idempotency ----------------------------------------------------------


def test_agent_toml_render_is_idempotent(tmp_path: Path) -> None:
    staff, capabilities = _staff(effort="high")
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))
    path = tmp_path / ".codex" / "agents" / "openphysics-calculator.toml"
    before = path.read_text(encoding="utf-8")
    check_idempotent(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))
    assert path.read_text(encoding="utf-8") == before


# --- readiness ------------------------------------------------------------


def test_custom_agents_readiness(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    adapter = CodexAdapter(codex_home=tmp_path / "home")

    assert adapter._custom_agents_check(project).status == "warning"

    agents = project / ".codex" / "agents"
    agents.mkdir(parents=True)
    (agents / "openphysics-calculator.toml").write_text("name = 'x'\n", encoding="utf-8")
    row = adapter._custom_agents_check(project)
    assert row.status == "ready"
    assert ".codex/agents/" in row.message
