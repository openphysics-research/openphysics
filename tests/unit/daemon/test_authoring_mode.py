"""Authoring-mode marker detection + .tmp/ lifecycle."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.authoring_mode import (
    MARKER_DIR_NAME,
    MARKER_FILENAME,
    MARKER_KIND,
    authoring_daemon_lock_path,
    detect_authoring_mode,
    prepare_tmp,
    tmp_config_path,
    tmp_dir,
    tmp_generated_dir,
    wipe_tmp,
    write_default_test_config,
)
from openphysics.project import ProjectPaths


def _write_marker(root: Path) -> None:
    marker_dir = root / MARKER_DIR_NAME
    marker_dir.mkdir(parents=True, exist_ok=True)
    (marker_dir / MARKER_FILENAME).write_text(
        json.dumps({"kind": MARKER_KIND, "marker_version": 1}), encoding="utf-8"
    )


def _tree_snapshot(root: Path) -> list[tuple[str, bytes | None]]:
    """Capture names and bytes so selective cleanup cannot hide behind a sentinel."""
    if not root.exists():
        return []
    return [
        (
            path.relative_to(root).as_posix(),
            None if path.is_dir() else path.read_bytes(),
        )
        for path in sorted(root.rglob("*"))
    ]


def test_detect_authoring_mode_requires_marker_kind(tmp_path: Path) -> None:
    assert detect_authoring_mode(tmp_path) is False
    (tmp_path / MARKER_DIR_NAME).mkdir()
    (tmp_path / MARKER_DIR_NAME / MARKER_FILENAME).write_text(
        json.dumps({"kind": "other"}), encoding="utf-8"
    )
    assert detect_authoring_mode(tmp_path) is False
    _write_marker(tmp_path)
    assert detect_authoring_mode(tmp_path) is True


def test_project_paths_divert_to_tmp_under_authoring_mode(tmp_path: Path) -> None:
    _write_marker(tmp_path)
    paths = ProjectPaths(tmp_path)
    assert paths.authoring_mode is True
    assert paths.config_path == tmp_config_path(tmp_path)
    assert paths.generated_dir == tmp_generated_dir(tmp_path)
    assert paths.daemon_path == authoring_daemon_lock_path(tmp_path)


def test_project_paths_keep_openphysics_under_project_mode(tmp_path: Path) -> None:
    paths = ProjectPaths(tmp_path)
    assert paths.authoring_mode is False
    assert paths.config_path == tmp_path / ".openphysics" / "config.json"
    assert paths.generated_dir == tmp_path / ".openphysics" / "generated"
    assert paths.daemon_path == tmp_path / ".openphysics" / "daemon.json"


def test_authoring_config_access_stays_in_scratch_state(tmp_path: Path) -> None:
    from openphysics.logging import ProjectLogger
    from openphysics.store import OpenPhysicsStore

    _write_marker(tmp_path)
    paths = ProjectPaths(tmp_path)
    config = paths.load_config()
    assert not paths.openphysics_dir.exists()
    assert not (tmp_dir(tmp_path) / "install.lock").exists()
    paths.save_config({**config, "research_question": "authoring fixture"})
    paths.update_config(lambda cfg: {**cfg, "research_question": "updated fixture"})
    assert paths.settings_with_provenance()["effective"]["research_question"] == "updated fixture"
    assert OpenPhysicsStore(paths).load_config()["research_question"] == "updated fixture"
    assert ProjectLogger(paths, process="daemon")._logging_config() == paths.load_config()["logging"]
    assert paths.config_path == tmp_config_path(tmp_path)
    assert not paths.openphysics_dir.exists()


def test_real_source_checkout_diverts_provider_native_root() -> None:
    """The committed marker shape—not only a synthetic fixture—must trip the gate."""
    repo_root = Path(__file__).resolve().parents[3]
    paths = ProjectPaths(repo_root)

    assert paths.authoring_mode is True
    assert paths.provider_native_root == repo_root / ".tmp" / "native"
    assert paths.provider_native_root != repo_root


def test_provider_artifacts_are_previewed_without_touching_user_harness_files(
    tmp_path: Path,
) -> None:
    """Authoring compose may render exact provider formats, but it must not
    activate the source checkout or treat an author's own harness files as
    generated cleanup targets."""
    from openphysics.authoring_mode import tmp_native_root
    from openphysics.providers.claude_code import ClaudeCodeAdapter
    from openphysics.providers.codex import CodexAdapter

    _write_marker(tmp_path)
    codex_root = tmp_path / ".codex"
    (codex_root / "agents").mkdir(parents=True)
    (codex_root / "agents" / "openphysics-author-owned.toml").write_text(
        "author agent", encoding="utf-8"
    )
    (codex_root / "skills" / "openphysics-author-owned").mkdir(parents=True)
    (codex_root / "skills" / "openphysics-author-owned" / "SKILL.md").write_text(
        "author skill", encoding="utf-8"
    )
    (codex_root / "config.toml").write_text("author config", encoding="utf-8")

    claude_root = tmp_path / ".claude"
    (claude_root / "agents").mkdir(parents=True)
    (claude_root / "agents" / "openphysics-author-owned.md").write_text(
        "author agent", encoding="utf-8"
    )
    (claude_root / "skills" / "openphysics-author-owned").mkdir(parents=True)
    (claude_root / "skills" / "openphysics-author-owned" / "SKILL.md").write_text(
        "author skill", encoding="utf-8"
    )
    (claude_root / "settings.json").write_text("author settings", encoding="utf-8")
    (claude_root / "settings.local.json").write_text(
        "author local settings", encoding="utf-8"
    )
    (tmp_path / ".mcp.json").write_text("author mcp", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("author agents", encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("author claude", encoding="utf-8")
    codex_before = _tree_snapshot(codex_root)
    claude_before = _tree_snapshot(claude_root)

    paths = ProjectPaths(tmp_path)
    CodexAdapter(codex_home=tmp_path / "codex-home").render_skill_artifacts([], paths)
    ClaudeCodeAdapter(claude_home=tmp_path / "claude-home").render_skill_artifacts(
        [], paths
    )

    assert _tree_snapshot(codex_root) == codex_before
    assert _tree_snapshot(claude_root) == claude_before
    assert (tmp_path / ".mcp.json").read_text(encoding="utf-8") == "author mcp"
    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == "author agents"
    assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == "author claude"
    assert (tmp_native_root(tmp_path) / ".codex" / "config.toml").exists()
    assert (tmp_native_root(tmp_path) / ".claude" / "settings.json").exists()
    assert (tmp_generated_dir(tmp_path) / "codex" / "AGENTS.md").exists()
    assert (tmp_generated_dir(tmp_path) / "claude_code" / "CLAUDE.md").exists()


def test_provider_setup_is_hidden_and_refused_in_authoring_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.providers.claude_code import ClaudeCodeAdapter
    from openphysics.providers.codex import CodexAdapter
    from openphysics.service import BackendService

    _write_marker(tmp_path)
    service = BackendService(tmp_path, process="daemon")
    assert service.readiness()["setup_actions"] == []

    def setup_actions_must_not_run():
        raise AssertionError("authoring initialization consulted provider setup")

    monkeypatch.setattr(service.provider, "setup_actions", setup_actions_must_not_run)
    service.initialize_project()
    assert service.provider_capabilities()["setup_actions"] == []

    with pytest.raises(ValueError, match="authoring checkout"):
        service.run_provider_setup_action(action_id="codex.fix_mcp_routing")
    with pytest.raises(ValueError, match="authoring checkout"):
        CodexAdapter(codex_home=tmp_path / "codex-home").run_setup_action(
            "fix_mcp_routing", tmp_path
        )
    with pytest.raises(ValueError, match="authoring checkout"):
        ClaudeCodeAdapter(claude_home=tmp_path / "claude-home").run_setup_action(
            "create_mcp_config", tmp_path
        )

    assert not (tmp_path / ".codex" / "config.toml").exists()
    assert not (tmp_path / ".mcp.json").exists()
    assert not (tmp_path / ".claude").exists()


def test_wipe_tmp_is_idempotent(tmp_path: Path) -> None:
    wipe_tmp(tmp_path)  # no-op when missing
    prepare_tmp(tmp_path)
    (tmp_generated_dir(tmp_path) / "artifact.txt").write_text("x", encoding="utf-8")
    assert (tmp_generated_dir(tmp_path) / "artifact.txt").exists()
    wipe_tmp(tmp_path)
    assert not tmp_dir(tmp_path).exists()


def test_write_default_test_config_seeds_when_missing(tmp_path: Path) -> None:
    _write_marker(tmp_path)
    path = write_default_test_config(tmp_path)
    assert path == tmp_config_path(tmp_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert "staff" in payload and "capabilities" in payload


def test_write_default_test_config_preserves_existing(tmp_path: Path) -> None:
    _write_marker(tmp_path)
    prepare_tmp(tmp_path)
    custom = {"staff": [{"uid": "custom", "slot": "main", "enabled": True, "roles": ["x"]}]}
    tmp_config_path(tmp_path).write_text(json.dumps(custom), encoding="utf-8")
    write_default_test_config(tmp_path)
    payload = json.loads(tmp_config_path(tmp_path).read_text(encoding="utf-8"))
    assert payload == custom


def test_daemon_starts_and_sse_signatures_are_safe_in_authoring_mode(tmp_path: Path) -> None:
    """Regression: the daemon must start and serve in authoring mode (the install
    repo has no research ``graph.db``). ``initialized()`` is marker-True there, so
    the lifespan compositor and the SSE loop — which read research revisions — must
    get 0 rather than ``ProjectNotInitializedError``. Previously the compositor read
    aborted uvicorn startup before the ready line (clean exit, "exited before
    ready: code=0"), and ``attention_revision`` then crashed the SSE stream.
    """
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app
    from openphysics.service import (
        BackendService,
        attention_revision,
        settings_revision,
        targets_revision,
    )

    _write_marker(tmp_path)
    backend = BackendService(tmp_path, process="daemon")
    assert backend.paths.authoring_mode is True
    assert backend.initialized() is True  # marker-based
    assert backend.paths.db_path.exists() is False  # but no research DB

    # Entering the context manager runs the full lifespan startup — the compositor
    # read that used to raise and abort uvicorn before the ready line.
    with TestClient(create_app(service=backend)) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["initialized"] is True

    # The SSE loop computes these every tick; in authoring mode they are 0, not a
    # raise (``attention_revision`` derives from the DB; the rest use get_revision).
    assert targets_revision(backend) == 0
    assert settings_revision(backend) == 0
    assert attention_revision(backend) == 0
