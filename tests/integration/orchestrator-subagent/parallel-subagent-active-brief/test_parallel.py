"""Parallel-subagent active-brief routing (closes ACTIVE-BRIEF-HOOK-1).

Two resolution paths, with different determinism guarantees:

The binding is durable shared state on ``agent_sessions.brief_id``
(``BackendService.resolve_active_brief``), with two resolution paths:

- Layer 1 — race-free PreToolUse input injection (Claude Code, Codex).
  Per-subagent ``subagent_session_id`` resolves each report to its own
  binding with no shared-slot fallback, so parallel subagents never
  collide; payloads carry ``_attribution_layer="1"``.
- Sequential path — a strictly-sequential harness without per-subagent ids
  dispatches serially, so the latest durable binding is the active
  one; reports with no subagent id resolve to it and carry
  ``_attribution_layer="legacy"``.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project

from tests.conftest import compose_staffing


def _report_payload_by_summary(backend: BackendService, summary: str) -> dict:
    """The enriched report payload for the report carrying ``summary``.

    ``comm.write_report`` returns authored prose now; the attribution assertions
    read the backend-filled payload (brief_id, _attribution_layer) from the
    stored ``communications`` row instead of parsing the tool output."""
    import json as _json

    with sqlite3.connect(backend.store.paths.db_path) as conn:
        rows = conn.execute(
            "SELECT payload_json FROM communications WHERE kind = 'report'"
        ).fetchall()
    for (payload_json,) in rows:
        payload = _json.loads(payload_json)
        if payload.get("summary") == summary:
            return payload
    raise AssertionError(f"no report with summary {summary!r}")


_BRIEF_SUCCESS = ["wrote it"]
# Brief failure_modes use the "DO NOT …" form; the report copies each as
# "I DID NOT …" (the two-form convention; coverage matches on the stem).
_BRIEF_FAILURE = ["DO NOT cut corners"]
_REPORT_FAILURE = [m.replace("DO NOT ", "I DID NOT ", 1) for m in _BRIEF_FAILURE]


def _seed_briefs(backend: BackendService) -> tuple[str, str]:
    target = backend.store.target_create(label="Two-subagent fixture")
    b1 = backend.store.upsert_communication(
        kind="brief",
        role_set="calculator",
        target_id=target["id"],
        revision=target["revision"],
        round=1,
        payload={
            "success_criteria": list(_BRIEF_SUCCESS),
            "failure_modes": list(_BRIEF_FAILURE),
        },
    )
    b2 = backend.store.upsert_communication(
        kind="brief",
        role_set="calculator-critic",
        target_id=target["id"],
        revision=target["revision"],
        round=1,
        payload={
            "success_criteria": list(_BRIEF_SUCCESS),
            "failure_modes": list(_BRIEF_FAILURE),
        },
    )
    return b1["id"], b2["id"]


def _judge_target_completion(
    backend: BackendService, brief_id: str, *, subagent_session_id: str | None = None
) -> None:
    """The critic's whole-work verdict.

    A complete, unblocked critic report does not land without one, so the
    critic-side dispatches in this module cast it before reporting; what these
    tests are about is which bucket the report drains, not the loop's outcome.
    """
    brief = backend.store.get_communication(brief_id)
    completion = next(
        row
        for row in backend._open_product_approval_rows(
            brief["target_id"], brief["role_set"]
        )
        if row["kind"] == "target_completion"
    )
    comm_tools.judge_target_completion(
        backend,
        hash=completion["hash"],
        verdict="NOISSUE",
        feedback="the deliverables are met",
        subagent_session_id=subagent_session_id,
    )


def _seed_artifact(project_root: Path, name: str) -> str:
    rel = f"notes/{name}"
    path = project_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("body", encoding="utf-8")
    return rel


def _idless_binding_session(backend: BackendService) -> str:
    """The single open id-less binding's ``seq:`` session id — the per-dispatch
    artifact-bucket key an MCP-tool write on the sequential path records
    under, and the one ``comm.write_report`` drains."""
    sessions = [
        b["session_id"] for b in backend.store.list_open_bindings() if b["idless"]
    ]
    (session_id,) = sessions
    return session_id


def _covering_payload(backend: BackendService, brief_id: str, summary: str) -> dict:
    """A report covering the brief's merged checklist (brief ∪ role baseline).

    ``comm.get_brief`` persisted ``resolved_success_criteria`` /
    ``resolved_failure_modes`` on the brief; a real agent copies those. Mirror it
    so the report satisfies merged coverage regardless of the role's baseline."""
    payload = backend.store.get_communication(brief_id)["payload"]
    return {
        "summary": summary,
        "success_criteria": [
            {"text": text, "checked": True}
            for text in payload.get("resolved_success_criteria") or _BRIEF_SUCCESS
        ],
        "failure_modes": [
            {"text": text, "checked": True}
            for text in payload.get("resolved_failure_modes") or _REPORT_FAILURE
        ],
    }


def test_layer1_persubagent_session_id_routes_each_report_to_its_brief(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    brief1_id, brief2_id = _seed_briefs(backend)

    # Two subagents independently call brief.get.
    comm_tools.get_brief(backend, brief_id=brief1_id, subagent_session_id="s1")
    comm_tools.get_brief(backend, brief_id=brief2_id, subagent_session_id="s2")

    # Each subagent's PostToolUse hook would have logged its own writes;
    # simulate that.
    rel1 = _seed_artifact(project_root, "s1.md")
    rel2 = _seed_artifact(project_root, "s2.md")
    backend.store.record_session_artifact(
        subagent_session_id="s1", artifact_kind="file", artifact_ref=rel1
    )
    backend.store.record_session_artifact(
        subagent_session_id="s2", artifact_kind="file", artifact_ref=rel2
    )

    comm_tools.write_report(
        backend, payload=_covering_payload(backend, brief1_id, "s1 done"), subagent_session_id="s1"
    )
    _judge_target_completion(backend, brief2_id, subagent_session_id="s2")
    comm_tools.write_report(
        backend, payload=_covering_payload(backend, brief2_id, "s2 done"), subagent_session_id="s2"
    )

    r1 = _report_payload_by_summary(backend, "s1 done")
    r2 = _report_payload_by_summary(backend, "s2 done")
    assert r1["brief_id"] == brief1_id
    assert r1["_attribution_layer"] == "1"
    assert r2["brief_id"] == brief2_id
    assert r2["_attribution_layer"] == "1"


def test_legacy_slot_falls_through_for_single_serial_subagent(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    brief1_id, _ = _seed_briefs(backend)

    comm_tools.get_brief(backend, brief_id=brief1_id)

    rel = _seed_artifact(project_root, "serial.md")
    backend.store.record_session_artifact(
        subagent_session_id=_idless_binding_session(backend), artifact_kind="file", artifact_ref=rel
    )

    comm_tools.write_report(backend, payload=_covering_payload(backend, brief1_id, "serial done"))
    body = _report_payload_by_summary(backend, "serial done")
    assert body["brief_id"] == brief1_id
    assert body["_attribution_layer"] == "legacy"


def _set_serial_dispatch(backend: BackendService, value: bool) -> None:
    """Flip the ``integration.serial_dispatch`` knob."""
    config = backend.store.load_config()
    config.setdefault("integration", {})["serial_dispatch"] = value
    backend.store.save_config(config)


def test_idless_overlap_refused_when_assume_parallel(project_root: Path) -> None:
    """Default knob (``serial_dispatch=false``, assume parallel): a second id-less
    ``get_brief`` while a prior id-less binding is still open is refused — binding
    both on the shared slot would collide their reports. The refusal names
    the three resolutions."""
    import pytest
    from openphysics.errors import ValidationError

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    brief1_id, brief2_id = _seed_briefs(backend)

    # First id-less get_brief binds brief1 on the shared slot.
    comm_tools.get_brief(backend, brief_id=brief1_id)
    # Second id-less get_brief overlaps the open binding → refused.
    with pytest.raises(ValidationError, match="serial_dispatch"):
        comm_tools.get_brief(backend, brief_id=brief2_id)


def test_the_idless_refusal_names_the_opencode_repair(project_root: Path) -> None:
    """The refusal's hook-repair remedy names each harness's registration,
    OpenCode's included: its sentence closes remedy (1), right after the
    Claude Code and Codex settings files, before remedy (2)."""
    import pytest
    from openphysics.errors import ValidationError

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    brief1_id, brief2_id = _seed_briefs(backend)
    comm_tools.get_brief(backend, brief_id=brief1_id)
    with pytest.raises(ValidationError) as refused:
        comm_tools.get_brief(backend, brief_id=brief2_id)
    assert (
        ".claude/settings.json for Claude Code, ~/.codex/config.toml for Codex). "
        "On OpenCode, check that `.opencode/opencode.json` registers the "
        "OpenPhysics plugin in the form the installed OpenCode major loads (the "
        "readiness OpenCode CLI row names the form when the file is in the other "
        "major's, the Attribution plugin row otherwise), then start a new session. "
        "(2) if this harness dispatches subagents strictly serially"
    ) in str(refused.value)
    assert str(refused.value).count("On OpenCode") == 1


def test_idless_overlap_refused_even_when_prior_binding_reported(
    project_root: Path,
) -> None:
    """The predicate change that is the whole point: an id-less prior
    binding that has ALREADY reported but is still open (its stop-hook did not
    fire) STILL refuses a second id-less ``get_brief`` under the default knob.

    The old set-C predicate excluded reported bindings; the new open-slot check
    (in ``bind_idless_if_slot_empty``) ignores reportedness, because a
    reported-but-open binding can still re-report and so must not be superseded out
    from under itself. A regression that re-added an 'unreported' qualifier would
    let the second bind through here."""
    import pytest
    from openphysics.errors import ValidationError

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    brief1_id, brief2_id = _seed_briefs(backend)

    # First id-less subagent binds brief1 AND writes its report — but its binding
    # stays open (no stop-hook closed it).
    comm_tools.get_brief(backend, brief_id=brief1_id)
    rel = _seed_artifact(project_root, "reported.md")
    backend.store.record_session_artifact(
        subagent_session_id=_idless_binding_session(backend), artifact_kind="file", artifact_ref=rel
    )
    comm_tools.write_report(backend, payload=_covering_payload(backend, brief1_id, "first reported"))

    # The binding is reported but still open.
    open_bindings = backend.store.list_open_bindings()
    assert len(open_bindings) == 1
    assert open_bindings[0]["reported"] is True

    # A second id-less get_brief must STILL refuse — reportedness is irrelevant.
    with pytest.raises(ValidationError, match="serial_dispatch"):
        comm_tools.get_brief(backend, brief_id=brief2_id)


def test_idless_supersede_resolves_latest_when_serial_dispatch(
    project_root: Path,
) -> None:
    """Knob true (``serial_dispatch=true``): the id-less path supersedes the prior
    open binding and proceeds, so by report time only the latest binding survives
    the ``ended_at IS NULL`` filter and a no-id report resolves to it."""

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    _set_serial_dispatch(backend, True)
    brief1_id, brief2_id = _seed_briefs(backend)

    comm_tools.get_brief(backend, brief_id=brief1_id)
    comm_tools.get_brief(backend, brief_id=brief2_id)

    rel = _seed_artifact(project_root, "mix.md")
    backend.store.record_session_artifact(
        subagent_session_id=_idless_binding_session(backend), artifact_kind="file", artifact_ref=rel
    )

    _judge_target_completion(backend, brief2_id)
    comm_tools.write_report(backend, payload=_covering_payload(backend, brief2_id, "mix done"))
    body = _report_payload_by_summary(backend, "mix done")
    assert body["brief_id"] == brief2_id
    assert body["_attribution_layer"] == "legacy"


def test_idless_lone_brief_proceeds_on_empty_slot(project_root: Path) -> None:
    """Default knob: a single id-less ``get_brief`` on an empty slot is legitimate
    (no peer to collide with) and proceeds; its report resolves to its brief."""

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    brief1_id, _ = _seed_briefs(backend)

    comm_tools.get_brief(backend, brief_id=brief1_id)
    rel = _seed_artifact(project_root, "lone.md")
    backend.store.record_session_artifact(
        subagent_session_id=_idless_binding_session(backend), artifact_kind="file", artifact_ref=rel
    )
    comm_tools.write_report(backend, payload=_covering_payload(backend, brief1_id, "lone done"))
    body = _report_payload_by_summary(backend, "lone done")
    assert body["brief_id"] == brief1_id


def test_stale_idful_binding_does_not_refuse_idless(project_root: Path) -> None:
    """A stale id-ful binding (SubagentStop hook down, never closed) must NOT
    refuse an id-less ``get_brief`` — the open-slot check is scoped to ``seq:``
    bindings, so an id-ful binding does not occupy the shared id-less slot."""

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    brief1_id, brief2_id = _seed_briefs(backend)

    # An id-ful subagent binds and never closes (its stop-hook didn't fire).
    comm_tools.get_brief(backend, brief_id=brief1_id, subagent_session_id="abc")
    # A later id-less get_brief must still proceed — abc is not on the seq: slot.
    comm_tools.get_brief(backend, brief_id=brief2_id)

    # And the id-less write resolves to its own (seq:) binding, not the stale
    # id-ful one — the seq:-scoped resolution branch.
    rel = _seed_artifact(project_root, "scoped.md")
    backend.store.record_session_artifact(
        subagent_session_id=_idless_binding_session(backend), artifact_kind="file", artifact_ref=rel
    )
    _judge_target_completion(backend, brief2_id)
    comm_tools.write_report(backend, payload=_covering_payload(backend, brief2_id, "scoped done"))
    body = _report_payload_by_summary(backend, "scoped done")
    assert body["brief_id"] == brief2_id


def test_reap_clears_stale_binding_and_unblocks_idless(project_root: Path) -> None:
    """The reap closes one specific open binding, clearing the id-less slot so the
    next id-less ``get_brief`` proceeds (user-evidenced reap)."""
    import pytest
    from openphysics.errors import ValidationError

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    brief1_id, brief2_id = _seed_briefs(backend)

    comm_tools.get_brief(backend, brief_id=brief1_id)
    open_bindings = backend.store.list_open_bindings()
    assert len(open_bindings) == 1 and open_bindings[0]["idless"]
    stale_session = open_bindings[0]["session_id"]

    # While it is open, a second id-less get_brief is refused.
    with pytest.raises(ValidationError):
        comm_tools.get_brief(backend, brief_id=brief2_id)

    # Reap the stale binding → slot clears → next id-less get_brief proceeds.
    result = backend.reap_active_brief(session_id=stale_session)
    assert result["reaped"] is True
    assert result["open_bindings"] == []
    comm_tools.get_brief(backend, brief_id=brief2_id)  # no raise

    # Idempotent: reaping an already-closed binding is a no-op.
    again = backend.reap_active_brief(session_id=stale_session)
    assert again["reaped"] is False


def test_list_open_bindings_service_wraps_store(project_root: Path) -> None:
    """The read-only service wrapper returns ``{open_bindings}`` carrying the
    store's open-binding rows — the shape the extension attribution surface reads
    before any reap (GET /sessions/bindings)."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    brief1_id, _ = _seed_briefs(backend)

    # No open binding yet → empty list.
    assert backend.list_open_bindings() == {"open_bindings": []}

    comm_tools.get_brief(backend, brief_id=brief1_id)
    result = backend.list_open_bindings()
    assert list(result.keys()) == ["open_bindings"]
    assert result["open_bindings"] == backend.store.list_open_bindings()
    assert len(result["open_bindings"]) == 1 and result["open_bindings"][0]["idless"] is True


def test_bind_idless_if_slot_empty_is_atomic_check_and_bind(project_root: Path) -> None:
    """The store-level atomic check-and-bind: binds on an empty `seq:` slot,
    refuses (returns False, no row) on an occupied one. This is the single
    transaction that makes the id-less refusal guaranteed rather than a
    check-then-bind TOCTOU."""

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    brief1_id, brief2_id = _seed_briefs(backend)

    bound1 = backend.store.bind_idless_if_slot_empty(
        session_id="seq:first", brief_id=brief1_id, staffing_snapshot="[]",
    )
    assert bound1 is True
    # Slot now occupied → a second atomic bind refuses without inserting.
    bound2 = backend.store.bind_idless_if_slot_empty(
        session_id="seq:second", brief_id=brief2_id, staffing_snapshot="[]",
    )
    assert bound2 is False
    open_bindings = backend.store.list_open_bindings()
    assert [b["session_id"] for b in open_bindings] == ["seq:first"]


def test_injected_seq_prefixed_id_is_rejected(project_root: Path) -> None:
    """A harness-injected `subagent_session_id` may not start with the reserved
    `seq:` prefix — it would be misclassified as id-less by every `seq:`-scoped
    check, corrupting resolution scoping."""
    import pytest
    from openphysics.errors import ValidationError

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    brief1_id, _ = _seed_briefs(backend)

    with pytest.raises(ValidationError, match="reserved 'seq:' prefix"):
        comm_tools.get_brief(
            backend, brief_id=brief1_id, subagent_session_id="seq:forged"
        )


def test_serial_supersede_leaves_idful_binding_open(project_root: Path) -> None:
    """Knob-true id-less supersede is scoped to `seq:` bindings: it closes a prior
    open `seq:` binding but NOT an open id-ful binding (which keys its own session
    and must keep resolving). Removes the read/write `seq:`-scoping asymmetry."""

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    _set_serial_dispatch(backend, True)
    brief1_id, brief2_id = _seed_briefs(backend)

    # An id-ful binding is open (e.g. a parallel subagent the user wrongly
    # asserted serial), plus a prior id-less binding.
    backend.store.bind_active_brief(
        session_id="idful-peer", brief_id=brief1_id,
        staffing_snapshot="[]", started_at="2026-01-01T00:00:00+00:00",
        supersede_prior=False,
    )
    backend.store.bind_active_brief(
        session_id="seq:prior", brief_id=brief1_id,
        staffing_snapshot="[]", started_at="2026-01-01T00:00:01+00:00",
        supersede_prior=False,
    )

    # A knob-true id-less get_brief supersedes — only the seq: binding closes.
    comm_tools.get_brief(backend, brief_id=brief2_id)

    open_sessions = {b["session_id"] for b in backend.store.list_open_bindings()}
    assert "idful-peer" in open_sessions          # id-ful peer preserved
    assert "seq:prior" not in open_sessions        # prior id-less superseded


def test_attention_item_on_idless_overlap(project_root: Path) -> None:
    """Two open id-less bindings surface the tier-1 ``idless_brief_overlap``
    attention item; one open binding does not (normal in-flight state)."""

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    brief1_id, brief2_id = _seed_briefs(backend)

    # One open id-less binding: no overlap item.
    backend.store.bind_active_brief(
        session_id="seq:one", brief_id=brief1_id,
        staffing_snapshot="[]", started_at="2026-01-01T00:00:00+00:00",
        supersede_prior=False,
    )
    types = {i["type"] for i in backend._derive_attention_items()}
    assert "idless_brief_overlap" not in types

    # Second open id-less binding: the overlap item fires (tier 1).
    backend.store.bind_active_brief(
        session_id="seq:two", brief_id=brief2_id,
        staffing_snapshot="[]", started_at="2026-01-01T00:00:01+00:00",
        supersede_prior=False,
    )
    items = backend._derive_attention_items()
    overlap = [i for i in items if i["type"] == "idless_brief_overlap"]
    assert len(overlap) == 1
    assert overlap[0]["tier"] == 1
    assert overlap[0]["meta"]["open_idless_bindings"] == 2
    # The remedy names the hook by the name every other surface uses — the
    # readiness rows, the provider pages and the attribution panel all say
    # "attribution hook".
    assert "Repair the attribution hook" in overlap[0]["body"]


def test_two_open_idful_bindings_do_not_raise_overlap_item(project_root: Path) -> None:
    """The ``idless`` filter: two open id-FUL bindings (e.g. a SubagentStop hook
    down so neither closed) must NOT surface ``idless_brief_overlap`` — they key
    their own sessions and never collide on the shared slot. Guards the
    ``b["idless"]`` filter in the derivation."""

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    brief1_id, brief2_id = _seed_briefs(backend)

    # Two id-ful bindings, both left open (no seq: prefix).
    backend.store.bind_active_brief(
        session_id="abc", brief_id=brief1_id,
        staffing_snapshot="[]", started_at="2026-01-01T00:00:00+00:00",
        supersede_prior=False,
    )
    backend.store.bind_active_brief(
        session_id="def", brief_id=brief2_id,
        staffing_snapshot="[]", started_at="2026-01-01T00:00:01+00:00",
        supersede_prior=False,
    )
    types = {i["type"] for i in backend._derive_attention_items()}
    assert "idless_brief_overlap" not in types


def test_idless_resolution_breaks_recency_tie_by_rowid(project_root: Path) -> None:
    """Two id-less (``seq:``) bindings left open with the SAME started_at (no
    supersede) must resolve to the most recent by the rowid tiebreak — binding
    ids are random, so ordering must not depend on id. Guards the
    ``ORDER BY started_at DESC, rowid DESC`` recency tiebreak in
    ``resolve_active_brief_binding`` (the seq:-scoped id-less branch)."""

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    brief1_id, brief2_id = _seed_briefs(backend)
    ts = "2026-01-01T00:00:00+00:00"  # identical timestamp → rowid breaks the tie
    backend.store.bind_active_brief(
        session_id="seq:earlier", brief_id=brief1_id,
        staffing_snapshot="[]", started_at=ts, supersede_prior=False,
    )
    backend.store.bind_active_brief(
        session_id="seq:later", brief_id=brief2_id,
        staffing_snapshot="[]", started_at=ts, supersede_prior=False,
    )

    resolved = backend.store.resolve_active_brief_binding(subagent_session_id=None)
    # Later insert (higher rowid) wins on the equal-timestamp tie, by recency.
    assert resolved == (brief2_id, "seq:later")
