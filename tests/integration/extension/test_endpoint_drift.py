"""Catch endpoint drift between ``backendClient.ts`` and the daemon.

The extension's ``BackendClient`` is the single place every HTTP call
to the daemon flows through. The client was imported
wholesale; subsequent phases mutated daemon routes in place. This
contract test extracts every path literal the client uses and asserts
each maps to a route the daemon actually registers. A client path with no
matching daemon route is an extension hard-fail.
"""

from __future__ import annotations

import re
from pathlib import Path

from openphysics.daemon import create_app

from .conftest import BACKEND_CLIENT


_CALL_PATTERN = re.compile(
    r"""this\.(?P<verb>get|post|put|delete)(?:<[^>]*>)?\(\s*[`"](?P<path>[^"`?]+)
      | this\.fetchImpl\(\s*`\$\{this\.baseUrl\}(?P<direct_path>/[^`]+)`\s*,\s*\{(?P<options>[^}]*)\}""",
    re.VERBOSE,
)

_PARAM_PLACEHOLDER = "{__param__}"


def _normalize_path(path: str) -> str:
    """Normalize an extension path literal into a form comparable to a
    FastAPI route template.

    Both ``/node/${encodeURIComponent(label)}/context`` (extension) and
    ``/node/{label}/context`` (daemon) collapse to a placeholder shape
    where every path-param segment is the literal ``{__param__}``.

    Trailing template interpolations that the extension appends to the
    end (e.g. ``${suffix}`` for an optional ``?project_root=`` query
    string) are stripped — they are not part of the route template.
    """
    no_suffix = re.sub(r"\$\{[a-zA-Z_]+\}$", "", path)
    interpolation = re.compile(r"\$\{[^}]*\}")
    placeholder_braces = re.compile(r"\{[^}]+\}")
    after_interp = interpolation.sub(_PARAM_PLACEHOLDER, no_suffix)
    after_braces = placeholder_braces.sub(_PARAM_PLACEHOLDER, after_interp)
    return after_braces


def _extension_calls() -> list[tuple[str, str]]:
    """Return ``[(METHOD, normalized_path), ...]`` extracted from
    ``backendClient.ts``."""
    source = BACKEND_CLIENT.read_text(encoding="utf-8")
    calls: list[tuple[str, str]] = []
    for match in _CALL_PATTERN.finditer(source):
        if match["direct_path"]:
            method = re.search(r'\bmethod:\s*"([A-Z]+)"', match["options"])
            calls.append((method[1] if method else "GET", _normalize_path(match["direct_path"])))
        else:
            calls.append((match["verb"].upper(), _normalize_path(match["path"])))
    return calls


def _daemon_routes(project_root: Path) -> set[tuple[str, str]]:
    """Return ``{(METHOD, normalized_path), ...}`` registered on the
    daemon app."""
    app = create_app(project_root=project_root)
    routes: set[tuple[str, str]] = set()
    for route in app.routes:
        path = getattr(route, "path", None)
        methods = getattr(route, "methods", set()) or set()
        if not path:
            continue
        for method in methods:
            if method in {"HEAD", "OPTIONS"}:
                continue
            routes.add((method, _normalize_path(path)))
    return routes


def test_every_backend_client_path_is_a_daemon_route(project_root) -> None:
    daemon_routes = _daemon_routes(project_root)
    missing: list[tuple[str, str]] = []
    for call in _extension_calls():
        if call not in daemon_routes:
            missing.append(call)
    assert not missing, (
        "BackendClient calls these paths but the daemon registers no "
        "matching route — extension will hard-fail on the call. "
        "Either add the daemon route or remove the dead client method:\n  "
        + "\n  ".join(f"{verb} {path}" for verb, path in missing)
    )


def test_backend_client_call_pattern_matches_at_least_known_methods() -> None:
    """If the regex stops matching the source (e.g., backendClient
    refactor introduces a new HTTP-call shape) the drift test would
    silently pass. This sentinel anchors the regex to a few known calls."""
    calls = {(verb, path) for verb, path in _extension_calls()}
    sentinel = {
        ("GET", "/health"),
        ("GET", "/events"),
        ("POST", "/project/initialize"),
        ("GET", "/target/" + _PARAM_PLACEHOLDER),
    }
    missing_sentinel = sentinel - calls
    assert not missing_sentinel, (
        "Extraction regex stopped recognizing these known BackendClient "
        "calls; update _CALL_PATTERN to keep drift coverage honest. "
        f"Missing: {missing_sentinel}"
    )
