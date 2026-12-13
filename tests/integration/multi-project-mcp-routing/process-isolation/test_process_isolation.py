"""Codex MCP routing single-workspace constraint + process isolation.

Per ``portability.md`` §"Harness Hook-Surface Capability Matrix", Codex's
stdio transport gives per-subagent MCP-server process isolation as a
redundant guarantee on top of Layer-1 attribution. The readiness
``mcp_transport`` row surfaces the transport choice, and
each Codex project routes its MCP server at its own ``--project-root``
so a misrouted subagent cannot write into the wrong SQLite DB.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from openphysics.providers.codex import CodexAdapter
from openphysics.providers.codex_paths import project_codex_config_path


def test_misrouted_project_config_is_caught(tmp_path: Path) -> None:
    """A project whose own ``<root>/.codex/config.toml`` routes its MCP server
    at a *different* project root must report ``blocking`` on ``mcp_routing`` so
    a misrouted subagent cannot silently write the wrong DB.

    Per-project routing (source map §5) makes each workspace's
    ``.codex/config.toml`` the source of truth; readiness compares its
    ``--project-root`` against the queried root.
    """
    home = tmp_path / "codex-home"
    project_a = tmp_path / "project-a"
    project_b = tmp_path / "project-b"
    project_a.mkdir()
    project_b.mkdir()

    # project_b's own config misroutes its MCP server at project_a.
    cfg = project_codex_config_path(project_b)
    cfg.parent.mkdir(parents=True)
    cfg.write_text(
        "[mcp_servers.openphysics]\n"
        'command = "python"\n'
        f'args = ["-m", "openphysics.mcp.server", "--project-root", "{project_a.resolve()}"]\n',
        encoding="utf-8",
    )

    adapter = CodexAdapter(codex_home=home)
    checks = {c.id: c for c in adapter.readiness_checks(project_b)}
    routing = checks["mcp_routing"]
    assert routing.status == "blocking"
    assert routing.severity == "error"
    assert str(project_a.resolve()) in routing.message
    assert str(project_b.resolve()) in routing.message


def test_env_only_routing_missing_root_reports_blocking(tmp_path: Path) -> None:
    """Regression for ``portability.md`` §"Codex MCP Routing":

    > An env-only entry must not silently create a project on startup;
    > if the project root does not exist, readiness reports `invalid`
    > and the server refuses to serve mutating tools until the user
    > resolves the routing.

    Under the v0.1 readiness enum ``invalid`` collapses to ``blocking``
    with ``severity=error`` and a ``setup_action_id`` pointing at
    fix_mcp_routing. The pre-fix bug returned ``ready`` because the
    adapter compared paths without verifying existence.
    """
    home = tmp_path / "codex-home"
    home.mkdir()
    missing = tmp_path / "does-not-exist"
    (home / "config.toml").write_text(
        '[mcp_servers.openphysics]\n'
        'command = "python"\n'
        'args = ["-m", "openphysics.mcp.server"]\n'
        '\n'
        '[mcp_servers.openphysics.env]\n'
        f'OPENPHYSICS_PROJECT_ROOT = "{missing}"\n',
        encoding="utf-8",
    )

    adapter = CodexAdapter(codex_home=home)
    checks = {c.id: c for c in adapter.readiness_checks(missing)}
    routing = checks["mcp_routing"]
    assert routing.status == "blocking"
    assert routing.severity == "error"
    assert routing.setup_action_id == "codex.fix_mcp_routing"
    assert "OPENPHYSICS_PROJECT_ROOT" in routing.message
    assert "does not exist" in routing.message


def test_args_explicit_routing_missing_root_reports_blocking(tmp_path: Path) -> None:
    """When the user explicitly wrote ``--project-root /tmp/missing``
    in the Codex MCP entry, readiness should still flag it. The
    existence guard applies regardless of routing source, with the
    env-only message reserved for the ``OPENPHYSICS_PROJECT_ROOT``
    case to match portability.md's emphasis.
    """
    home = tmp_path / "codex-home"
    home.mkdir()
    missing = tmp_path / "missing-explicit"
    (home / "config.toml").write_text(
        '[mcp_servers.openphysics]\n'
        'command = "python"\n'
        f'args = ["-m", "openphysics.mcp.server", "--project-root", "{missing}"]\n',
        encoding="utf-8",
    )

    adapter = CodexAdapter(codex_home=home)
    checks = {c.id: c for c in adapter.readiness_checks(missing)}
    routing = checks["mcp_routing"]
    assert routing.status == "blocking"
    assert routing.severity == "error"
    assert "does not exist" in routing.message
    # Args-explicit message must NOT mention the env-only rationale.
    assert "OPENPHYSICS_PROJECT_ROOT" not in routing.message


def test_stdio_transport_reports_exact(tmp_path: Path) -> None:
    """Codex's stdio MCP transport is the per-subagent process-isolation
    backstop. The readiness ``mcp_transport`` row reports ``pass`` so
    the user can see the structural guarantee is active.
    """
    home = tmp_path / "codex-home"
    project = tmp_path / "project"
    project.mkdir()
    adapter = CodexAdapter(codex_home=home)
    adapter.run_setup_action("fix_mcp_routing", project)

    checks = {c.id: c for c in adapter.readiness_checks(project)}
    transport = checks["mcp_transport"]
    assert transport.status == "ready"
    assert "stdio" in transport.message
    assert "exact" in transport.message.lower()


def test_http_transport_reports_approximate(tmp_path: Path) -> None:
    """An HTTP-transport Codex MCP server (`url = ...`) loses the
    per-subagent process-isolation backstop. Readiness surfaces this
    as ``warning`` with the Layer-1-only rationale.
    """
    home = tmp_path / "codex-home"
    home.mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    config_path = home / "config.toml"
    config_path.write_text(
        '[mcp_servers.openphysics]\n'
        f'url = "http://localhost:8123/mcp"\n'
        f'args = ["--project-root", "{project.resolve()}"]\n',
        encoding="utf-8",
    )

    adapter = CodexAdapter(codex_home=home)
    checks = {c.id: c for c in adapter.readiness_checks(project)}
    transport = checks["mcp_transport"]
    assert transport.status == "warning"
    assert "HTTP" in transport.message
    assert "approximate" in transport.message
    assert "Layer-1" in transport.message
    assert "process-isolation" in transport.message

    # Critical follow-up: mcp_routing must NOT block when the user opted
    # into HTTP transport. The transport row carries the documented
    # warning; the routing row should be non-blocking because HTTP
    # routing is the server's responsibility, not the client's TOML.
    routing = checks["mcp_routing"]
    assert routing.status != "blocking", (
        "mcp_routing must not block under HTTP transport; the transport "
        "row already surfaces the documented HTTP degradation."
    )
    assert routing.status in {"warning", "ready"}, (
        f"mcp_routing must not fail under HTTP transport; got "
        f"status={routing.status!r}, message={routing.message!r}"
    )


def test_stdio_command_pins_daemon_interpreter(tmp_path: Path) -> None:
    """The setup action writes ``sys.executable`` as the MCP command so
    Codex spawns the server under the same interpreter that runs the
    daemon — eliminating PATH-fallback ambiguity.
    """
    import sys

    home = tmp_path / "codex-home"
    project = tmp_path / "project"
    project.mkdir()
    adapter = CodexAdapter(codex_home=home)
    adapter.run_setup_action("fix_mcp_routing", project)

    # Per-project routing: the MCP entry is written into the project's own
    # <root>/.codex/config.toml, not the user-global home config.
    config = tomllib.loads(
        project_codex_config_path(project).read_text(encoding="utf-8")
    )
    entry = config["mcp_servers"]["openphysics"]
    assert entry["command"] == sys.executable
    assert "openphysics.mcp.server" in " ".join(entry["args"])
    assert "--project-root" in entry["args"]
