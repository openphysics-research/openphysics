"""``communications.search`` MCP tool + store search helpers.

Covers the filter combinations the Assistant uses when the user
references a brief / report from a partial description, plus the
SQLite-LIKE escaping that keeps ``%`` and ``_`` from acting as
wildcards in user-supplied substrings.
"""
from __future__ import annotations

from pathlib import Path

from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project


def _seed(backend: BackendService, *, kind: str, role_set: str, target_id: str | None,
          round_: int | None, summary: str, open_questions=None,
          blocked: bool = False, blocked_on: str | None = None,
          incomplete: bool | None = None, success_criteria=None,
          failure_modes=None) -> dict:
    payload: dict = {"summary": summary}
    if open_questions is not None:
        payload["open_questions"] = open_questions
    if blocked:
        payload["blocked"] = True
    if blocked_on is not None:
        payload["blocked_on"] = blocked_on
    if incomplete is not None:
        payload["incomplete"] = incomplete
    if success_criteria is not None:
        payload["success_criteria"] = success_criteria
    if failure_modes is not None:
        payload["failure_modes"] = failure_modes
    return backend.store.upsert_communication(
        kind=kind, role_set=role_set, target_id=target_id, round=round_, payload=payload
    )


def test_search_filters_by_role_kind_target(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target_a = backend.store.target_create(label="A", state="ready")
    target_b = backend.store.target_create(label="B", state="ready")
    _seed(backend, kind="brief", role_set="calculator", target_id=target_a["id"], round_=0,
          summary="kernel discussion")
    _seed(backend, kind="report", role_set="calculator-critic", target_id=target_a["id"], round_=0,
          summary="critic findings")
    _seed(backend, kind="brief", role_set="calculator", target_id=target_b["id"], round_=0,
          summary="boundary problem")

    by_role = backend.store.search_communications(role_set="calculator-critic")
    assert {row["role_set"] for row in by_role} == {"calculator-critic"}

    by_target = backend.store.search_communications(target_id=target_b["id"])
    assert {row["target_id"] for row in by_target} == {target_b["id"]}

    only_briefs = backend.store.search_communications(kind="brief")
    assert {row["kind"] for row in only_briefs} == {"brief"}


def test_search_substring_escapes_like_wildcards(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="X", state="ready")
    _seed(backend, kind="brief", role_set="r", target_id=target["id"], round_=0,
          summary="100% complete")
    # Bait rows that stay OUT of the results only if the LIKE metacharacters are
    # escaped. Unescaped, '%' and '_' act as wildcards and would pull these in.
    _seed(backend, kind="brief", role_set="r", target_id=target["id"], round_=1,
          summary="100 tasks remaining")   # an unescaped '%' wildcard would match this
    _seed(backend, kind="brief", role_set="r", target_id=target["id"], round_=2,
          summary="path a_b literal")
    _seed(backend, kind="brief", role_set="r", target_id=target["id"], round_=3,
          summary="path axb wildcarded")   # an unescaped '_' wildcard would match an "a_b" search

    # '%' must be treated literally: "100%" matches "100% complete" only.
    pct = {row["summary"] for row in backend.store.search_communications(substring="100%")}
    assert "100% complete" in pct
    assert "100 tasks remaining" not in pct

    # '_' must be treated literally, not as SQL's single-character wildcard.
    underscore = {row["summary"] for row in backend.store.search_communications(substring="a_b")}
    assert "path a_b literal" in underscore
    assert "path axb wildcarded" not in underscore


def test_search_returns_headers_not_bodies(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="Y", state="ready")
    big_payload_marker = "A" * 50
    _seed(backend, kind="report", role_set="r", target_id=target["id"], round_=0,
          summary=big_payload_marker)
    rows = backend.store.search_communications(substring=big_payload_marker)
    assert len(rows) == 1
    row = rows[0]
    # Header has the summary; no full payload key.
    assert row["summary"] == big_payload_marker
    assert "payload" not in row


def test_list_recent_blockers_returns_only_blocked_rows(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="Z", state="ready")
    # A report with a non-blocking open question is NOT a blocker.
    _seed(backend, kind="report", role_set="calculator", target_id=target["id"], round_=0,
          summary="ok", open_questions=["minor convention question"])
    # A blocked report IS.
    _seed(backend, kind="report", role_set="calculator-critic", target_id=target["id"], round_=1,
          summary="stuck", blocked=True, blocked_on="Round cap reached (2/2); not APPROVED: draft:foo")
    blockers = backend.store.list_recent_blockers()
    assert len(blockers) == 1
    assert blockers[0]["summary"] == "stuck"
    assert blockers[0]["blocked_on"] == "Round cap reached (2/2); not APPROVED: draft:foo"


def test_list_recent_blockers_does_not_lose_older_blockers_behind_unblocked(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="Paged blockers", state="ready")
    blocker = _seed(
        backend,
        kind="report",
        role_set="calculator-critic",
        target_id=target["id"],
        round_=0,
        summary="older real blocker",
        blocked=True,
        blocked_on="Need user choice on the regulator.",
    )
    for idx in range(15):
        _seed(
            backend,
            kind="report",
            role_set="calculator",
            target_id=target["id"],
            round_=idx + 1,
            summary=f"newer unblocked report {idx}",
        )

    blockers = backend.store.list_recent_blockers(limit=5)
    assert any(row["id"] == blocker["id"] for row in blockers)


def test_list_recent_incomplete_warnings_surfaces_non_blocking_incomplete(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="W", state="ready")
    # Complete report: not a warning.
    _seed(backend, kind="report", role_set="calculator", target_id=target["id"], round_=0,
          summary="clean", incomplete=False)
    # Incomplete, non-blocking: IS a warning.
    warn = _seed(backend, kind="report", role_set="calculator", target_id=target["id"],
                 round_=1, summary="partial", incomplete=True)
    warnings = backend.store.list_recent_incomplete_warnings()
    assert len(warnings) == 1
    assert warnings[0]["id"] == warn["id"]
    assert warnings[0]["summary"] == "partial"


def test_list_recent_incomplete_warnings_splits_by_target_activity(
    project_root: Path,
) -> None:
    # active_targets=False serves settled (and unresolvable) targets only;
    # True serves queued/inflight targets only; None serves both.
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    backend.compose_skills()
    settled = backend.store.target_create(label="SETTLED", state="ready")
    settled_row = _seed(backend, kind="report", role_set="calculator",
                        target_id=settled["id"], round_=0, summary="settled partial",
                        incomplete=True)
    active = backend.store.target_create(label="ACTIVE", state="ready")
    backend.advance_target_to_inflight(active["id"])
    active_row = _seed(backend, kind="report", role_set="calculator",
                       target_id=active["id"], round_=0, summary="active partial",
                       incomplete=True)
    settled_ids = {r["id"] for r in backend.store.list_recent_incomplete_warnings(active_targets=False)}
    active_ids = {r["id"] for r in backend.store.list_recent_incomplete_warnings(active_targets=True)}
    all_ids = {r["id"] for r in backend.store.list_recent_incomplete_warnings()}
    assert settled_ids == {settled_row["id"]}
    assert active_ids == {active_row["id"]}
    assert all_ids == {settled_row["id"], active_row["id"]}


def test_derived_lists_carry_the_checklist_verdict(project_root: Path) -> None:
    """Counts and the first unchecked item, derived per read from the payload.

    The row that renders a blocker states its verdict from these: the summary is
    prose whose author positions the verdict freely, and the checklist carries
    the same verdict at a fixed place.
    """
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="C", state="ready")
    _seed(
        backend, kind="report", role_set="calculator", target_id=target["id"],
        round_=0, summary="reads like a clean pass", blocked=True,
        blocked_on="the convention",
        success_criteria=[
            {"text": "Ticked criterion", "checked": True},
            {"text": "Extract the 1/eps pole", "checked": False,
             "reason": "the convention is unfixed", "blocked": True},
        ],
        failure_modes=[
            {"text": "I DID NOT guess a scheme", "checked": False,
             "reason": "a scheme was assumed to get a number out"},
        ],
    )
    row = backend.store.list_recent_blockers()[0]
    assert row["checklist_total"] == 3
    assert row["checklist_unchecked"] == 2
    # The first unchecked item in payload order, success_criteria first.
    assert row["first_unchecked"] == {
        "text": "Extract the 1/eps pole",
        "reason": "the convention is unfixed",
    }


def test_derived_lists_carry_the_checklist_verdict_for_warnings(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="CW", state="ready")
    _seed(
        backend, kind="report", role_set="writer", target_id=target["id"],
        round_=0, summary="partial", incomplete=True,
        success_criteria=[
            {"text": "Write section three", "checked": False,
             "reason": "the scheme is unchosen"},
        ],
    )
    row = backend.store.list_recent_incomplete_warnings()[0]
    assert row["checklist_total"] == 1
    assert row["checklist_unchecked"] == 1
    assert row["first_unchecked"]["text"] == "Write section three"


def test_a_report_without_a_checklist_derives_empty_counts(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="CN", state="ready")
    _seed(backend, kind="report", role_set="calculator", target_id=target["id"],
          round_=0, summary="stuck", blocked=True, blocked_on="the convention")
    row = backend.store.list_recent_blockers()[0]
    assert row["checklist_total"] == 0
    assert row["checklist_unchecked"] == 0
    assert row["first_unchecked"] is None


def test_list_recent_incomplete_warnings_excludes_blocked_reports(
    project_root: Path,
) -> None:
    # Precedence: a report both incomplete and blocked surfaces as a blocker,
    # not an incomplete-warning (it is never double-signalled).
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="WB", state="ready")
    _seed(backend, kind="report", role_set="calculator", target_id=target["id"], round_=0,
          summary="stuck and partial", incomplete=True, blocked=True,
          blocked_on="see blocker")
    assert backend.store.list_recent_incomplete_warnings() == []
    # ...but it does appear among blockers.
    assert len(backend.store.list_recent_blockers()) == 1


def test_derived_lists_ignore_per_item_substring_false_positives(
    project_root: Path,
) -> None:
    # A clean report whose checklist items carry per-item incomplete/blocked
    # keys matches the SQL LIKE prefilter but must be dropped by the top-level
    # Python re-check in both derived lists.
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="FP", state="ready")
    backend.store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"], round=0,
        payload={
            "summary": "clean",
            "incomplete": False,
            "blocked": False,
            "success_criteria": [
                {"text": "x", "checked": True, "incomplete": True, "blocked": True},
            ],
        },
    )
    assert backend.store.list_recent_incomplete_warnings() == []
    assert backend.store.list_recent_blockers() == []


def test_mcp_tool_envelope_shape(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="W", state="ready")
    _seed(backend, kind="brief", role_set="r", target_id=target["id"], round_=0, summary="hello")
    text = comm_tools.search(backend, kind="brief")
    # Authored prose lists the matched header rows with their summaries.
    assert "Communications (1)" in text
    assert "hello" in text
    assert "brief" in text


def test_search_truncation_is_visible(project_root: Path) -> None:
    # A limit-truncated result says so; "exactly N matched" and "cut at N"
    # must not render identically.
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="V", state="ready")
    for round_ in range(3):
        _seed(backend, kind="brief", role_set="r", target_id=target["id"],
              round_=round_, summary=f"round {round_}")

    assert backend.store.count_communications(kind="brief") == 3

    truncated = comm_tools.search(backend, kind="brief", limit=2)
    assert "Communications (showing 2 of 3)" in truncated

    complete = comm_tools.search(backend, kind="brief", limit=50)
    assert "Communications (3)" in complete
    assert "showing" not in complete


def test_search_advertises_bounded_int_limit_default_50() -> None:
    # comm.search is a bounded surface (default 50, capped at 500): the advertised
    # limit must carry a concrete int default, never None. A None default reaches
    # the store as None (FastMCP fills the advertised default when the caller omits
    # the param) and would imply an unbounded read this surface does not offer.
    limit_param = comm_tools.search.__mcp_metadata__.signature.parameters["limit"]
    assert limit_param.default == 50
    assert limit_param.annotation is int
