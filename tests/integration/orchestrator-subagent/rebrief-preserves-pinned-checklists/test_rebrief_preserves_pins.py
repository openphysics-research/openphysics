"""A dispatched (pinned) brief is frozen; the two sanctioned recoveries.

``comm.get_brief`` pins the merged checklist (brief ∪ role baseline) on the
brief payload and marks the brief consumed. The pin-gate then rejects any
re-write of that targeted brief — rewriting the task under a subagent that was
already seeded from (and will be enforced against) the pinned checklist would
desync seed from enforcement.

Recovery depends on what the revision produced. With nothing produced, the
failed-dispatch declaration (``inflight -> ready``) abandons the brief and a
corrected one takes the slot as a fresh row. With produced work standing, the
plan change is a bumping content edit: it starts a fresh revision and the
aborted brief stays on the old one, blocking nothing.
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


def test_pinned_brief_is_frozen_then_a_bumping_edit_recovers(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    # target_create writes state='ready', so the first write_brief advances it
    # ready -> inflight (the dispatch producer).
    target = backend.store.target_create(
        label="Pin freezes re-brief", deliverables=["derive A"]
    )
    target_id = target["id"]
    base_revision = backend.store.target_get(target_id)["revision"]

    # Orchestrator briefs; the subagent's get_brief pins the merged checklist and
    # marks the brief consumed.
    comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload={
            "success_criteria": ["original criterion"],
            "failure_modes": ["DO NOT cut corners"],
        },
        target_label=target_id,
        round=0,
    )
    brief_id = backend.store.list_communications(kind="brief")[0]["id"]
    comm_tools.get_brief(backend, brief_id=brief_id, subagent_session_id="agent-A")
    assert (
        backend.store.get_communication(brief_id)["payload"]["resolved_success_criteria"]
    )

    # Re-briefing the same targeted step after it was read is rejected.
    text = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload={
            "success_criteria": ["revised criterion"],
            "failure_modes": ["DO NOT rush the revision"],
        },
        target_label=target_id,
        round=0,
    )
    assert "comm.write_brief rejected" in text
    assert re.search("frozen", text)

    # The round closes, so the revision has produced work: the recovery is the
    # bumping content edit, which starts a fresh revision and re-readies.
    backend.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=base_revision,
        round=0,
        brief_id=brief_id,
        payload={"summary": "the round the frozen brief produced"},
    )
    # The loop is stopped first — an edit is refused while a dispatch is in
    # motion — and with produced work standing the revert abandons nothing.
    backend.target_transition(target_id, to_state="ready", actor="human")
    assert backend.store.get_communication(brief_id)["payload"].get("abandoned_at") is None
    backend.target_update(target_id, actor="human", deliverables=["derive A, revised"])
    assert backend.store.target_get(target_id)["revision"] == base_revision + 1
    assert backend.store.target_get(target_id)["state"] == "ready"

    # A fresh brief on the new revision lands cleanly (a distinct row); the old
    # revision's pinned brief does not collide with or block it.
    comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload={
            "success_criteria": ["revised criterion"],
            "failure_modes": ["DO NOT rush the revision"],
        },
        target_label=target_id,
        round=0,
    )
    briefs = backend.store.list_communications(kind="brief")
    assert len(briefs) == 2
    assert sorted(b["revision"] for b in briefs) == [base_revision, base_revision + 1]
