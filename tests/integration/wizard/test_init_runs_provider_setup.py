"""``POST /project/initialize`` runs the chosen provider's setup
actions on the transition from uninitialized → initialized. This is what
guarantees the harness MCP transport is wired by the time the wizard
opens Step 2 (so the ``setting.set_config`` MCP tool is reachable).
"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from openphysics.daemon import create_app


STEP1_CLAUDE = {
    "provider": "claude_code",
    "assistant_orchestrator": "split",
}

STEP1_CODEX = {
    "provider": "codex",
    "assistant_orchestrator": "split",
}


def test_init_with_claude_code_writes_mcp_json(project_root) -> None:
    client = TestClient(create_app(project_root=project_root))
    response = client.post("/project/initialize", json=STEP1_CLAUDE)
    assert response.status_code == 200
    body = response.json()
    assert body.get("initialized") is True

    mcp_json_path = project_root / ".mcp.json"
    assert mcp_json_path.exists(), ".mcp.json was not created by init"
    mcp = json.loads(mcp_json_path.read_text())
    openphysics_entry = (mcp.get("mcpServers") or {}).get("openphysics")
    assert openphysics_entry is not None
    # alwaysLoad exempts the OpenPhysics server from Claude Code's MCP tool
    # search so its tools are inline from turn 1 (GUI #4).
    assert openphysics_entry.get("alwaysLoad") is True


def test_init_with_codex_writes_to_codex_home(project_root) -> None:
    # The autouse _isolate_codex_home fixture redirects CODEX_HOME to a
    # per-test scratch dir; read it back from the env to verify what
    # the codex setup action actually wrote there.
    import os

    codex_home = os.environ.get("CODEX_HOME")
    assert codex_home, "_isolate_codex_home fixture should have set CODEX_HOME"

    client = TestClient(create_app(project_root=project_root))
    response = client.post("/project/initialize", json=STEP1_CODEX)
    assert response.status_code == 200
    assert response.json().get("initialized") is True

    from pathlib import Path

    config_toml = Path(codex_home) / "config.toml"
    assert config_toml.exists(), "Codex setup did not write config.toml"
    text = config_toml.read_text()
    assert "openphysics" in text


def test_init_claude_code_auto_whitelist_default_writes_allow_rule(project_root) -> None:
    """Default (``integration.auto_whitelist_tools`` unset → True): init pre-approves
    the OpenPhysics MCP tools by writing the ``mcp__openphysics`` allow rule into
    ``.claude/settings.local.json``."""
    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=STEP1_CLAUDE).status_code == 200

    settings = json.loads(
        (project_root / ".claude" / "settings.local.json").read_text()
    )
    assert "mcp__openphysics" in (settings.get("permissions") or {}).get("allow", [])
    # Enablement is unconditional — the server must load for OpenPhysics to function.
    assert "openphysics" in settings.get("enabledMcpjsonServers", [])


def test_init_claude_code_auto_whitelist_off_skips_allow_rule(project_root) -> None:
    """``auto_whitelist_tools=False`` (user-global consent declined): init still writes
    the ``.mcp.json`` transport and enables the server, but does NOT pre-approve the
    OpenPhysics tools — Claude Code prompts on each tool call instead."""
    from openphysics import global_config

    global_config.save_global_config({"integration": {"auto_whitelist_tools": False}})

    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=STEP1_CLAUDE).status_code == 200

    # Transport is always written, regardless of the consent choice.
    mcp = json.loads((project_root / ".mcp.json").read_text())
    assert (mcp.get("mcpServers") or {}).get("openphysics") is not None

    # settings.local.json still enables the server, but carries no allow rule.
    settings = json.loads(
        (project_root / ".claude" / "settings.local.json").read_text()
    )
    assert "openphysics" in settings.get("enabledMcpjsonServers", [])
    assert "mcp__openphysics" not in (settings.get("permissions") or {}).get("allow", [])


def test_init_consent_payload_persists_user_global_and_gates_whitelist(project_root) -> None:
    """Page-1 consent rides the init payload (it cannot be written via a pre-init
    settings patch — the daemon rejects config writes until the project DB exists).
    Init applies it at user-global scope BEFORE the provider setup action, so
    declining auto-whitelist on a cold first run both persists machine-wide AND
    skips the settings.local.json allow rule on that same init."""
    from openphysics import global_config

    client = TestClient(create_app(project_root=project_root))
    response = client.post(
        "/project/initialize",
        json={
            **STEP1_CLAUDE,
            "consent": {
                "transcript_reading": False,
                "auto_whitelist_tools": False,
                "dont_ask_again": True,
            },
        },
    )
    assert response.status_code == 200
    assert response.json().get("initialized") is True

    # Persisted at user-global scope (machine-wide; survives across projects).
    integration = global_config.load_global_config().get("integration") or {}
    assert integration.get("transcript_reading") is False
    assert integration.get("auto_whitelist_tools") is False
    assert integration.get("suppress_consent_prompt") is True

    # The setup action that ran during init honored the decline: transport written,
    # but no blanket allow rule.
    assert (project_root / ".mcp.json").exists()
    settings = json.loads(
        (project_root / ".claude" / "settings.local.json").read_text()
    )
    assert "mcp__openphysics" not in (settings.get("permissions") or {}).get("allow", [])


def test_settings_resolved_pre_init_exposes_integration_consent(project_root) -> None:
    """The wizard's page-1 consent zone reads ``/settings/resolved`` BEFORE init to
    prefill the user-global integration toggles. The read must succeed pre-init
    (pure cascade, no DB) and reflect a prior "don't ask again" so the zone stays
    suppressed across projects."""
    from openphysics import global_config

    client = TestClient(create_app(project_root=project_root))

    # Fresh machine: behaviour-preserving defaults, consent not yet recorded.
    integ = client.get("/settings/resolved").json()["effective"]["integration"]
    assert integ["transcript_reading"] is True
    assert integ["auto_whitelist_tools"] is True
    assert integ["suppress_consent_prompt"] is False

    # A prior project recorded a user-global choice with "don't ask again".
    global_config.save_global_config(
        {"integration": {"transcript_reading": False, "suppress_consent_prompt": True}}
    )
    integ2 = client.get("/settings/resolved").json()["effective"]["integration"]
    assert integ2["transcript_reading"] is False
    assert integ2["suppress_consent_prompt"] is True
    # The read never required a project to exist.
    assert client.get("/health").json().get("initialized") is False


def test_reinit_with_changed_provider_wires_new_harness(project_root) -> None:
    """The wizard Back button can re-init an already-initialized project under a
    different provider. ``initialize_project`` runs setup actions only on the
    first-init transition, so the daemon must re-run them on a provider switch —
    otherwise the new harness's transport (here Codex ``config.toml``) is never
    wired and Step 2's MCP fill-helper is unreachable."""
    import os
    from pathlib import Path

    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=STEP1_CLAUDE).status_code == 200
    assert (project_root / ".mcp.json").exists()

    codex_home = os.environ.get("CODEX_HOME")
    assert codex_home, "_isolate_codex_home fixture should have set CODEX_HOME"
    config_toml = Path(codex_home) / "config.toml"
    assert not config_toml.exists(), "claude-only init must not write codex routing"

    # Re-init (already initialized) under codex — the Back→change-provider path.
    response = client.post("/project/initialize", json=STEP1_CODEX)
    assert response.status_code == 200
    assert response.json().get("initialized") is True
    assert config_toml.exists(), "provider switch on re-init did not wire codex"
    assert "openphysics" in config_toml.read_text()


def test_init_returns_error_envelope_when_provider_setup_fails(
    project_root, monkeypatch
) -> None:
    """Provider-setup failure during init must surface as
    ``{ok: false, errors: [{field: "_provider_setup", ...}]}``."""
    from openphysics.providers import codex as codex_module

    def _boom(self, action_id, project_root):  # noqa: ARG001
        raise RuntimeError("synthetic provider setup failure")

    monkeypatch.setattr(codex_module.CodexAdapter, "run_setup_action", _boom)

    client = TestClient(create_app(project_root=project_root))
    response = client.post("/project/initialize", json=STEP1_CODEX)
    assert response.status_code == 200
    body = response.json()
    assert body.get("ok") is False
    fields = [e["field"] for e in body.get("errors", [])]
    assert "_provider_setup" in fields
    # No-rollback contract: .openphysics/ remains so the user can retry
    # via POST /provider/setup-action without losing project state.
    assert (project_root / ".openphysics").exists()


def test_init_reports_a_refused_codex_config_edit_with_its_remedy(
    project_root,
) -> None:
    """A global Codex config the editor will not register the hooks in: the
    configure step writes what it can and fails with the refusal and what to
    do about it, which init reports as its ``_provider_setup`` error."""
    from openphysics.providers.codex_paths import resolve_codex_paths

    config = resolve_codex_paths().config_path
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("hooks = 5\n", encoding="utf-8")

    client = TestClient(create_app(project_root=project_root))
    response = client.post("/project/initialize", json=STEP1_CODEX)

    assert response.status_code == 200
    body = response.json()
    assert body.get("ok") is False
    assert body["errors"] == [
        {
            "field": "_provider_setup",
            "message": (
                f"{config} holds hooks in a form OpenPhysics does not edit. "
                f"Repair {config}, then run 'Fix MCP Routing'."
            ),
        }
    ]
    assert config.read_text(encoding="utf-8") == (
        'project_root_markers = [".git", ".openphysics"]\nhooks = 5\n'
    )
    assert (project_root / ".codex" / "config.toml").is_file()


def test_init_with_opencode_retires_a_stray_artifact_then_configures(
    project_root,
) -> None:
    """OpenCode declares two setup actions. Init runs one — configure, which
    retires first — so the harness is wired over a workspace no longer carrying
    another harness's OpenPhysics artifacts. Dismissing the coexistence
    warnings hides rows nobody has read; it does not run."""
    prior = project_root / ".claude" / "skills" / "openphysics-mystery"
    prior.mkdir(parents=True)
    # The shape the retire action verifies before removing anything: an
    # `openphysics-` directory holding one SKILL.md whose frontmatter names it.
    (prior / "SKILL.md").write_text(
        "---\nname: openphysics-mystery\ndescription: from a Claude Code compose.\n---\n\nbody\n",
        encoding="utf-8",
    )
    mine = project_root / ".claude" / "skills" / "my-own-skill"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text(
        "---\nname: my-own-skill\ndescription: mine.\n---\n\nbody\n", encoding="utf-8"
    )

    client = TestClient(create_app(project_root=project_root))
    response = client.post(
        "/project/initialize",
        json={"provider": "opencode", "assistant_orchestrator": "split"},
    )
    assert response.status_code == 200
    assert response.json().get("initialized") is True

    # configure ran: the owned keys are in the project's own config file.
    config = json.loads(
        (project_root / ".opencode" / "opencode.json").read_text(encoding="utf-8")
    )
    assert "openphysics" in (config.get("mcp") or {})
    assert config.get("plugin"), "the plugin entry is one of the two owned keys"

    # the retire pass inside configure ran, and took only what OpenPhysics wrote.
    assert not prior.exists(), "init left a previous harness's OpenPhysics skill"
    assert (mine / "SKILL.md").exists(), "init took a skill OpenPhysics never wrote"
    # dismiss_coexistence_findings did not: nothing was acknowledged for the user.
    assert not (project_root / ".openphysics" / "coexistence_dismissals.json").exists()

    # Nothing is left for the sweep to report about that skill.
    checks = client.get("/readiness").json()["checks"]
    coexistence = [c for c in checks if c["id"].startswith("opencode_coexistence")]
    assert not any("openphysics-mystery" in c["message"] for c in coexistence), (
        coexistence
    )


def test_init_with_opencode_on_a_clean_project_still_configures(project_root) -> None:
    """Nothing to retire is the ordinary case: the retire pass finds no
    marker-verified artifact, reports so, and configure runs behind it."""
    client = TestClient(create_app(project_root=project_root))
    response = client.post(
        "/project/initialize",
        json={"provider": "opencode", "assistant_orchestrator": "split"},
    )
    assert response.status_code == 200
    assert response.json().get("initialized") is True

    config = json.loads(
        (project_root / ".opencode" / "opencode.json").read_text(encoding="utf-8")
    )
    assert "openphysics" in (config.get("mcp") or {})


def test_reinit_switching_to_opencode_retires_the_old_harness(
    project_root,
) -> None:
    """The Back-button switch re-inits through ``/project/initialize``, whose
    already-initialized branch runs the provider's initial setup. A switch away
    from Claude Code is exactly when a previous harness's artifacts are on
    disk."""
    from openphysics.providers.claude_code.setup_actions import (
        _OPENPHYSICS_IMPORT_BLOCK_HEADER,
    )

    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=STEP1_CLAUDE).status_code == 200

    prior = project_root / ".claude" / "skills" / "openphysics-mystery"
    prior.mkdir(parents=True, exist_ok=True)
    (prior / "SKILL.md").write_text(
        "---\nname: openphysics-mystery\ndescription: from the Claude Code compose.\n---\n\nbody\n",
        encoding="utf-8",
    )
    # The Claude Code init wrote its managed import block into CLAUDE.md; the
    # user's own prose sits outside it.
    claude_md = project_root / "CLAUDE.md"
    assert _OPENPHYSICS_IMPORT_BLOCK_HEADER in claude_md.read_text(encoding="utf-8")
    claude_md.write_text(
        claude_md.read_text(encoding="utf-8") + "\n## My rules\n\nAlways cite sources.\n",
        encoding="utf-8",
    )

    response = client.post(
        "/project/initialize",
        json={"provider": "opencode", "assistant_orchestrator": "split"},
    )
    assert response.status_code == 200
    assert response.json().get("initialized") is True

    # The switch wired the new harness: configure ran.
    config = json.loads(
        (project_root / ".opencode" / "opencode.json").read_text(encoding="utf-8")
    )
    assert "openphysics" in (config.get("mcp") or {})

    # ... behind a retire pass that took both classes of previous-harness
    # artifact and left the user's prose where it was.
    assert not prior.exists(), "the provider switch left a prior harness's skill"
    text = claude_md.read_text(encoding="utf-8")
    assert _OPENPHYSICS_IMPORT_BLOCK_HEADER not in text
    assert "Always cite sources." in text

    checks = client.get("/readiness").json()["checks"]
    collisions = [
        c for c in checks if c["id"] == "opencode_coexistence_skill_collision"
    ]
    assert not collisions, collisions
    assert not (project_root / ".openphysics" / "coexistence_dismissals.json").exists()


def test_a_locked_artifact_is_left_and_reported_rather_than_raising(
    project_root,
) -> None:
    """A retire pass that cannot read a tree says so and goes on; the switch
    still configures the incoming harness."""
    import os
    import stat

    if os.geteuid() == 0:
        import pytest

        pytest.skip("root ignores the directory mode this test depends on")

    skills = project_root / ".claude" / "skills"
    prior = skills / "openphysics-mystery"
    prior.mkdir(parents=True)
    (prior / "SKILL.md").write_text(
        "---\nname: openphysics-mystery\ndescription: from a Claude Code compose.\n---\n\nbody\n",
        encoding="utf-8",
    )
    skills.chmod(0o300)  # write+execute, no read: the listing raises
    try:
        client = TestClient(create_app(project_root=project_root))
        response = client.post(
            "/project/initialize",
            json={"provider": "opencode", "assistant_orchestrator": "split"},
        )
        assert response.status_code == 200
        assert response.json().get("initialized") is True

        config = json.loads(
            (project_root / ".opencode" / "opencode.json").read_text(encoding="utf-8")
        )
        assert "openphysics" in (config.get("mcp") or {})

        checks = client.get("/readiness").json()["checks"]
        unreadable = [c for c in checks if c["id"].startswith("opencode_unreadable")]
        assert unreadable, [c["id"] for c in checks]
    finally:
        skills.chmod(stat.S_IRWXU)
    assert (prior / "SKILL.md").exists(), "an unreadable tree was retired anyway"


def test_switching_provider_through_settings_retires_and_configures(
    project_root,
) -> None:
    """``POST /settings/provider`` — the extension's provider picker and
    ``openphysics settings provider`` — wires the incoming harness exactly as
    initialization does: the provider's initial setup runs, so OpenCode's
    configure step retires the previous harness's OpenPhysics artifacts and
    writes the owned keys. Nothing about a switch belongs to the wizard."""
    from openphysics.providers.claude_code.setup_actions import (
        _OPENPHYSICS_IMPORT_BLOCK_HEADER,
    )

    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=STEP1_CLAUDE).status_code == 200

    prior = project_root / ".claude" / "skills" / "openphysics-mystery"
    prior.mkdir(parents=True, exist_ok=True)
    (prior / "SKILL.md").write_text(
        "---\nname: openphysics-mystery\ndescription: from the Claude Code compose.\n---\n\nbody\n",
        encoding="utf-8",
    )
    claude_md = project_root / "CLAUDE.md"
    assert _OPENPHYSICS_IMPORT_BLOCK_HEADER in claude_md.read_text(encoding="utf-8")
    claude_md.write_text(
        claude_md.read_text(encoding="utf-8") + "\n## My rules\n\nAlways cite sources.\n",
        encoding="utf-8",
    )

    response = client.post("/settings/provider", json={"provider": "opencode"})
    assert response.status_code == 200, response.text

    config = json.loads(
        (project_root / ".opencode" / "opencode.json").read_text(encoding="utf-8")
    )
    assert "openphysics" in (config.get("mcp") or {})
    assert not prior.exists(), "the settings-route switch left a prior harness's skill"
    text = claude_md.read_text(encoding="utf-8")
    assert _OPENPHYSICS_IMPORT_BLOCK_HEADER not in text
    assert "Always cite sources." in text

    # Retiring without composing would leave the workspace carrying neither
    # harness's artifacts, so the switch renders the incoming one too.
    skills = sorted(
        entry.name for entry in (project_root / ".opencode" / "skill").iterdir()
    )
    assert skills, "the switch retired the old harness and rendered nothing"
    assert (project_root / ".opencode" / "agent" / "openphysics-calculator.md").is_file()

    # Setting the provider to what it already is runs nothing.
    marker = project_root / ".claude" / "skills" / "openphysics-again"
    marker.mkdir(parents=True)
    (marker / "SKILL.md").write_text(
        "---\nname: openphysics-again\ndescription: x\n---\n\nbody\n", encoding="utf-8"
    )
    assert client.post("/settings/provider", json={"provider": "opencode"}).status_code == 200
    assert marker.exists()


import pytest  # noqa: E402

from openphysics.providers.opencode import probe as opencode_probe  # noqa: E402


@pytest.mark.parametrize(
    ("major", "plugin_key", "server_path"),
    [(2, "plugins", ("mcp", "servers", "openphysics")), (1, "plugin", ("mcp", "openphysics"))],
)
def test_init_with_opencode_writes_the_installed_major_s_forms_on_the_first_pass(
    project_root, opencode_stub, major, plugin_key, server_path
) -> None:
    """The installed major is resolved before the configure action runs and
    before the first compose snapshots the provider, so a project initialized
    with a cold version memo is written in the installed major's form at once
    rather than in the default's and then rewritten."""
    opencode_probe.reset_version_memo()
    stub = opencode_stub(major, seed=False)

    client = TestClient(create_app(project_root=project_root))
    response = client.post(
        "/project/initialize",
        json={"provider": "opencode", "assistant_orchestrator": "split"},
    )
    assert response.status_code == 200
    assert response.json().get("initialized") is True

    assert opencode_probe.VERSION_ARGS in stub.calls
    config = json.loads(
        (project_root / ".opencode" / "opencode.json").read_text(encoding="utf-8")
    )
    node = config
    for key in server_path:
        node = node[key]
    assert node["command"][1:4] == ["-P", "-m", "openphysics.mcp.server"]
    assert config.get(plugin_key)
    assert ({"plugin", "plugins"} - {plugin_key}).isdisjoint(config)
    capabilities = client.get("/provider/capabilities").json()["capabilities"]
    assert capabilities["harness_major"] == major
    assert capabilities["skill_command_prefix"] == {1: "/", 2: "@"}[major]


@pytest.mark.parametrize(
    ("provider", "previous_tree", "configured"),
    [
        ("claude_code", (".opencode", "skill"), ".mcp.json"),
        ("codex", (".claude", "skills"), ".codex/config.toml"),
        ("opencode", (".codex", "skills"), ".opencode/opencode.json"),
    ],
)
def test_init_runs_configure_which_retires_first_for_every_adapter(
    project_root, provider, previous_tree, configured
) -> None:
    """Every adapter declares one initial action, its configure action, and
    that action runs the shared retire pass before it writes: init over a
    workspace carrying another harness's OpenPhysics skill takes that skill
    and leaves the user's own beside it."""
    from openphysics.providers.registry import provider_adapter_classes

    adapter_class = provider_adapter_classes()[provider]
    declared = {action.id for action in adapter_class().setup_actions()}
    initial = adapter_class().initial_setup_action_ids()
    assert len(initial) == 1 and set(initial) <= declared

    tree = project_root.joinpath(*previous_tree)
    prior = tree / "openphysics-mystery"
    prior.mkdir(parents=True)
    (prior / "SKILL.md").write_text(
        "---\nname: openphysics-mystery\ndescription: from another harness.\n---\n\nbody\n",
        encoding="utf-8",
    )
    mine = tree / "my-own-skill"
    mine.mkdir()
    (mine / "SKILL.md").write_text(
        "---\nname: my-own-skill\ndescription: mine.\n---\n\nbody\n", encoding="utf-8"
    )

    client = TestClient(create_app(project_root=project_root))
    response = client.post(
        "/project/initialize",
        json={"provider": provider, "assistant_orchestrator": "split"},
    )
    assert response.status_code == 200
    assert response.json().get("initialized") is True

    assert "openphysics" in (project_root / configured).read_text(encoding="utf-8")
    assert not prior.exists(), f"{provider}'s configure left another harness's skill"
    assert (mine / "SKILL.md").exists(), f"{provider}'s configure took the user's skill"


def test_switching_from_claude_code_to_codex_retires_its_config_entries(
    project_root,
) -> None:
    """The entries Claude Code's configure action wrote — the ``.mcp.json``
    server, the hook entries and the two ``settings.local.json`` strings — go
    when Codex comes in, and the user's own entries in those files stay."""
    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=STEP1_CLAUDE).status_code == 200

    mcp_json = project_root / ".mcp.json"
    config = json.loads(mcp_json.read_text(encoding="utf-8"))
    config["mcpServers"]["user-server"] = {"command": "node", "args": ["mine.js"]}
    mcp_json.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    local = project_root / ".claude" / "settings.local.json"
    settings = json.loads(local.read_text(encoding="utf-8"))
    settings["permissions"]["allow"].append("Bash(ls)")
    local.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    assert (project_root / ".claude" / "agents").is_dir()

    response = client.post("/settings/provider", json={"provider": "codex"})
    assert response.status_code == 200, response.text

    assert json.loads(mcp_json.read_text(encoding="utf-8")) == {
        "mcpServers": {"user-server": {"command": "node", "args": ["mine.js"]}}
    }
    assert json.loads(local.read_text(encoding="utf-8")) == {
        "permissions": {"allow": ["Bash(ls)"]}
    }
    hooks = json.loads(
        (project_root / ".claude" / "settings.json").read_text(encoding="utf-8")
    )
    assert "openphysics.hooks." not in json.dumps(hooks)
    assert not list((project_root / ".claude" / "agents").glob("openphysics-*.md"))
    assert not list((project_root / ".claude" / "skills").glob("openphysics-*"))
    assert "[mcp_servers.openphysics]" in (
        project_root / ".codex" / "config.toml"
    ).read_text(encoding="utf-8")


def test_switching_from_codex_to_claude_code_retires_its_project_table(
    project_root,
) -> None:
    """Codex's per-project MCP table goes when Claude Code comes in; the
    machine-global hooks Codex registered are outside the project and stay."""
    import os
    from pathlib import Path

    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=STEP1_CODEX).status_code == 200
    project_config = project_root / ".codex" / "config.toml"
    assert "[mcp_servers.openphysics]" in project_config.read_text(encoding="utf-8")
    global_config = Path(os.environ["CODEX_HOME"]) / "config.toml"
    global_before = global_config.read_text(encoding="utf-8")

    response = client.post("/settings/provider", json={"provider": "claude_code"})
    assert response.status_code == 200, response.text

    assert "[mcp_servers.openphysics]" not in project_config.read_text(encoding="utf-8")
    assert global_config.read_text(encoding="utf-8") == global_before
    assert not list((project_root / ".codex" / "agents").glob("openphysics-*.toml"))
    assert (project_root / ".mcp.json").is_file()


@pytest.mark.parametrize(
    ("first", "skills_tree", "then"),
    [
        ("claude_code", (".claude", "skills"), "codex"),
        ("codex", (".codex", "skills"), "claude_code"),
        ("opencode", (".opencode", "skill"), "claude_code"),
    ],
)
def test_a_switch_retires_the_bare_skill_a_real_compose_wrote(
    project_root, first, skills_tree, then
) -> None:
    """The main persona composes to the bare ``openphysics`` skill directory;
    a switch away retires it with the namespaced ones, and leaves no skill of
    the previous harness's compose behind."""
    client = TestClient(create_app(project_root=project_root))
    response = client.post(
        "/project/initialize", json={"provider": first, "assistant_orchestrator": "split"}
    )
    assert response.status_code == 200
    tree = project_root.joinpath(*skills_tree)
    assert (tree / "openphysics" / "SKILL.md").is_file(), "the compose wrote no bare skill"

    response = client.post("/settings/provider", json={"provider": then})
    assert response.status_code == 200, response.text

    assert not (tree / "openphysics").exists(), f"the switch to {then} left the bare skill"
    assert not list(tree.glob("openphysics-*"))
