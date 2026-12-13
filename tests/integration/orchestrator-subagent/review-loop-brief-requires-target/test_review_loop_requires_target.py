"""A review-loop role-set requires a target on its brief.

`behavior_rule.target_required_for_review_loops` states the rule in prose, and it
was ignored — an agent authored a *targetless Digester* brief (a review-loop
author). `comm.write_brief` now enforces it mechanically: a brief whose role-set is
a review-loop role (an adversary-bearing author or any Critic, grounded in the
`reviews` declaration via `_role_set_is_review_loop`) must carry a `target_label`.
The six targetless roles (Scout/Curator/Reviewer/Analyst/Editor/Cartographer) are
unaffected. The check fires before the critic-round check, so a targetless critic
sees the target error, not the round error.
"""
from __future__ import annotations

import re

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project

from tests.conftest import compose_staffing


_PAYLOAD = {
    "success_criteria": ["did the work"],
    "failure_modes": ["DO NOT skip a step"],
}


def _backend(project_root: Path) -> BackendService:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    # Staff a review-loop author (digester — the incident role, induces its
    # critic) and a targetless role (analyst) so both keys resolve against the
    # running composition.
    compose_staffing(backend, "digester", "analyst")
    return backend


def test_targetless_review_loop_author_is_rejected(project_root: Path) -> None:
    # The exact incident: a targetless Digester brief.
    backend = _backend(project_root)
    text = comm_tools.write_brief(backend, role_set="digester", payload=_PAYLOAD)
    assert "comm.write_brief rejected" in text
    assert re.search("review-loop role_set.*must be dispatched against a target", text)


def test_targetless_critic_is_rejected_by_the_target_check_first(project_root: Path) -> None:
    # A targetless critic violates BOTH the target check and the critic-round check; the target check fires
    # first, so the error is the target one (round-less is moot without a target).
    backend = _backend(project_root)
    text = comm_tools.write_brief(backend, role_set="digester-critic", payload=_PAYLOAD)
    assert "comm.write_brief rejected" in text
    assert re.search("review-loop role_set.*must be dispatched against a target", text)


def test_targetless_non_review_loop_role_is_accepted(project_root: Path) -> None:
    # Analyst is a targetless role — a brief with no target_label is fine.
    backend = _backend(project_root)
    result = comm_tools.write_brief(backend, role_set="analyst", payload=_PAYLOAD)
    assert "written" in result.lower() or "brief" in result.lower()
    briefs = backend.store.list_communications(kind="brief")
    assert any(row["role_set"] == "analyst" and row["target_id"] is None for row in briefs)


def test_targeted_review_loop_author_still_works(project_root: Path) -> None:
    # Regression: the backstop must not disturb the normal targeted dispatch.
    backend = _backend(project_root)
    target = backend.store.target_create(label="F4 regression fixture")
    comm_tools.write_brief(
        backend, role_set="digester", payload=_PAYLOAD, target_label=target["id"],
        round=0,
    )
    briefs = backend.store.list_communications(kind="brief")
    assert any(
        row["role_set"] == "digester" and row["target_id"] == target["id"]
        for row in briefs
    )


def test_targetless_composed_review_loop_key_is_rejected(project_root: Path) -> None:
    # A composed member wearing an adversary-bearing author (calculator) alongside
    # a targetless role (scout) is review-loop by the calculator half — the exact
    # partial-membership case a bare-key test can't reach. Staffed directly since
    # compose_staffing only makes single-role members.
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    backend.update_staff_setting([
        {"uid": "main", "slot": "main", "enabled": True, "roles": ["orchestrator"]},
        {"uid": "sub", "slot": "subagent", "enabled": True,
         "roles": ["calculator", "scout"]},
    ])
    backend.compose_skills()
    assert backend._role_set_is_review_loop("calculator--scout") is True
    text = comm_tools.write_brief(backend, role_set="calculator--scout", payload=_PAYLOAD)
    assert "comm.write_brief rejected" in text
    assert re.search("review-loop role_set.*must be dispatched against a target", text)
