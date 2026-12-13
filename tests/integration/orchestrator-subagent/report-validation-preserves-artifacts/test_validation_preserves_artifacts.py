"""A failed ``comm.write_report`` leaves the artifact records intact.

The finding's scenario: a subagent stores a prenode, and a stale record names
a prenode that does not resolve, so ``write_report`` fails artifact validation.
Before the fix the records were consumed (deleted) *before* validation ran, so
the retry succeeded with ``artifacts=[]`` — the prenode vanished from the
report and ``nodes.provenance_report_id`` was never stamped. Now the read is
non-destructive and deletion runs only after the report row (and its
back-links) are durable, so the retry carries every record.

A hook-recorded file that vanished before the write is not a rejection at all:
that entry is dropped and named in the response (`communication-files.md`
§Reports), which the second test here pins end to end.
"""
from __future__ import annotations

import re

import sqlite3
from hashlib import sha256
from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.mcp import comm_tools, graph_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project

from tests.conftest import compose_staffing


def _covering_payload(backend: BackendService, brief_id: str) -> dict:
    payload = backend.store.get_communication(brief_id)["payload"]
    return {
        "summary": "computed the residue",
        "success_criteria": [
            {"text": text, "checked": True}
            for text in payload.get("resolved_success_criteria") or ["evaluated residue"]
        ],
        "failure_modes": [
            {"text": text, "checked": True}
            for text in payload.get("resolved_failure_modes")
            or ["I DID NOT skip the boundary check"]
        ],
    }


def _read_provenance(backend: BackendService, label: str) -> str | None:
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT provenance_report_id FROM nodes WHERE label = ?",
            (label,),
        ).fetchone()
    return row[0] if row is not None else None


def test_failed_validation_preserves_records_and_retry_carries_them(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")

    target = backend.store.target_create(label="B3 fixture")
    brief = backend.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"],
        revision=target["revision"], round=0,
        payload={
            "success_criteria": ["evaluated residue"],
            "failure_modes": ["DO NOT skip the boundary check"],
        },
    )
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="agent-A")

    # The subagent stores a prenode (recorded as an artifact) ...
    graph_tools.graph_store_prenode(
        backend, label_stem="kernel_residue", description="d", content="c",
        subagent_session_id="agent-A",
    )
    # ... and a scratch file the PostToolUse hook recorded, which survives.
    scratch = project_root / "notes" / "scratch.md"
    scratch.parent.mkdir(parents=True, exist_ok=True)
    scratch.write_text("wip", encoding="utf-8")
    backend.store.record_session_artifact(
        subagent_session_id="agent-A", artifact_kind="file",
        artifact_ref="notes/scratch.md",
    )
    # A stale record names a prenode that does not resolve; validation raises.
    phantom_record = backend.store.record_session_artifact(
        subagent_session_id="agent-A", artifact_kind="prenode",
        artifact_ref="draft:PHANTOM",
    )

    text = comm_tools.write_report(
        backend,
        payload=_covering_payload(backend, brief["id"]),
        subagent_session_id="agent-A",
    )
    assert "comm.write_report rejected" in text
    assert re.search("does not resolve in the graph", text)

    # No report row was written, and EVERY artifact record survived the failure.
    assert backend.store.list_communications(kind="report") == []
    remaining = backend.store.list_session_artifacts("agent-A")
    assert [{"kind": r["kind"], "ref": r["ref"]} for r in remaining] == [
        {"kind": "prenode", "ref": "draft:KERNEL_RESIDUE"},
        {"kind": "file", "ref": "notes/scratch.md"},
        {"kind": "prenode", "ref": "draft:PHANTOM"},
    ]

    # The retry carries the preserved records: the report lists them and the
    # prenode's provenance back-link is stamped.
    backend.store.delete_session_artifact_records([phantom_record])
    comm_tools.write_report(
        backend,
        payload=_covering_payload(backend, brief["id"]),
        subagent_session_id="agent-A",
    )
    (report,) = backend.store.list_communications(kind="report")
    prenode_entry, file_entry = report["payload"]["artifacts"]
    assert prenode_entry == {"kind": "prenode", "ref": "draft:KERNEL_RESIDUE"}
    assert (file_entry["kind"], file_entry["ref"]) == ("file", "notes/scratch.md")
    assert file_entry["hash"] == sha256(b"wip").hexdigest()
    assert _read_provenance(backend, "draft:KERNEL_RESIDUE") == report["id"]
    # The folded-in records are now deleted; nothing leaks to a later report.
    assert backend.store.list_session_artifacts("agent-A") == []


def test_a_deleted_hook_recorded_file_is_dropped_and_named(
    project_root: Path,
) -> None:
    """The issue's own scenario: a round cleans an abandoned probe script out of
    its record directory before reporting. The report is written, the entry is
    not in it, and the response says which entry went and why."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")

    target = backend.store.target_create(label="dropped artifact")
    brief = backend.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"],
        revision=target["revision"], round=0,
        payload={
            "success_criteria": ["evaluated residue"],
            "failure_modes": ["DO NOT skip the boundary check"],
        },
    )
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="agent-A")

    kept = project_root / "notes" / "kept.md"
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text("carried", encoding="utf-8")
    backend.store.record_session_artifact(
        subagent_session_id="agent-A", artifact_kind="file",
        artifact_ref="notes/kept.md",
    )
    probe = project_root / "notes" / "probe.wl"
    probe.write_text("(* abandoned *)", encoding="utf-8")
    backend.store.record_session_artifact(
        subagent_session_id="agent-A", artifact_kind="file",
        artifact_ref="notes/probe.wl",
    )
    probe.unlink()

    text = comm_tools.write_report(
        backend,
        payload=_covering_payload(backend, brief["id"]),
        subagent_session_id="agent-A",
    )

    assert "Report written" in text
    assert (
        "artifacts[2] dropped: 'notes/probe.wl' was recorded by the file-write "
        "hook but is no longer on disk; the report lists only files present "
        "when it is written."
    ) in text
    (report,) = backend.store.list_communications(kind="report")
    (entry,) = report["payload"]["artifacts"]
    # The entry carries the file's hash at report time: the completion gate
    # compares a Critic's verdict against it.
    assert (entry["kind"], entry["ref"]) == ("file", "notes/kept.md")
    assert entry["hash"] == sha256(b"carried").hexdigest()
    assert not probe.exists(), "the gate must not push the agent to recreate it"


def test_crash_after_durable_report_retries_to_convergence(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The artifact-record delete runs last, in its own transaction: a crash
    after the report row and back-links are durable leaves the records behind
    — kept, never lost. A retry re-reads them, re-writes the same report for
    the brief, and completes the delete."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")

    target = backend.store.target_create(label="B3 crash window")
    brief = backend.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"],
        revision=target["revision"], round=0,
        payload={
            "success_criteria": ["evaluated residue"],
            "failure_modes": ["DO NOT skip the boundary check"],
        },
    )
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="agent-A")
    graph_tools.graph_store_prenode(
        backend, label_stem="kernel_residue", description="d", content="c",
        subagent_session_id="agent-A",
    )

    real_delete = backend.store.delete_session_artifact_records

    def crashing_delete(record_ids):
        raise RuntimeError("simulated crash before artifact-record delete")

    monkeypatch.setattr(
        backend.store, "delete_session_artifact_records", crashing_delete
    )
    with pytest.raises(RuntimeError, match="simulated crash"):
        comm_tools.write_report(
            backend,
            payload=_covering_payload(backend, brief["id"]),
            subagent_session_id="agent-A",
        )
    monkeypatch.setattr(
        backend.store, "delete_session_artifact_records", real_delete
    )

    # The report row is durable and the records were kept, never lost.
    (report,) = backend.store.list_communications(kind="report")
    kept = backend.store.list_session_artifacts("agent-A")
    assert [r["ref"] for r in kept] == ["draft:KERNEL_RESIDUE"]

    # The retry converges: one report for the brief, artifacts folded in and
    # the records finally deleted.
    comm_tools.write_report(
        backend,
        payload=_covering_payload(backend, brief["id"]),
        subagent_session_id="agent-A",
    )
    (report_after,) = backend.store.list_communications(kind="report")
    assert report_after["id"] == report["id"]
    assert report_after["payload"]["artifacts"] == [
        {"kind": "prenode", "ref": "draft:KERNEL_RESIDUE"}
    ]
    assert backend.store.list_session_artifacts("agent-A") == []
