"""Shared helpers for advisory daemon-notification hooks.

Resolve the project root from a ``cwd`` hint, find the running daemon from its
lock file, and POST a best-effort JSON payload. Every failure mode is swallowed:
an advisory hook must never block the underlying tool call or turn (the daemon
may be down, mid-restart, or unreachable).

The ``cwd``-hint → project-root resolution is what lets these hooks work under a
harness with a *global* MCP server (Codex): the per-event ``cwd`` recovers the
workspace the global server would otherwise lose.
"""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path
from typing import Any

from ..daemon_runtime import (
    ENGINE_THIS,
    engine_base_url,
    look_up_engine,
    request_engine_before_deadline,
)
from ..project import ProjectPaths, find_project_root

#: The socket timeout and whole-request deadline for each lookup and post.
_REQUEST_TIMEOUT_SECONDS = 2.0
_POST_BODY_BYTES = 64 * 1024


def resolve_project_root(cwd_hint: str | None) -> Path:
    explicit = os.environ.get("OPENPHYSICS_PROJECT_ROOT")
    if explicit:
        return Path(explicit).resolve()
    start = Path(cwd_hint).resolve() if cwd_hint else None
    return find_project_root(start)


def resolve_daemon_url(paths: ProjectPaths) -> tuple[str, str | None] | None:
    """Resolve ``(base_url, token)`` for the project's daemon, or ``None``.

    Returns an endpoint only where the engine lookup finds this project's
    engine (``/health`` with status 200, identifying the project): the numeric
    peer that answered and the record's token. ``/health`` publishes a salted digest
    rather than the path, so a stale lock whose port another project's daemon
    took is refused here."""
    found = look_up_engine(
        paths, timeout=_REQUEST_TIMEOUT_SECONDS, deadline=_REQUEST_TIMEOUT_SECONDS
    )
    if found.outcome != ENGINE_THIS or found.record is None or found.peer is None:
        return None
    token = found.record.get("token")
    return engine_base_url(*found.peer), (token if isinstance(token, str) else None)


def post_to_daemon(path: str, payload: dict[str, Any], *, cwd_hint: str | None) -> None:
    """Resolve the project's daemon from ``cwd_hint`` and POST ``payload`` to
    ``path``. Swallows everything — hooks must never block the underlying turn."""
    try:
        project_root = resolve_project_root(cwd_hint)
        paths = ProjectPaths(project_root)
        if not paths.exists():
            return
        resolved = resolve_daemon_url(paths)
        if resolved is None:
            return
        daemon_url, token = resolved
        data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            f"{daemon_url}{path}",
            data=data,
            headers=headers,
            method="POST",
        )
        request_engine_before_deadline(
            request,
            timeout=_REQUEST_TIMEOUT_SECONDS,
            deadline=_REQUEST_TIMEOUT_SECONDS,
            body_limit=_POST_BODY_BYTES,
        )
    except Exception:
        # Advisory hook: the daemon may be down, mid-restart, unreachable, or the
        # project unresolvable. Never propagate — the underlying turn must not block.
        return
