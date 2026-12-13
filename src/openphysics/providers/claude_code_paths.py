"""Claude Code path locator."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from openphysics.oscompat import PlatformProfile, detect_platform_profile, expand_user


@dataclass(frozen=True, slots=True)
class ClaudeCodePaths:
    home: Path               # ~/.claude
    projects_dir: Path       # ~/.claude/projects
    sessions_dir: Path       # ~/.claude/sessions


def resolve_claude_code_paths(
    *,
    claude_home: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    profile: PlatformProfile | None = None,
) -> ClaudeCodePaths:
    """Resolve Claude Code data directory paths cross-platform.

    On all platforms Claude Code uses ``~/.claude/`` as its data directory.
    The ``claude_home`` override is accepted for test injection; otherwise the
    home directory is detected from the platform profile.
    """
    environment = os.environ if env is None else env
    if claude_home is not None:
        home = expand_user(claude_home)
    else:
        detected = profile or detect_platform_profile(environment)
        home = detected.home / ".claude"

    return ClaudeCodePaths(
        home=home,
        projects_dir=home / "projects",
        sessions_dir=home / "sessions",
    )


def encode_project_dir(project_root: Path) -> str:
    """Encode an absolute project root path to Claude Code's project directory name.

    Claude Code flattens every character that is not ASCII-alphanumeric to
    ``-``. That covers the path separators (``/``, and ``\\`` plus the drive
    colon on Windows) but also ``_`` and ``.``, so ``/home/user/my_proj.v2``
    becomes ``-home-user-my-proj-v2``. A POSIX path starts with a separator, so
    its encoded name starts with ``-`` naturally. A Windows drive path starts
    with its drive letter instead: ``C:\\Users\\user`` becomes
    ``C--Users-user``.

    Restricting the replacement to separators alone silently mis-addresses any
    project whose path contains an underscore or a dot: the encoded directory
    does not exist, ``transcript_sources`` returns an empty list, and the
    result is indistinguishable from a project never opened in Claude Code.
    """
    return _encode_resolved_project_path(str(project_root.resolve()))


def _encode_resolved_project_path(project_path: str) -> str:
    """Apply Claude Code's project-key transform to one resolved path string.

    Kept separate from filesystem resolution so the Windows and UNC naming
    contract can be regression-tested on every host OS.
    """

    return "".join(
        char if char.isascii() and char.isalnum() else "-"
        for char in project_path
    )


def project_transcript_dir(paths: ClaudeCodePaths, project_root: Path) -> Path:
    """Return the Claude Code transcript directory for a given project root."""
    return paths.projects_dir / encode_project_dir(project_root)
