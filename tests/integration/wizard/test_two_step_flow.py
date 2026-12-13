"""End-to-end two-step wizard flow.

The wizard's Step-1-submit POSTs Step 1 fields to ``POST /project/initialize``
which creates ``.openphysics/``, writes ``config.json`` + ``daemon.json``,
composes skills, and runs the chosen provider's setup action (so the
harness has OpenPhysics MCP wired by the time Step 2 opens). Step-2-submit
POSTs the accepted Step 2 fields to ``POST /project/wizard-step2/commit``,
which writes them atomically into ``config.json``.

Per ``daemon-api-contract.md`` §Project Lifecycle
success checklist.
"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.project import ProjectPaths


def _effective_config(project_root) -> dict:
    """The cascade-merged effective config (install-default → user → project).

    The project ``config.json`` stores only this project's deviations from the
    layer below it (the #86 sparse-overrides model), so a committed value that
    equals the default is intentionally absent on disk. Tests assert what the
    committed fields *resolve to*, which is the effective config — not the sparse
    file.
    """
    return ProjectPaths(project_root).load_config()


STEP1 = {
    "provider": "claude_code",
    "assistant_orchestrator": "split",
}

STEP2_PAYLOAD = {
    "research_question": (
        "Compute the leading-order finite-temperature correction to the "
        "effective potential and check against the high-temperature limit."
    ),
    "conventions": ["hbar=c=k_B=1", "gauge: Lorenz"],
    "capabilities": {"mathematica": True, "latex": True, "literature": False},
    "make_plan_if_none_present": True,
    "knowledge_source_strictness": "graph-or-papers",
    "max_rounds": 4,
    "verdict_threshold": "WARNING",
}


def test_step1_submit_initializes_project_with_harness_wired(project_root) -> None:
    """Step 1 → /project/initialize produces a ready-to-work project.

    Concretely: ``.openphysics/`` exists, ``config.json`` carries the
    Step 1 fields, composed skills materialize under ``.openphysics/``
    (the chosen provider's role bundles), and the harness-side MCP
    config (``.mcp.json`` for Claude Code) was written by the provider
    setup action. ``daemon.json`` is the running-daemon lockfile and
    is published by the daemon runtime, not by ``/project/initialize``
    itself — it's exercised by the parity test that spawns a real
    daemon subprocess.
    """
    client = TestClient(create_app(project_root=project_root))
    response = client.post("/project/initialize", json=STEP1)
    assert response.status_code == 200
    assert response.json().get("initialized") is True

    dotdir = project_root / ".openphysics"
    assert dotdir.exists() and dotdir.is_dir()

    # The on-disk config.json holds only the project scope's deviations from
    # the cascade (a chosen value equal to the install default elides), so
    # Step-1 fields are asserted on the *effective* config.
    config = ProjectPaths(project_root).load_config()
    assert config["provider"] == "claude_code"
    # split-AO is the staffing: the Assistant and Orchestrator are two main members.
    main_role_sets = {
        frozenset(m.get("roles") or ())
        for m in config["staff"]
        if m.get("slot") == "main"
    }
    assert main_role_sets == {frozenset({"assistant"}), frozenset({"orchestrator"})}

    # Composed skills materialize on init: the chosen provider's CLAUDE.md and
    # the persona skills the mains invoke must be on disk before Step 2 opens.
    generated = dotdir / "generated"
    skills = project_root / ".claude" / "skills"
    # Split-AO: one persona skill per main role, and `openphysics` is the
    # authored guide that asks which of the two the thread is.
    assert (skills / "openphysics-orchestrator" / "SKILL.md").exists(), (
        "Composed openphysics-orchestrator skill missing under .claude/skills/"
    )
    assert (skills / "openphysics-assistant" / "SKILL.md").exists(), (
        "Composed openphysics-assistant skill missing under .claude/skills/"
    )
    assert (
        "Ask the user which of the two this thread should be"
        in (skills / "openphysics" / "SKILL.md").read_text(encoding="utf-8")
    )
    assert (generated / "claude_code" / "CLAUDE.md").exists(), (
        "Composed CLAUDE.md missing for the chosen provider"
    )

    # Provider setup action ran: Claude Code writes .mcp.json at the
    # project root with the openphysics MCP server entry.
    mcp_json_path = project_root / ".mcp.json"
    assert mcp_json_path.exists(), ".mcp.json not created by provider setup"
    mcp = json.loads(mcp_json_path.read_text())
    assert "openphysics" in (mcp.get("mcpServers") or {})


def test_init_joint_seeds_one_merged_main(project_root) -> None:
    """``assistant_orchestrator: "joint"`` at init seeds one merged main member;
    the choice is a Step-1 preference and is never persisted as a config field."""
    client = TestClient(create_app(project_root=project_root))
    response = client.post(
        "/project/initialize",
        json={"provider": "claude_code", "assistant_orchestrator": "joint"},
    )
    assert response.status_code == 200
    assert response.json().get("initialized") is True

    config = json.loads(
        (project_root / ".openphysics" / "config.json").read_text()
    )
    main_role_sets = {
        frozenset(m.get("roles") or ())
        for m in config["staff"]
        if m.get("slot") == "main"
    }
    assert main_role_sets == {frozenset({"assistant", "orchestrator"})}
    # The Step-1 choice shapes the staffing only — it is not a stored field.
    assert "assistant_orchestrator" not in config
    assert "mode" not in (config.get("state") or {})

    # joint-AO composes one merged main persona, rendered under both role
    # stems and under the bare `openphysics` entry point.
    skills = project_root / ".claude" / "skills"
    merged = (skills / "openphysics" / "SKILL.md").read_text(encoding="utf-8")
    assert "Ask the user which of the two this thread should be" not in merged
    for stem in ("openphysics-assistant", "openphysics-orchestrator"):
        assert (skills / stem / "SKILL.md").exists()


def test_step2_commit_writes_accepted_fields_atomically(project_root) -> None:
    """Step 2 commit writes the accepted Step 2 fields into config.json.

    Atomic: a successful commit leaves a config.json with every accepted
    field; a validation failure leaves the prior config.json untouched.
    """
    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=STEP1).json().get(
        "initialized"
    ) is True

    before_text = (project_root / ".openphysics" / "config.json").read_text()
    before_config = json.loads(before_text)
    assert "research_question" not in before_config or not before_config.get(
        "research_question"
    )

    response = client.post(
        "/project/wizard-step2/commit", json=STEP2_PAYLOAD
    )
    assert response.status_code == 200
    assert response.json().get("ok") is True

    after_config = _effective_config(project_root)
    assert after_config["research_question"].startswith(
        "Compute the leading-order"
    )
    assert after_config["conventions"] == ["hbar=c=k_B=1", "gauge: Lorenz"]
    assert after_config["workflow"]["max_rounds"] == 4
    assert after_config["workflow"]["verdict_threshold"] == "WARNING"
    assert after_config["workflow"]["knowledge_source_strictness"] == (
        "graph-or-papers"
    )
    assert after_config["workflow"]["make_plan_if_none_present"] is True
    assert after_config["capabilities"]["mathematica"]["enabled"] is True
    # Step 1 fields preserved across the commit (atomic patch, not replace).
    assert after_config["provider"] == "claude_code"
    # The split-AO staffing (two main members) survives the Step 2 commit.
    main_role_sets = {
        frozenset(m.get("roles") or ())
        for m in after_config["staff"]
        if m.get("slot") == "main"
    }
    assert main_role_sets == {frozenset({"assistant"}), frozenset({"orchestrator"})}


def test_step2_commit_validation_failure_leaves_config_untouched(
    project_root,
) -> None:
    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=STEP1).json().get(
        "initialized"
    ) is True
    before = (project_root / ".openphysics" / "config.json").read_text()

    response = client.post(
        "/project/wizard-step2/commit",
        json={**STEP2_PAYLOAD, "verdict_threshold": "totally-fine"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert any(e["field"] == "verdict_threshold" for e in body["errors"])

    after = (project_root / ".openphysics" / "config.json").read_text()
    assert after == before, "Failed commit must not touch config.json"


def test_step1_submit_rejects_invalid_provider_without_creating_dotdir(
    project_root,
) -> None:
    """Validation runs before any side effect: a bad provider returns
    ``{ok:false, errors:[...]}`` and ``.openphysics/`` is not created."""
    client = TestClient(create_app(project_root=project_root))
    response = client.post(
        "/project/initialize",
        json={**STEP1, "provider": "vimagent"},
    )
    body = response.json()
    assert body["ok"] is False
    assert any(e["field"] == "provider" for e in body["errors"])
    assert not (project_root / ".openphysics").exists()


def test_step1_submit_requires_bedrock_fields(project_root) -> None:
    """The daemon enforces the Step 1 bedrock fields contract: empty
    payload must be rejected (provider / assistant_orchestrator cannot be
    inferred)."""
    client = TestClient(create_app(project_root=project_root))
    response = client.post("/project/initialize", json={})
    body = response.json()
    assert body["ok"] is False
    missing = {e["field"] for e in body["errors"]}
    assert missing >= {"provider", "assistant_orchestrator"}
    assert not (project_root / ".openphysics").exists()


def test_wizard_endpoint_is_non_mutating(project_root) -> None:
    """``POST /project/wizard`` is the inline validator for the wizard
    panel; it must not create ``.openphysics/`` or commit project state."""
    client = TestClient(create_app(project_root=project_root))
    client.post(
        "/project/wizard",
        json={"step": 1, "provider": "codex", "assistant_orchestrator": "joint"},
    )
    assert not (project_root / ".openphysics").exists()
