"""``POST /project/upgrade`` — re-run adapter regeneration under the
authored-source-safety contract (release-process.md §"Authored Source Safety",
distribution.md §Updates).

Default mode blocks on drift (an existing file the regeneration would overwrite
with different bytes) and applies nothing; ``backup=true`` stages the
would-be-overwritten files to ``.openphysics/upgrade-backup/<ts>/`` and then
regenerates. Drift is measured against what the daemon composed at init, so an
unchanged backend upgrades as a no-op.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.version import backend_version

STEP1_CLAUDE = {"provider": "claude_code", "assistant_orchestrator": "split"}

# A daemon-composed adapter-owned (overwrite-policy) file a user could hand-edit.
_GENERATED_AMBIENT = Path(".openphysics") / "generated" / "claude_code" / "CLAUDE.md"


def _init(project_root) -> TestClient:
    client = TestClient(create_app(project_root=project_root))
    assert client.post("/project/initialize", json=STEP1_CLAUDE).status_code == 200
    return client


def test_upgrade_happy_path_regenerates_with_no_drift(project_root) -> None:
    """Unchanged backend: upgrade regenerates and reports no drift (a no-op)."""
    client = _init(project_root)
    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["blocked"] is False
    assert body["drift"] == []
    assert body["regenerated"], "expected the harness outputs to be regenerated"
    assert body["backup_dir"] is None
    assert body["version"] == backend_version()


def test_upgrade_accounts_for_the_legacy_claude_mcp_config(project_root) -> None:
    client = _init(project_root)
    path = project_root / ".mcp.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    entry = config["mcpServers"]["openphysics"]
    entry["args"] = [arg for arg in entry["args"] if arg != "-P"]
    entry["env"] = {"USER_VALUE": "kept"}
    legacy = json.dumps(config).encode()
    path.write_bytes(legacy)

    blocked = client.post("/project/upgrade", json={})
    assert blocked.status_code == 200
    assert blocked.json()["blocked"]
    assert ".mcp.json" in blocked.json()["drift"]
    assert path.read_bytes() == legacy

    applied = client.post("/project/upgrade", json={"backup": True})
    assert applied.status_code == 200
    body = applied.json()
    assert body["ok"]
    assert (project_root / body["backup_dir"] / ".mcp.json").read_bytes() == legacy
    entry["args"].insert(0, "-P")
    assert json.loads(path.read_text(encoding="utf-8")) == config


def test_upgrade_blocks_on_user_modified_file(project_root) -> None:
    """A user-modified generated file blocks the default upgrade: the drift is
    reported and NO change is applied."""
    client = _init(project_root)
    ambient = project_root / _GENERATED_AMBIENT
    edited = ambient.read_text(encoding="utf-8") + "\n<!-- USER HAND EDIT -->\n"
    ambient.write_text(edited, encoding="utf-8")

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["blocked"] is True
    assert str(_GENERATED_AMBIENT) in body["drift"]
    assert body["regenerated"] == []
    assert body["backup_dir"] is None
    # No destructive change: the user's edit is intact.
    assert ambient.read_text(encoding="utf-8") == edited


def test_upgrade_backup_mode_stages_then_regenerates(project_root) -> None:
    """``backup=true`` stages the would-be-overwritten file to the fixed
    recovery location (with the user's content) and then regenerates."""
    client = _init(project_root)
    ambient = project_root / _GENERATED_AMBIENT
    original = ambient.read_text(encoding="utf-8")
    edited = original + "\n<!-- USER HAND EDIT -->\n"
    ambient.write_text(edited, encoding="utf-8")

    response = client.post("/project/upgrade", json={"backup": True})

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["blocked"] is False
    assert str(_GENERATED_AMBIENT) in body["drift"]
    assert str(_GENERATED_AMBIENT) in body["backup"]

    backup_dir = project_root / body["backup_dir"]
    assert backup_dir.is_dir()
    assert body["backup_dir"].startswith(".openphysics/upgrade-backup/")
    # The staged copy holds the user's pre-upgrade content...
    staged = backup_dir / _GENERATED_AMBIENT
    assert staged.read_text(encoding="utf-8") == edited
    # ...and the live file was regenerated back to canonical (edit gone).
    assert "<!-- USER HAND EDIT -->" not in ambient.read_text(encoding="utf-8")
    assert ambient.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("backup", ["false", 0, None], ids=["string", "number", "null"])
def test_a_backup_that_is_no_boolean_is_refused_before_anything_is_touched(
    project_root, backup: object
) -> None:
    client = _init(project_root)
    ambient = project_root / _GENERATED_AMBIENT
    edited = ambient.read_text(encoding="utf-8") + "\n<!-- USER HAND EDIT -->\n"
    ambient.write_text(edited, encoding="utf-8")

    response = client.post("/project/upgrade", json={"backup": backup})

    assert response.status_code == 400
    assert response.json()["detail"] == "'backup' must be a boolean."
    assert ambient.read_text(encoding="utf-8") == edited
    assert not (project_root / ".openphysics" / "upgrade-backup").exists()


@pytest.mark.parametrize(
    "harnesses",
    [[1], [["claude_code"]], ["no_such_harness"]],
    ids=["number", "list", "unknown"],
)
def test_harnesses_the_route_cannot_read_are_refused_before_the_backup_is_made(
    project_root, harnesses: object
) -> None:
    client = _init(project_root)
    ambient = project_root / _GENERATED_AMBIENT
    edited = ambient.read_text(encoding="utf-8") + "\n<!-- USER HAND EDIT -->\n"
    ambient.write_text(edited, encoding="utf-8")

    response = client.post("/project/upgrade", json={"backup": True, "harnesses": harnesses})

    assert response.status_code == 400
    assert response.json()["detail"] == "harnesses must be a list of harness ids."
    assert ambient.read_text(encoding="utf-8") == edited
    assert not (project_root / ".openphysics" / "upgrade-backup").exists()


def test_upgrade_on_uninitialized_project_returns_409(project_root) -> None:
    client = TestClient(create_app(project_root=project_root))
    response = client.post("/project/upgrade", json={})
    assert response.status_code == 409


def test_startup_compose_gate_preserves_edit_so_upgrade_sees_drift(
    project_root, monkeypatch
) -> None:
    """The upgrade shim suppresses every compose the daemon would initiate on
    its own (``OPENPHYSICS_SUPPRESS_AUTONOMOUS_COMPOSE``) so a user's
    generated-file edit is not healed before ``/project/upgrade`` runs — the
    endpoint can then report it.

    Without this, the lifespan startup compose (below) would overwrite the edit
    on boot and upgrade would always see a clean tree.
    """
    _init(project_root)
    ambient = project_root / _GENERATED_AMBIENT
    edited = ambient.read_text(encoding="utf-8") + "\n<!-- EDIT -->\n"
    ambient.write_text(edited, encoding="utf-8")

    monkeypatch.setenv("OPENPHYSICS_SUPPRESS_AUTONOMOUS_COMPOSE", "1")
    with TestClient(create_app(project_root=project_root)) as client:
        body = client.post("/project/upgrade", json={}).json()

    assert body["blocked"] is True
    assert str(_GENERATED_AMBIENT) in body["drift"]
    assert ambient.read_text(encoding="utf-8") == edited


#: How long the start-up compose may take to heal the file: the bound its
#: neighbours in this directory give a real composition on a loaded host.
_HEAL_BOUND_S = 120.0


@pytest.mark.parametrize("held_s", [0.0, 1.5], ids=["as-it-is", "first-step-held"])
def test_daemon_startup_compose_heals_generated_edit_without_the_gate(
    project_root, monkeypatch, held_s: float
) -> None:
    """Control / documented behavior: without the suppression flag the daemon's
    lifespan startup compose recomposes on boot and overwrites a hand-edited
    adapter-owned generated file. This is the interaction the upgrade shim's flag
    defends against so the CLI's drift protection is not pre-empted.

    The daemon answers ``/health`` before its start-up compose has begun, and a
    stop waits only for a composition in flight, so the test waits inside the
    client until the file no longer holds the edit. The second run holds the
    start-up task's first step, so that the compose always begins after
    ``/health`` has answered."""
    import time

    from openphysics import daemon as daemon_module

    _init(project_root)
    ambient = project_root / _GENERATED_AMBIENT
    ambient.write_text(
        ambient.read_text(encoding="utf-8") + "\n<!-- EDIT -->\n", encoding="utf-8"
    )
    if held_s:
        resolve = daemon_module._resolve_harness_version

        def held(backend) -> None:
            time.sleep(held_s)
            resolve(backend)

        monkeypatch.setattr(daemon_module, "_resolve_harness_version", held)
    with TestClient(create_app(project_root=project_root)) as client:
        client.get("/health")
        deadline = time.monotonic() + _HEAL_BOUND_S
        while b"<!-- EDIT -->" in ambient.read_bytes():
            if time.monotonic() > deadline:
                pytest.fail(
                    "The start-up compose did not heal the generated file within "
                    f"{_HEAL_BOUND_S:.0f} s."
                )
            time.sleep(0.05)
    assert "<!-- EDIT -->" not in ambient.read_text(encoding="utf-8")


def test_upgrade_preserves_user_rules_region(project_root) -> None:
    """User text added to the root-guidance USER RULES region survives an
    upgrade (the region lives outside the adapter's managed block)."""
    from openphysics.providers.root_guidance import USER_RULES_MARKER

    client = _init(project_root)
    root_claude = project_root / "CLAUDE.md"
    seeded = root_claude.read_text(encoding="utf-8")
    assert USER_RULES_MARKER in seeded

    marker_line = f"{USER_RULES_MARKER}\nAlways cite sources in derivations.\n"
    root_claude.write_text(
        seeded.replace(USER_RULES_MARKER + "\n", marker_line, 1), encoding="utf-8"
    )

    # A backup-mode upgrade applies regeneration; the user rule must survive.
    response = client.post("/project/upgrade", json={"backup": True})
    assert response.status_code == 200
    after = root_claude.read_text(encoding="utf-8")
    assert "Always cite sources in derivations." in after
    assert USER_RULES_MARKER in after


def test_upgrade_with_an_unwritable_root_guidance_file_reports_rather_than_raising(
    project_root,
) -> None:
    """A root guidance file the daemon cannot write degrades that one target to
    ``manual``; the route still answers with its own envelope.

    ``_wrap`` catches ``ProjectNotInitializedError`` and ``OpenPhysicsError``
    only, so an ``OSError`` escaping the adapter's root write leaves this route
    with no envelope at all — the render has to handle it.
    """
    import os
    import stat

    import pytest

    if os.geteuid() == 0:
        pytest.skip("root ignores the file mode this test depends on")

    client = TestClient(create_app(project_root=project_root))
    assert (
        client.post(
            "/project/initialize",
            json={"provider": "opencode", "assistant_orchestrator": "split"},
        ).status_code
        == 200
    )

    root_guidance = project_root / "AGENTS.md"
    assert root_guidance.is_file(), "the OpenCode compose should have written it"
    before = root_guidance.read_text(encoding="utf-8")
    root_guidance.chmod(0o444)
    try:
        response = client.post("/project/upgrade", json={})
    finally:
        root_guidance.chmod(stat.S_IRWXU)

    assert response.status_code == 200
    assert isinstance(response.json(), dict)
    assert root_guidance.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("provider", ["codex", "opencode"])
def test_an_upgrade_over_a_crlf_agents_md_reports_no_drift(project_root, provider: str) -> None:
    """A root guidance file whose every line a person's editor turned to
    ``\\r\\n`` holds the current block: the regeneration leaves it as it is,
    so the upgrade reports no drift."""
    client = TestClient(create_app(project_root=project_root))
    assert (
        client.post(
            "/project/initialize",
            json={"provider": provider, "assistant_orchestrator": "split"},
        ).status_code
        == 200
    )
    agents = project_root / "AGENTS.md"
    crlf = agents.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8")
    agents.write_bytes(crlf)

    response = client.post("/project/upgrade", json={})

    assert response.status_code == 200
    body = response.json()
    assert body["blocked"] is False
    assert body["drift"] == []
    assert agents.read_bytes() == crlf
