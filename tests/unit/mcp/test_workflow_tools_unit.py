"""Unit tests for :mod:`openphysics.mcp.workflow_tools`."""

from __future__ import annotations

import json
from pathlib import Path

import openphysics.formatting as _formatting
from openphysics.mcp import workflow_tools
from openphysics.mcp.registry import collect_registry
from openphysics.service import BackendService
from openphysics.store import ensure_project


class _RecordingBackend:
    """Stand-in BackendService that records every workflow-helper call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.formatting = _formatting

    def get_workflow_status(self, *, role_set, session_id=None, full=False):
        self.calls.append(
            (
                "get_workflow_status",
                {
                    "role_set": role_set,
                    "session_id": session_id,
                    "full": full,
                },
            )
        )
        return {"scope": None, "subscriptions": {}}

    def get_startup_brief(self, role_set, *, brief_id, targets, scope):
        self.calls.append(("get_startup_brief", {
            "role_set": role_set, "brief_id": brief_id, "targets": targets, "scope": scope,
        }))
        return {"role_set": role_set}

    def get_turn_diff(self, turn_id):
        self.calls.append(("get_turn_diff", {"turn_id": turn_id}))
        return {"turn_id": turn_id, "rows": []}

    def get_turn_status(self, *, session_id):
        self.calls.append(("get_turn_status", {"session_id": session_id}))
        return {
            "ok": True,
            "session_id": session_id or "sess-default",
            "current_turn": {"turn_id": "t-1", "status": "in_progress"},
        }

    def get_turn_log(self, *, session_id, turn_id):
        self.calls.append(
            ("get_turn_log", {"session_id": session_id, "turn_id": turn_id})
        )
        return {
            "ok": True,
            "session_id": session_id or "sess-default",
            "turns": [],
        }

    def readiness_for_agent(self):
        self.calls.append(("readiness_for_agent", {}))
        return {
            "provider": "claude_code",
            "overall_status": "warning",
            "checks": [
                {"id": "capability_latex_executable", "status": "warning", "severity": "warning", "message": "pdflatex missing"},
                {"id": "project", "status": "ready", "severity": "info", "message": ""},
            ],
            "setup_actions": [],
        }

    def get_staff_roster(self):
        self.calls.append(("get_staff_roster", {}))
        return {
            "status": "available",
            "summary": "1 dispatchable staff member(s): calculator (author).",
            "staff": [
                {"key": "calculator", "kind": "author", "model": None, "effort": None,
                 "roles": [{"role": "calculator", "delegation_summary": "Do the math."}]},
            ],
        }

    def get_changes(self, *, limit, operations, target_kinds, actors, since, until, group_by):
        self.calls.append(("get_changes", {
            "limit": limit, "operations": operations, "target_kinds": target_kinds,
            "actors": actors, "since": since, "until": until, "group_by": group_by,
        }))
        return {
            "changes": [
                {"change_id": 2, "created_at": "2026-06-25T10:00:00Z", "actor": "agent",
                 "operation": "flag", "target_label_snapshot": "NODE_A",
                 "field": None, "attribution_status": "unattributed"},
            ],
            "counts_by_session": {"unattributed": 1},
        }

    def record_papercut(self, *, note, surface=None, subagent_session_id=None):
        self.calls.append(("record_papercut", {
            "note": note, "surface": surface,
            "subagent_session_id": subagent_session_id,
        }))
        return {"ok": True, "papercut": {"note": note, "surface": surface}}


def test_workflow_get_status_routes_through_formatter() -> None:
    backend = _RecordingBackend()
    text = workflow_tools.workflow_get_status(backend, role_set="orchestrator")
    # Routes through the authored formatter (not raw JSON).
    assert text.startswith("Workflow Status")
    assert backend.calls[-1] == (
        "get_workflow_status",
        {
            "role_set": "orchestrator",
            "session_id": None,
            "full": False,
        },
    )


def test_workflow_get_status_passes_session_and_full() -> None:
    backend = _RecordingBackend()
    workflow_tools.workflow_get_status(
        backend,
        role_set="orchestrator--assistant",
        session_id="sess-1",
        full=True,
    )
    name, kwargs = backend.calls[-1]
    assert name == "get_workflow_status"
    assert kwargs["role_set"] == "orchestrator--assistant"
    assert kwargs["session_id"] == "sess-1"
    assert kwargs["full"] is True


def test_workflow_get_readiness_dispatches_to_backend() -> None:
    backend = _RecordingBackend()
    text = workflow_tools.workflow_get_readiness(backend)
    # Authored prose, not raw JSON; surfaces the non-ready check.
    assert text.startswith("Readiness")
    assert "capability_latex_executable" in text
    # The cached accessor, not `readiness()`: an agent tool never runs the
    # capability probes inline.
    assert backend.calls[-1] == ("readiness_for_agent", {})


def test_workflow_get_staff_roster_dispatches_to_backend() -> None:
    backend = _RecordingBackend()
    text = workflow_tools.workflow_get_staff_roster(backend)
    assert text.startswith("Staff Roster")
    assert "calculator (author)" in text
    assert backend.calls[-1] == ("get_staff_roster", {})


def test_workflow_get_changes_dispatches_to_backend() -> None:
    backend = _RecordingBackend()
    text = workflow_tools.workflow_get_changes(
        backend, limit=20, operations=["flag"], group_by="target"
    )
    assert text.startswith("Recent Changes")
    assert "flag NODE_A" in text
    name, kwargs = backend.calls[-1]
    assert name == "get_changes"
    assert kwargs["limit"] == 20
    assert kwargs["operations"] == ["flag"]
    assert kwargs["group_by"] == "target"


def test_workflow_get_turn_diff_passes_turn_id() -> None:
    backend = _RecordingBackend()
    workflow_tools.workflow_get_turn_diff(backend, turn_id="turn-7")
    assert backend.calls[-1] == ("get_turn_diff", {"turn_id": "turn-7"})


def test_workflow_get_turn_status_dispatches_to_backend() -> None:
    backend = _RecordingBackend()
    text = workflow_tools.workflow_get_turn_status(backend, session_id="sess-1")
    # Authored prose names the session it reports on.
    assert "sess-1" in text
    assert backend.calls[-1] == ("get_turn_status", {"session_id": "sess-1"})


def test_workflow_get_turn_log_dispatches_to_backend() -> None:
    backend = _RecordingBackend()
    text = workflow_tools.workflow_get_turn_log(
        backend, session_id="sess-1", turn_id="turn-7"
    )
    assert "sess-1" in text
    assert backend.calls[-1] == (
        "get_turn_log",
        {"session_id": "sess-1", "turn_id": "turn-7"},
    )


def test_workflow_record_papercut_dispatches_and_confirms() -> None:
    backend = _RecordingBackend()
    text = workflow_tools.workflow_record_papercut(
        backend,
        note="graph.get_node refused a label graph.get_index had just listed.",
        surface="graph.get_node",
    )
    assert text == "Papercut recorded."
    assert backend.calls[-1] == (
        "record_papercut",
        {
            "note": "graph.get_node refused a label graph.get_index had just listed.",
            "surface": "graph.get_node",
            "subagent_session_id": None,
        },
    )


def _papercut_rows(backend: BackendService) -> list[dict]:
    return [
        json.loads(line)
        for line in backend.paths.papercut_log_path.read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    ]


def test_record_papercut_row_carries_the_active_brief(project_root: Path) -> None:
    """Under an active brief the row locates the friction: which session, which
    staff member, which target and round."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="Papercut fixture")
    brief = backend.store.upsert_communication(
        kind="brief",
        role_set="calculator",
        target_id=target["id"],
        round=2,
        payload={},
    )
    backend.store.bind_active_brief(
        session_id="sub-9", brief_id=brief["id"], staffing_snapshot="snap"
    )

    workflow_tools.workflow_record_papercut(
        backend,
        note="The compute capability timed out with no way to raise the limit.",
        surface="cap.mathematica.evaluate",
        subagent_session_id="sub-9",
    )

    (row,) = _papercut_rows(backend)
    assert row["session_id"] == "sub-9"
    assert row["role_set"] == "calculator"
    assert row["target_id"] == target["id"]
    assert row["round"] == 2
    assert row["surface"] == "cap.mathematica.evaluate"
    assert row["note"] == (
        "The compute capability timed out with no way to raise the limit."
    )
    assert row["ts"].endswith("Z")


def test_record_papercut_row_is_null_where_no_brief_resolves(
    project_root: Path,
) -> None:
    """A main thread hits friction too: the row is still written, with the
    brief-derived fields null rather than absent."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")

    workflow_tools.workflow_record_papercut(backend, note="No brief was in play.")

    (row,) = _papercut_rows(backend)
    assert row["session_id"] is None
    assert row["role_set"] is None
    assert row["target_id"] is None
    assert row["round"] is None
    assert row["surface"] is None
    assert row["note"] == "No brief was in play."


def test_record_papercut_appends_rather_than_replacing(project_root: Path) -> None:
    """Append-only: a second call leaves the first row where it was."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")

    workflow_tools.workflow_record_papercut(backend, note="First.")
    workflow_tools.workflow_record_papercut(backend, note="Second.")

    assert [row["note"] for row in _papercut_rows(backend)] == ["First.", "Second."]


def test_workflow_tools_registry_classifications() -> None:
    registry = collect_registry([workflow_tools])
    # There is no workflow.get_state_updates MCP tool. The agent's only
    # incremental-refresh surface is workflow.get_status with optional
    # baseline arguments.
    reads = {
        "workflow.get_status",
        "workflow.get_readiness",
        "workflow.get_staff_roster",
        "workflow.get_changes",
        "workflow.get_turn_diff",
        "workflow.get_turn_status",
        "workflow.get_turn_log",
    }
    # record_papercut is the namespace's one write, so it carries the
    # vocabulary's write classification rather than ``workflow_read``.
    writes = {"workflow.record_papercut"}
    assert set(registry) == reads | writes
    for tool_id, (metadata, _) in registry.items():
        assert metadata.classification == (
            "writeable_artifact" if tool_id in writes else "workflow_read"
        )
        assert metadata.namespace == "workflow"
        assert metadata.capability_owner is None
