"""Codex path locator."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from openphysics.oscompat import PlatformProfile, detect_platform_profile, expand_user


@dataclass(frozen=True, slots=True)
class CodexPaths:
    home: Path
    config_path: Path
    transcript_roots: tuple[Path, ...]


def project_codex_dir(project_root: str | Path) -> Path:
    """The project's own ``.codex`` directory (Codex's project config layer).

    Codex discovers ``<project>/.codex/config.toml`` (MCP servers, skills,
    agents) and ``<project>/.codex/skills`` when the workspace is trusted, so
    this is where per-project OpenPhysics routing and Codex-native artifacts
    live — distinct from the user-global ``~/.codex`` home.
    """
    return Path(project_root) / ".codex"


def project_codex_config_path(project_root: str | Path) -> Path:
    """Path to ``<project>/.codex/config.toml`` — the project config layer that
    overrides same-named global entries once the workspace is trusted."""
    return project_codex_dir(project_root) / "config.toml"


def resolve_codex_paths(
    *,
    codex_home: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    profile: PlatformProfile | None = None,
) -> CodexPaths:
    environment = os.environ if env is None else env
    if codex_home is not None:
        home = expand_user(codex_home)
    elif environment.get("CODEX_HOME"):
        home = expand_user(environment["CODEX_HOME"])
    else:
        detected = profile or detect_platform_profile(environment)
        home = detected.home / ".codex"

    return CodexPaths(
        home=home,
        config_path=home / "config.toml",
        transcript_roots=(home / "sessions", home / "archived_sessions"),
    )
