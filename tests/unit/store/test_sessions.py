"""Unit tests for the ``sessions.py`` helpers.

``record_session_artifact`` / ``list_session_artifacts`` /
``delete_session_artifact_records`` — typed artifact records
(kind ∈ {file, prenode, judgment}) produced by MCP tools
(``graph.store_prenode``, ``judge_prenode``) and the PostToolUse
hook on ``Write`` / ``Edit`` / ``NotebookEdit``. The MCP ``report.write``
call reads the list when assembling ``artifacts`` and deletes the read
rows by id only once the report is durable.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from openphysics.store import ensure_project


def _iso(offset_seconds: int = 0) -> str:
    when = datetime.now(tz=UTC) + timedelta(seconds=offset_seconds)
    return when.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def test_record_list_and_delete_session_artifacts_round_trip(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.record_session_artifact(
        subagent_session_id="agent-A",
        artifact_kind="file",
        artifact_ref="notes/x.md",
        recorded_at=_iso(),
    )
    store.record_session_artifact(
        subagent_session_id="agent-A",
        artifact_kind="prenode",
        artifact_ref="draft:foo",
        recorded_at=_iso(),
    )
    store.record_session_artifact(
        subagent_session_id="agent-B",
        artifact_kind="file",
        artifact_ref="notes/other.md",
        recorded_at=_iso(),
    )

    rows_a = store.list_session_artifacts("agent-A")
    assert [{"kind": r["kind"], "ref": r["ref"]} for r in rows_a] == [
        {"kind": "file", "ref": "notes/x.md"},
        {"kind": "prenode", "ref": "draft:foo"},
    ]

    # The read is non-destructive: listing again returns the same rows.
    assert store.list_session_artifacts("agent-A") == rows_a

    # Deletion is by the exact record_ids read; other subagents are isolated.
    assert store.delete_session_artifact_records(
        [r["record_id"] for r in rows_a]
    ) == 2
    assert store.list_session_artifacts("agent-A") == []
    assert [
        {"kind": r["kind"], "ref": r["ref"]}
        for r in store.list_session_artifacts("agent-B")
    ] == [{"kind": "file", "ref": "notes/other.md"}]

    # An empty id list is a no-op.
    assert store.delete_session_artifact_records([]) == 0


def test_record_inserted_between_list_and_delete_survives(project_root: Path) -> None:
    """Window shape: deletion is by the exact record_ids read, so a record
    inserted after the read — never validated, never folded into the report —
    survives for the next report."""
    store = ensure_project(project_root)
    store.record_session_artifact(
        subagent_session_id="agent-A",
        artifact_kind="file",
        artifact_ref="notes/x.md",
        recorded_at=_iso(),
    )
    listed = store.list_session_artifacts("agent-A")
    store.record_session_artifact(
        subagent_session_id="agent-A",
        artifact_kind="file",
        artifact_ref="notes/late.md",
        recorded_at=_iso(),
    )
    assert store.delete_session_artifact_records(
        [r["record_id"] for r in listed]
    ) == 1
    assert [r["ref"] for r in store.list_session_artifacts("agent-A")] == [
        "notes/late.md"
    ]


def _seed_bound_session(store, *, session_id: str) -> str:
    """Create a target+brief and bind a session to it; return the draft handle
    of a fresh prenode to judge."""
    target = store.target_create(label="Attribution fixture")
    brief = store.upsert_communication(
        kind="brief",
        role_set="calculator-critic",
        target_id=target["id"],
        round=1,
        payload={"success_criteria": ["x"], "failure_modes": ["DO NOT skip"]},
    )
    store.bind_active_brief(
        session_id=session_id, brief_id=brief["id"], staffing_snapshot="[]"
    )
    draft = store.store_prenode(
        label_stem="attr_target", description="d", content="c"
    )
    return draft.draft.draft_handle


def _judge_change_rows(store) -> list[dict]:
    with store._connect() as conn:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT session_id, attribution_status FROM change_log "
                "WHERE operation = 'judge_prenode'"
            ).fetchall()
        ]


def test_judge_prenode_born_attributed_when_session_known(project_root: Path) -> None:
    """DF7-1: a write whose session is known at the boundary is born attributed,
    not nulled for the transcript watcher to reconstruct."""
    store = ensure_project(project_root)
    handle = _seed_bound_session(store, session_id="critic-1")

    store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=store.prenode_live_hash(handle),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="looks good",
        session_id="critic-1",
    )

    rows = _judge_change_rows(store)
    assert rows == [{"session_id": "critic-1", "attribution_status": "certain"}]


def test_judge_prenode_unattributed_when_session_absent(project_root: Path) -> None:
    """The seam defaults preserve the prior behavior: no session at the boundary
    → born unattributed (the watcher resolves it)."""
    store = ensure_project(project_root)
    handle = _seed_bound_session(store, session_id="critic-2")

    store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=store.prenode_live_hash(handle),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="ok",
        session_id=None,
    )

    rows = _judge_change_rows(store)
    assert rows == [{"session_id": None, "attribution_status": "unattributed"}]


def _bind(store, session_id: str, started_at: str, *, supersede: bool = False) -> None:
    target = store.target_create(label=f"fixture-{session_id}")
    brief = store.upsert_communication(
        kind="brief",
        role_set="calculator",
        target_id=target["id"],
        round=1,
        payload={"success_criteria": ["x"], "failure_modes": ["DO NOT y"]},
    )
    store.bind_active_brief(
        session_id=session_id,
        brief_id=brief["id"],
        staffing_snapshot="[]",
        started_at=started_at,
        supersede_prior=supersede,
    )


def _insert_change(
    store, *, actor: str, operation: str, created_at: str, session_id: str | None = None
) -> None:
    with store._write_transaction() as conn:
        store._log_target_change(
            conn,
            target_kind="node",
            target_id="1",
            target_label_snapshot="N",
            operation=operation,
            actor=actor,
            created_at=created_at,
            session_id=session_id,
        )


def _system_rows(store) -> list[dict]:
    with store._connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT session_id, attribution_status FROM change_log WHERE actor = 'system'"
            ).fetchall()
        ]


def test_system_cascade_attributed_from_active_binding(project_root: Path) -> None:
    """DF7-1: an agent-triggered system cascade is attributed from the active
    binding window, not from same-timestamp coincidence."""
    store = ensure_project(project_root)
    _bind(store, "critic-1", _iso(-10))
    when = _iso(0)
    _insert_change(store, actor="agent", operation="update", created_at=when)
    _insert_change(store, actor="system", operation="invalidate_review", created_at=when)

    store.apply_change_attributions([])

    assert _system_rows(store) == [
        {"session_id": "critic-1", "attribution_status": "probable"}
    ]


def test_system_cascade_abstains_when_binding_and_timestamp_ambiguous(
    project_root: Path,
) -> None:
    """Two bindings open and the same-instant agent write is unattributed → no
    binding-window and no same-timestamp fallback resolves it; stays
    unattributed rather than guessing between concurrent subagents."""
    store = ensure_project(project_root)
    _bind(store, "s1", _iso(-10))
    _bind(store, "s2", _iso(-5))  # supersede=False → both windows open
    when = _iso(0)
    _insert_change(store, actor="agent", operation="update", created_at=when)
    _insert_change(store, actor="system", operation="invalidate_review", created_at=when)

    store.apply_change_attributions([])

    assert _system_rows(store) == [
        {"session_id": None, "attribution_status": "unattributed"}
    ]


def test_system_cascade_falls_back_to_same_timestamp_when_binding_ambiguous(
    project_root: Path,
) -> None:
    """When the binding window is ambiguous (e.g. an id-injecting harness with no
    subagent-stop hook leaves several windows open) but the same-instant agent
    write is attributed to a single session, that session is inherited — the
    non-regressing fallback for the prior same-timestamp behavior."""
    store = ensure_project(project_root)
    _bind(store, "s1", _iso(-10))
    _bind(store, "s2", _iso(-5))  # two open windows → binding ambiguous
    when = _iso(0)
    _insert_change(
        store, actor="agent", operation="update", created_at=when, session_id="s1"
    )
    _insert_change(store, actor="system", operation="invalidate_review", created_at=when)

    store.apply_change_attributions([])

    assert _system_rows(store) == [
        {"session_id": "s1", "attribution_status": "probable"}
    ]


def test_system_cascade_not_attributed_without_agent_trigger(project_root: Path) -> None:
    """A system row with no same-instant agent write (human/daemon-triggered) is
    not a subagent's work and is left unattributed."""
    store = ensure_project(project_root)
    _bind(store, "s1", _iso(-10))
    when = _iso(0)
    _insert_change(store, actor="human", operation="update", created_at=when)
    _insert_change(store, actor="system", operation="invalidate_review", created_at=when)

    store.apply_change_attributions([])

    assert _system_rows(store) == [
        {"session_id": None, "attribution_status": "unattributed"}
    ]


def test_record_session_artifact_rejects_unknown_kind(project_root: Path) -> None:
    store = ensure_project(project_root)
    with pytest.raises(ValueError, match="artifact_kind"):
        store.record_session_artifact(
            subagent_session_id="agent-A",
            artifact_kind="bogus",
            artifact_ref="x",
        )


def _manifest(store, provider: str, bundle_hashes: dict[str, str]) -> None:
    store.record_provider_artifact_manifest(
        provider=provider,
        provider_adapter_version=f"{provider}:0.1",
        staffing_snapshot={},
        settings_snapshot={},
        capability_snapshot={},
        source_inputs_hash=f"source-{provider}",
        provider_inputs_hash=f"provider-{provider}",
        stale_check_hash=f"stale-{provider}",
        diagnostics=[],
        manifest={"composition": {"bundle_hashes": bundle_hashes}},
    )


def test_current_bundle_hash_reads_the_configured_providers_manifest(
    project_root: Path,
) -> None:
    """A second provider's newer manifest must not supply the bundle hash.

    ``provider_artifact_manifests`` holds every provider a project has ever
    composed for. The stale-main-bundle warning compares a session's stamped
    hash against the composition its role file actually came from, so an
    unscoped "newest manifest" read makes the warning fire (or fail to fire)
    on a bundle map from a harness the session never ran under.
    """
    store = ensure_project(project_root)
    store.update_provider_setting("claude_code")
    _manifest(store, "claude_code", {"staff.calculator": "hash-claude"})
    # A later composition for the *other* harness — newest row overall.
    _manifest(store, "codex", {"staff.calculator": "hash-codex"})

    assert store.current_bundle_hash("calculator") == "hash-claude"

    store.update_provider_setting("codex")
    assert store.current_bundle_hash("calculator") == "hash-codex"


def test_current_bundle_hash_is_none_when_the_configured_provider_never_composed(
    project_root: Path,
) -> None:
    """Another provider's manifest is not a fallback: no composition for the
    configured harness means there is no current bundle hash to stamp."""
    store = ensure_project(project_root)
    store.update_provider_setting("claude_code")
    _manifest(store, "codex", {"staff.calculator": "hash-codex"})
    assert store.current_bundle_hash("calculator") is None


def test_list_provider_artifact_manifests_provider_filter(project_root: Path) -> None:
    """The unscoped read still spans providers; the filter narrows to one."""
    store = ensure_project(project_root)
    _manifest(store, "claude_code", {"staff.calculator": "a"})
    _manifest(store, "codex", {"staff.calculator": "b"})

    unscoped = store.list_provider_artifact_manifests(limit=10)
    assert {row["provider"] for row in unscoped} == {"claude_code", "codex"}

    scoped = store.list_provider_artifact_manifests(limit=10, provider="codex")
    assert [row["provider"] for row in scoped] == ["codex"]


def _bound_brief(store) -> dict:
    """A real brief communication — ``agent_sessions.brief_id`` is a FK."""
    target = store.target_create(label="Binding fixture")
    return store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"], round=0,
        payload={"objective": "x"},
    )


def test_clear_active_brief_reaches_only_a_bound_session(project_root: Path) -> None:
    """The clear ends *bindings*, not sessions. An unscoped ``ended_at`` write
    would end whatever row the caller named — a main thread among them, which
    drops it out of the live set the presence indicator reads."""
    store = ensure_project(project_root)
    store.bind_main_session_role(session_id="main-O", role_set="orchestrator")
    brief_id = _bound_brief(store)["id"]
    store.bind_active_brief(
        session_id="sub-A", brief_id=brief_id, staffing_snapshot="[]"
    )

    assert store.clear_active_brief(session_id="main-O") is False
    assert store.clear_active_brief(session_id="unknown-session") is False
    assert store.clear_active_brief(session_id="sub-A") is True
    # Idempotent: a second clear of a closed binding reports no row closed.
    assert store.clear_active_brief(session_id="sub-A") is False

    rows = {row["session_id"]: row for row in store.list_sessions(limit=None)}
    assert rows["main-O"]["ended_at"] is None
    assert rows["sub-A"]["ended_at"] is not None
    # The binding row keeps its brief_id — the watcher's report correlation.
    assert rows["sub-A"]["brief_id"] == brief_id
    assert store.list_open_bindings() == []


def test_is_main_session_discriminates_main_from_subagent(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.bind_main_session_role(session_id="main-O", role_set="orchestrator")
    store.bind_active_brief(
        session_id="sub-A", brief_id=_bound_brief(store)["id"], staffing_snapshot="[]"
    )

    assert store.is_main_session("main-O") is True
    assert store.is_main_session("sub-A") is False
    assert store.is_main_session("never-seen") is False


# --- an imported session's roster hash --------------------------------------


_ROSTER = [{"role_set": "calculator", "model": "opus"}]
_PLACEHOLDER_JSON = '{"unavailable": true}'


def _roster_hash(roster: object) -> str:
    """The content hash a session records its roster under."""
    return hashlib.sha256(
        json.dumps(roster, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _published_session(session_id: str, snapshot_hash: str) -> dict[str, object]:
    """One `attribution_session` unit, deserialized."""
    return {
        "session_id": session_id,
        "display_name": None,
        "session_kind": "subagent",
        "brief_id": None,
        "staffing_snapshot_hash": snapshot_hash,
        "role_attribution": "calculator",
        "role_attribution_confidence": "probable",
        "provider": "claude_code",
        "model": "opus",
        "started_at": "2026-01-05T00:00:00Z",
        "ended_at": None,
    }


def _session_hashes(store) -> dict[str, str]:
    with store._connect() as conn:
        return {
            row["session_id"]: row["staffing_snapshot_hash"]
            for row in conn.execute(
                "SELECT session_id, staffing_snapshot_hash FROM agent_sessions"
            )
        }


def _rosters(store) -> dict[str, str]:
    with store._connect() as conn:
        return {
            row["snapshot_hash"]: row["snapshot_json"]
            for row in conn.execute(
                "SELECT snapshot_hash, snapshot_json FROM staffing_snapshots"
            )
        }


def test_an_imported_session_keeps_its_published_roster_hash(
    project_root: Path,
) -> None:
    """The hash is a snapshot value and is written as carried; the roster it names
    does not travel, so its row here is the placeholder."""
    store = ensure_project(project_root)
    published = _roster_hash(_ROSTER)

    store.apply_shared_attribution_sessions([_published_session("sess-in", published)])

    assert _session_hashes(store) == {"sess-in": published}
    assert _rosters(store)[published] == _PLACEHOLDER_JSON
    (listed,) = store.list_sessions()
    assert listed["staffing_snapshot"] == {"unavailable": True}


def test_a_roster_recorded_after_the_import_fills_its_placeholder(
    project_root: Path,
) -> None:
    """A later local session under the same roster records it over the placeholder,
    so neither session reads the roster as unavailable."""
    store = ensure_project(project_root)
    published = _roster_hash(_ROSTER)
    store.apply_shared_attribution_sessions([_published_session("sess-in", published)])

    store.upsert_session_record(
        {
            "session_id": "sess-local",
            "session_kind": "main",
            "started_at": "2026-01-06T00:00:00Z",
            "staffing_snapshot": _ROSTER,
        }
    )

    assert _session_hashes(store) == {"sess-in": published, "sess-local": published}
    assert _rosters(store)[published] == json.dumps(_ROSTER, sort_keys=True)
    assert {
        session["session_id"]: session["staffing_snapshot"]
        for session in store.list_sessions()
    } == {"sess-in": _ROSTER, "sess-local": _ROSTER}


def test_an_import_leaves_a_roster_held_here_as_it_is(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.upsert_session_record(
        {
            "session_id": "sess-local",
            "session_kind": "main",
            "started_at": "2026-01-06T00:00:00Z",
            "staffing_snapshot": _ROSTER,
        }
    )
    published = _roster_hash(_ROSTER)

    store.apply_shared_attribution_sessions([_published_session("sess-in", published)])

    assert _session_hashes(store) == {"sess-in": published, "sess-local": published}
    assert _rosters(store)[published] == json.dumps(_ROSTER, sort_keys=True)


# --- the order stored turns read in -------------------------------------------


def test_turns_that_started_at_one_moment_read_by_text_then_index_then_id(
    project_root: Path,
) -> None:
    """Two start times naming one moment read in their text's order; one
    start time, by the stored index; one start time and one index, by id."""
    store = ensure_project(project_root)
    store.upsert_session_record(
        {
            "session_id": "ties",
            "session_kind": "main",
            "staffing_snapshot": [],
            "provider": "codex",
            "started_at": "2026-11-01T09:00:00Z",
        }
    )
    store.upsert_turn_records(
        "ties",
        [
            {"turn_id": "t-f", "turn_index": 0, "started_at": "2026-11-01T12:00:00Z"},
            {"turn_id": "t-e", "turn_index": 0, "started_at": "2026-11-01T12:00:00Z"},
            {"turn_id": "t-c", "turn_index": 1, "started_at": "2026-11-01T11:00:00Z"},
            {"turn_id": "t-d", "turn_index": 0, "started_at": "2026-11-01T11:00:00Z"},
            {"turn_id": "t-b", "turn_index": 0, "started_at": "2026-11-01T10:00:00Z"},
            {"turn_id": "t-a", "turn_index": 2, "started_at": "2026-11-01T10:00:00.000000Z"},
        ],
    )

    assert [turn["turn_id"] for turn in store.list_session_turns("ties")] == [
        "t-a",
        "t-b",
        "t-d",
        "t-c",
        "t-e",
        "t-f",
    ]
