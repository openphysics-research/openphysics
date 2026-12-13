"""Readiness's skills stale-check must reproduce the roster ``compose_skills``
actually renders.

``compose_skills`` (the canonical path that persists the manifest) composes over
``effective_staff`` — which drops the Cartographer whenever cartography is off —
and stores that composition's stale-check hash. Readiness recomputes the hash to
compare against it. If readiness composed over the *raw* roster instead, a
cartography-off project that staffs a Cartographer would hash a roster that was
never rendered, and read perpetually stale even immediately after a fresh
compose.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.common import cartography_enabled, effective_staff
from openphysics.service import BackendService
from openphysics.store import ensure_project


def _skills_check(readiness: dict) -> dict:
    checks = [c for c in readiness["checks"] if c.get("id") == "skills"]
    assert checks, "readiness must include a 'skills' check"
    return checks[0]


def test_skills_ready_after_compose_with_cartography_off(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")

    # Staff a Cartographer while cartography is off (the default), so
    # ``effective_staff`` strips it from the composed roster — the exact
    # condition under which the raw and composed rosters diverge.
    config = backend.store.load_config()
    config["staff"] = [
        *config["staff"],
        {
            "uid": "sub-cartographer",
            "slot": "subagent",
            "enabled": True,
            "roles": ["cartographer"],
            "model": None,
            "effort": None,
        },
    ]
    backend.store.save_config(config)

    # Precondition: the roster staffs a Cartographer, and it is dropped from the
    # composed roster while cartography is off. Without this divergence the test
    # would be vacuous.
    config = backend.store.load_config()
    assert not cartography_enabled(config)
    raw_roles = {role for member in config["staff"] for role in member.get("roles", [])}
    composed_roles = {
        role for member in effective_staff(config) for role in member.get("roles", [])
    }
    assert "cartographer" in raw_roles
    assert "cartographer" not in composed_roles

    # Persist the manifest for the cartography-off config, then confirm readiness
    # reads it as fresh rather than stale.
    backend.compose_skills()
    check = _skills_check(backend.readiness())
    assert check["status"] == "ready", check.get("message")
