"""``comm.*`` MCP tools — brief / report / search / judge_prenode.

Single consolidated MCP surface for the ``communications`` table plus the
Critic per-prenode verdict surface. Replaces three earlier split modules
(``brief_tools``, ``report_tools``, ``communications_tools``) and the bare
namespace-less ``judge_prenode`` tool.

Tool roster:

- ``comm.write_brief`` — orchestrator-side: author a brief row (row identity is
  ``id``; a targeted brief overwrites its open loop-slot row while unpinned and is
  frozen once a subagent has read it — the pin-gate).
- ``comm.write_relay`` — orchestrator-side: append a relay row (session-to-
  session handoff of in-flight work). Append-only.
- ``comm.get_latest_relay`` — orchestrator-side: fetch the most recent relay
  row (full structured payload) on resume.
- ``comm.get_brief`` — subagent-side: fetch the brief by id, stash it as the
  active brief (for downstream ``comm.write_report`` / ``comm.judge_prenode``
  backend-fill), and additionally return the role's operational-state
  subscription bundle (per ``role_metadata.startup_state_subscription``) so
  the subagent gets one round-trip on startup. Replaces the retired
  ``workflow.get_startup_brief`` agent surface.
- ``comm.write_report`` — subagent-side: write a standardized round-report
  tied to the active brief. Role / round / target / brief_id / report_uid
  are backend-filled; the agent supplies summary + checklists + optional
  blocker fields.
- ``comm.get_report`` — fetch a report row by id.
- ``comm.dismiss_report`` — assistant-side: retire a **targetless** blocked or
  incomplete report from the Act-now surfaces, recording the user's decision
  that it needs no further action. A targeted report retires through its
  target's own lifecycle instead.
- ``comm.search`` — generic header-row search across briefs + reports.
- ``comm.judge_prenode`` — Critic per-prenode verdict append (immutable
  ``product_judgments`` row). ``critic_role_set`` filled from the active brief.

**Two-path subagent attribution.** The active-brief binding is durable
shared state on ``agent_sessions.brief_id``;
``BackendService.resolve_active_brief`` resolves it:

- Layer 1 — race-free PreToolUse input injection. On harnesses that expose
  a per-subagent identifier *and* support input modification (Claude Code's
  ``subagent_session_id``, Codex's ``agent_id``), the PreToolUse hook
  injects the id; ``comm.get_brief`` binds the brief under that id and
  ``comm.write_report`` / ``comm.judge_prenode`` resolve it back from that id
  only — no shared-slot fallback, so parallel subagents never collide.
- Sequential path — a strictly-sequential harness without a per-subagent id
  dispatches serially, so the latest binding is the active one and is resolved
  unambiguously by construction.

The resolver stamps ``_attribution_layer ∈ {"1", "legacy"}`` into the
report-row payload so the transcript watcher can verify the
attribution assumptions still hold against the harness transcript and
flag drift if a future harness update breaks them.

``comm.write_brief`` inline validates
``success_criteria`` / ``failure_modes`` shape (each ``failure_modes`` item
``DO NOT …``), the referenced target label, referenced graph labels or ``draft:``
handles, and calculation directory shape. Brief row identity is ``id``: a
targeted brief overwrites its open ``(target_id, revision, round, role_set)`` row
while unpinned and raises once pinned (the pin-gate); a targetless brief is
append-only.

``comm.write_report`` follows the report field-fill contract: callers
supply only the user-facing
envelope (``summary`` / ``success_criteria`` / ``failure_modes`` /
``open_questions`` / ``suggested_diff`` / blocker fields); the backend
dereferences the active brief to fill ``role_set`` / ``target_id`` / ``round``
/ ``brief_id`` / ``report_uid``, assembles ``artifacts`` from PostToolUse
hook records keyed on the subagent session, and derives the ``incomplete``
and ``blocked`` flags from the checklist items. Each ``success_criteria`` /
``failure_modes`` item is ``{text, checked, reason, blocked}``: checked items set
``checked=true``; an unchecked item (``checked=false``) must carry a ``reason``
explaining why it could not faithfully be checked, and may set ``blocked=true``
when it is stuck on its own obstruction. A partial report thus records useful
information rather than being rejected. The derived ``incomplete`` is true when
any item is unchecked; the derived ``blocked`` is caller-set OR any item blocked
OR mechanical round-cap exhaustion. The report must still cover every brief
criterion (the merged-checklist gate), and every assembled artifact must
resolve.

``comm.judge_prenode`` is the per-prenode Critic verdict append. Its doc-spec
signature is exactly ``(label, verdict, suggested_diff, feedback)`` — no
``brief_id``, no ``critic_role_set``. ``critic_role_set`` is filled from the
active brief's ``role_set``.
"""

from __future__ import annotations

import functools
import json
import os
import re
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from .._vocab_literals import CommunicationsKind

from ..common import LITERATURE_NOTE_PATTERN, effective_workflow_flag, review_is_off, utc_now
from ..capabilities.base import inspection_reason
from ..errors import NotFoundError, OpenPhysicsError, UnresolvedRoleSetKey, ValidationError
from ..oscompat.regular_files import UNREADABLE as UNREADABLE_KIND
from ..oscompat.regular_files import ABSENT_ERRNOS, NotRegularFileError, open_regular_file, path_kind
from ..service import _card_ref
from ..store import product_hash
from ..store.communications import ABANDONED_DISPATCH, brief_payload_is_abandoned
from ..store.product_judgments import TARGET_COMPLETION_REF
from ..store.product_judgments import project_relative as _project_relative
from ..vocab import VERDICT
from ._payload_contract import (
    Rule,
    Violation,
    backend_filled_field,
    enforce,
    optional_bool,
    optional_guidance_entries,
    optional_nonempty_string,
    optional_string_list,
    render_rules,
    required_checklist,
    required_nonempty_string,
    required_string_list,
)
from ._error_envelope import envelope_domain_errors, error_envelope
from ._signatures import optional_param, required_param, tool_signature
from .registry import mcp_tool


# --------------------------------------------------------------------------- #
# Brief envelope validation                                                   #
# --------------------------------------------------------------------------- #


def _graph_references_rule() -> Rule:
    """Optional ``graph_references``: each entry resolves to a graph node.

    Needs the backend (passed as the contract ``ctx``) for the FK lookup;
    ``draft:`` handles resolve via the same ``get_node`` path as current labels.
    """

    def check(payload: Mapping[str, Any], backend: Any) -> list[Violation]:
        refs = payload.get("graph_references")
        if refs is None:
            return []
        if not isinstance(refs, list):
            return [
                Violation("graph_references", "'graph_references' must be a list when present.")
            ]
        out: list[Violation] = []
        for index, ref in enumerate(refs):
            if not isinstance(ref, str) or not ref.strip():
                out.append(
                    Violation(
                        "graph_references",
                        f"'graph_references'[{index}] must be a non-empty string.",
                    )
                )
                continue
            try:
                backend.store.get_node(ref)
            except NotFoundError:
                out.append(
                    Violation(
                        "graph_references",
                        f"'graph_references' references unknown graph label or "
                        f"draft handle: {ref!r}.",
                    )
                )
        return out

    return Rule(
        "`graph_references`: optional; each entry must resolve to a current "
        "graph label or `draft:` handle.",
        check,
    )


# The brief payload contract. ``ctx`` is the backend (graph_references needs the
# FK lookup). ``target_id`` is a separate tool argument, FK-checked in the handler.
#
# Working-directory fields are backend-filled (the caller must not supply them).
# When the brief's role-set is a Calculator/Coder author or critic, ``write_brief``
# computes and creates two directories and writes their paths into the payload:
#   - ``shared_directory`` — the mutable, latest-only per-(target, revision) working
#     directory at project root (``calculations/<label-slug>.<rev>/`` for Calculator
#     work, ``code/<label-slug>.<rev>/`` for Coder). Named by the target label but
#     identified by a hidden ``.openphysics-target`` stamp (survives a rename), so the
#     resolver reuses it by stamp, not name. Shared by every author/critic on the
#     target across rounds: the first author populates it, the critic reads it
#     read-only, later-round authors revise it so it holds the current artifacts.
#   - ``record_directory`` — the recipient's own immutable per-round audit record
#     under ``.openphysics/record/{calculations,code}/<hexid>_R<n>[-critic]/``. The
#     report cites this (never the mutable shared dir), so the evidence a verdict
#     rests on survives later-round edits to the shared dir.
# A composed author spanning *both* families (e.g. ``calculator--coder``) instead
# gets a distinct pair per family under family-prefixed keys —
# ``calc_shared_directory`` / ``calc_record_directory`` and ``code_shared_directory``
# / ``code_record_directory`` — so audit-derivation work and product code never
# share a path. The bare keys are present only for a single-family role-set.
# Critic briefs additionally carry ``author_report_id`` (the author's report row,
# so the critic reads it via ``comm.get_report`` without a search — critics hold
# no ``comm.search``). It is backend-filled: ``write_brief`` resolves the loop
# author's latest report on the target and writes the id, so the orchestrator does
# not pass it. Author re-briefs carry the mirror-image ``critic_report_id`` (the
# paired critic's latest report on the current revision), so a round-n+1 author
# reads the feedback it must rework against; a round-1 brief omits it. In a loop
# whose author has no Critic, and while Critic review is off, the author's round
# after its own carries ``prior_report_id`` (that author's own previous report),
# beside the Critic's where one reported. The
# retired ``working_directory`` / ``author_working_directory`` fields are gone:
# the critic re-derives in its own ``record_directory`` against the shared
# directory it reads read-only.
# These records travel on the brief for the engine's read and dispatch checks.
# The remaining backend fields describe the work the recipient is to do.
BRIEF_LIFECYCLE_FIELDS = (
    "abandoned_at", "abandoned_by", "abandon_reason", "read_before_abandonment", "loop_blessing",
)

WRITE_BRIEF_CONTRACT: tuple[Rule, ...] = (
    required_string_list("success_criteria"),
    required_string_list("failure_modes", prefix="DO NOT "),
    Rule(
        "`objective`: optional; frames this dispatch beyond the target's own "
        "plan — omit when the target is self-explanatory.",
        optional_nonempty_string("objective").check,
    ),
    # The brief carries at most one target (``target_id``); its content is
    # injected from the canonical row, not restated by the orchestrator.
    backend_filled_field("deliverables"),
    backend_filled_field("suggested_stages"),
    backend_filled_field("one_off_instructions"),
    backend_filled_field("shared_directory"),
    backend_filled_field("record_directory"),
    backend_filled_field("calc_shared_directory"),
    backend_filled_field("calc_record_directory"),
    backend_filled_field("code_shared_directory"),
    backend_filled_field("code_record_directory"),
    backend_filled_field("write_up_directory"),
    backend_filled_field("author_report_id"),
    backend_filled_field("critic_report_id"),
    backend_filled_field("prior_report_id"),
    # The pinned report checklist (brief ∪ role baseline) is resolved and
    # persisted by the FIRST comm.get_brief; a caller-supplied value would read
    # as already-pinned and skip that merge, neutering the merged-checklist gate
    # (e.g. a copy-pasted brief payload carrying an empty or stale pinned set).
    backend_filled_field("resolved_success_criteria", forbid_null=True),
    backend_filled_field("resolved_failure_modes", forbid_null=True),
    *(backend_filled_field(key, forbid_null=True) for key in BRIEF_LIFECYCLE_FIELDS),
    _graph_references_rule(),
)


# The relay payload contract. A relay carries the outgoing orchestrator
# session's *intent* to its successor — the synthesis and conversational
# context that `workflow.get_status` cannot reconstruct from durable state. It
# deliberately omits target/dispatch state: get_status recomputes that from the
# DB and is always current, where a relayed copy would go stale. Intent-only,
# so no success/failure checklist.
WRITE_RELAY_CONTRACT: tuple[Rule, ...] = (
    required_nonempty_string("summary"),
    optional_string_list(
        "next_actions",
        doc=(
            "`next_actions`: optional; what the user was weighing next — one "
            "entry per item, in the user's words, naming the target or node "
            "label it concerns."
        ),
    ),
    optional_string_list(
        "unresolved_blockers",
        doc=(
            "`unresolved_blockers`: optional; what waits on the user — one "
            "entry per item, naming the target label and the decision."
        ),
    ),
)


# --------------------------------------------------------------------------- #
# Report envelope validation + completion checks                              #
# --------------------------------------------------------------------------- #


def _merged_checklist_rule() -> Rule:
    """Report checklists must cover the merged checklist the brief carries.

    The active brief is the contract ``ctx``. ``comm.get_brief`` resolved the
    merged set — brief criteria ∪ the role's predicate-satisfied baseline — and
    persisted it as ``resolved_success_criteria`` / ``resolved_failure_modes``
    (the failure modes already in ``I DID NOT`` form). The report must cover that
    same set: success by text, failure by stem after the ``DO NOT`` / ``I DID NOT``
    prefix. Reading the persisted resolved set (not recomputing the baseline here)
    guarantees the enforced set is byte-identical to the one the agent was seeded,
    even if staffing/config recomposed between ``get_brief`` and the report. On a
    pre-seed / degraded brief the resolved keys are absent and this falls back to
    the brief's own criteria (legacy behavior). Report items beyond the merged set
    are allowed — coverage, not equality.
    """

    def check(payload: Mapping[str, Any], brief: Any) -> list[Violation]:
        brief_payload = (brief or {}).get("payload") or {}
        out: list[Violation] = []
        expected_success = _criteria_strings(
            brief_payload.get("resolved_success_criteria")
            if brief_payload.get("resolved_success_criteria") is not None
            else brief_payload.get("success_criteria")
        )
        if expected_success:
            present = {
                _normalize_for_match(t)
                for t in _checklist_text_set(payload.get("success_criteria"))
            }
            missing = [
                text
                for text in expected_success
                if _normalize_for_match(text) not in present
            ]
            if missing:
                joined = ", ".join(repr(item) for item in missing)
                out.append(
                    Violation(
                        "success_criteria",
                        f"report success_criteria omits required success_criteria "
                        f"item(s): {joined}. The get_brief report checklist is the "
                        f"merged set (brief + role baseline) — every item must appear "
                        f"as a success_criteria entry, ticked or with a reason."
                    )
                )
        expected_failure = _criteria_strings(
            brief_payload.get("resolved_failure_modes")
            if brief_payload.get("resolved_failure_modes") is not None
            else brief_payload.get("failure_modes")
        )
        if expected_failure:
            present_failure = {
                _normalize_for_match(_failure_stem(t))
                for t in _checklist_text_set(payload.get("failure_modes"))
            }
            missing = [
                t
                for t in expected_failure
                if _normalize_for_match(_failure_stem(t)) not in present_failure
            ]
            if missing:
                joined = ", ".join(repr(item) for item in missing)
                out.append(
                    Violation(
                        "failure_modes",
                        f"report failure_modes omits required failure_modes item(s): "
                        f"{joined}. The get_brief report checklist is the merged set "
                        f"(brief + role baseline) — every item must appear as an "
                        f"\"I DID NOT …\" failure_modes entry, ticked or with a reason."
                    )
                )
        return out

    return Rule(
        "`success_criteria` / `failure_modes` must cover the active brief's "
        "criteria (brief items extend the role checklist; failure modes match on "
        "the stem after the DO NOT / I DID NOT prefix).",
        check,
    )


# The report payload contract. ``ctx`` is the active brief (the coverage rule
# needs it). The active brief itself is a handler precondition, and the
# backend-assembled artifacts are validated separately (not agent input).
#
# The backend-filled roster contains report fields callers do not supply, minus
# `blocked`: `blocked` is both an optional caller input for a
# report-level blocked handoff, and the derived flag that ORs it with any
# per-item `blocked` and the round-cap exhaustion marker — so it stays accepted.
WRITE_REPORT_CONTRACT: tuple[Rule, ...] = (
    required_nonempty_string("summary"),
    required_checklist("success_criteria"),
    required_checklist(
        "failure_modes",
        prefix="I DID NOT ",
        doc=(
            "`failure_modes`: same shape and rules as `success_criteria`. "
            "Each text must start with 'I DID NOT '."
        ),
    ),
    optional_string_list(
        "open_questions",
        doc=(
            "`open_questions`: optional; one question per entry that the "
            "orchestrator or the user must answer before the work can continue."
        ),
    ),
    optional_nonempty_string("suggested_diff"),
    optional_bool(
        "blocked",
        doc=(
            "`blocked`: optional boolean — set it true when a genuine "
            "obstruction stops the work. The backend ORs it with per-item "
            "`blocked` and round-cap exhaustion; mere incompleteness is not "
            "a blocker."
        ),
    ),
    optional_nonempty_string(
        "blocked_on",
        doc=(
            "`blocked_on`: when blocked, the obstruction stated concretely; "
            "a non-empty string."
        ),
    ),
    optional_string_list(
        "what_was_tried",
        doc=(
            "`what_was_tried`: optional; approaches already attempted, one "
            "per entry."
        ),
    ),
    optional_string_list(
        "proposed_recovery_options",
        doc=(
            "`proposed_recovery_options`: optional; concrete ways forward "
            "for the user to pick from, one per entry."
        ),
    ),
    optional_guidance_entries("proposed_guidance_entries"),
    backend_filled_field("role_set", surface="report"),
    backend_filled_field("brief_id", surface="report"),
    backend_filled_field("round", surface="report"),
    backend_filled_field("report_uid", surface="report"),
    backend_filled_field("incomplete", surface="report"),
    backend_filled_field("has_guidance_candidates", surface="report"),
    backend_filled_field("artifacts", surface="report"),
    backend_filled_field(
        "carries_products",
        surface="report",
        why=(
            "Whether a report's file entries are the revision's products "
            "follows from the brief's role set: an author's report carries "
            "them, a critic's does not."
        ),
    ),
    backend_filled_field(
        "git_commit",
        surface="report",
        why=(
            "The backend mints the round's commit itself at round close "
            "(path-scoped `git_commit_paths`, after this report is written), so "
            "no caller can know the SHA."
        ),
    ),
    _merged_checklist_rule(),
)


_ARROW_VARIANTS = ("⟶", "→")  # long right arrow (U+27F6), right arrow (U+2192)
_DASH_VARIANTS = ("—", "–", "--")  # em-dash (U+2014), en-dash (U+2013), double-hyphen

# A trailing ``(Instead: …)`` hint on a failure_mode body. Greedy to the final
# ``)`` at end of text so a hint carrying its own parentheses strips whole.
_INSTEAD_CLAUSE = re.compile(r"\s*\(instead:.*\)\s*$", re.IGNORECASE)


def _normalize_for_match(text: str) -> str:
    """Fold a criterion string to its match key: lowercase, collapse internal
    whitespace, strip trailing punctuation, unify arrow and dash variants.

    Coverage compares on this normalized form so a copied-but-lightly-drifted
    item (a trailing period, a capitalization change, a double space, a unicode
    arrow or em-dash rendered where the source used the ASCII form) still
    satisfies the merged checklist. Markdown/terminal rendering routinely
    rewrites ``->`` to ``→`` and ``--`` to an en/em-dash, so a hand-copied item
    drifts on those glyphs alone. Every arrow glyph folds to ``->`` and every
    dash glyph (em-dash U+2014, en-dash U+2013, ``--``) folds to a single ``-``,
    so ``->`` / ``→`` match and ``-`` / ``--`` / ``—`` / ``–`` match. Arrows fold
    first, so the ``-`` inside the ``->`` token survives the dash fold.
    Deterministic and exact-on-normalized-form — not fuzzy; a genuinely different
    criterion still fails. An agent that copies the seeded skeleton verbatim
    passes regardless; this only rescues hand-typed near-copies."""
    for arrow in _ARROW_VARIANTS:
        text = text.replace(arrow, "->")
    for dash in _DASH_VARIANTS:
        text = text.replace(dash, "-")
    return " ".join(text.strip().lower().split()).rstrip(".,;:!? ")


def _failure_stem(text: str) -> str:
    """Stem of a failure_mode item: the text after its convention prefix, with
    a trailing ``(Instead: …)`` clause dropped.

    Brief items read ``DO NOT X``; report items read ``I DID NOT X``. Both
    reduce to the stem ``X`` so brief→report coverage compares like with like.
    Whitespace-normalized; case-insensitive prefix.

    A ``failure_mode`` body may close with an ``(Instead: …)`` hint. The hint is
    guidance for the agent doing the work, not part of the assertion it attests
    to, so it is stripped from the stem: the attested claim is the negation. The
    match is greedy to the closing parenthesis at end of text, so a hint that
    itself contains parentheses strips whole; the end anchor keeps it to one
    trailing parenthetical. Both comparison sides ride this helper, so the strip
    applies to the resolution-time dedupe and the write-time coverage check
    alike.
    """
    stripped = text.strip()
    for prefix in ("I DID NOT ", "DO NOT "):
        if stripped[: len(prefix)].upper() == prefix:
            stripped = stripped[len(prefix):].strip()
            break
    return _INSTEAD_CLAUSE.sub("", stripped).strip()


def _resolve_report_checklists(
    backend: Any, brief: Mapping[str, Any]
) -> tuple[list[str], list[str]]:
    """Merged report checklist for a brief: brief criteria ∪ role baseline.

    Success criteria are the brief's own strings then the predicate-satisfied
    role-baseline strings, order-stable, deduped. Failure modes merge the same
    way but dedupe on the stem's match key (a brief ``DO NOT X`` and a baseline
    ``DO NOT X`` are one item, as are two stems coverage cannot tell apart) and
    are emitted in report-ready ``I DID NOT X`` form so the agent copies them
    verbatim and the coverage rule enforces the identical set.

    On a degraded baseline resolution (no manifest / unresolvable role-set) the
    baseline contribution is empty — the merge falls back to brief-only.
    """
    payload = brief.get("payload") or {}
    baseline = None
    role_set = brief.get("role_set")
    resolver = getattr(backend, "resolved_baseline_checklists", None)
    if callable(resolver) and isinstance(role_set, str) and role_set:
        # Degraded resolution (no manifest / unresolvable key) returns None; the
        # merge then falls back to brief-only rather than blanking the checklist.
        baseline = resolver(role_set)
    baseline = baseline or {"success_criteria": [], "failure_modes": []}

    success: list[str] = []
    seen_success: set[str] = set()
    for text in _criteria_strings(payload.get("success_criteria")) + list(
        baseline.get("success_criteria") or []
    ):
        text = text.strip()
        if text and text not in seen_success:
            seen_success.add(text)
            success.append(text)

    failure: list[str] = []
    seen_stem: set[str] = set()
    for text in _criteria_strings(payload.get("failure_modes")) + list(
        baseline.get("failure_modes") or []
    ):
        stem = _failure_stem(text)
        # Dedupe on the same key coverage compares on, so the seeded set cannot
        # hold two entries one report item satisfies at once. The first-seen
        # stem is what the agent copies; the later duplicate contributes only
        # its absence.
        key = _normalize_for_match(stem)
        if stem and key not in seen_stem:
            seen_stem.add(key)
            failure.append(f"I DID NOT {stem}")
    return success, failure


def _criteria_strings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        if isinstance(item, str):
            text = item.strip()
            if text:
                out.append(text)
    return out


def _checklist_text_set(value: Any) -> set[str]:
    if not isinstance(value, list):
        return set()
    texts: set[str] = set()
    for item in value:
        if isinstance(item, Mapping):
            text = item.get("text")
            if isinstance(text, str):
                texts.add(text.strip())
    return texts


def _unreadable_drop(
    index: int, ref: str, path: Path, error: OSError | None
) -> dict[str, Any]:
    """The drop of a recorded file the process cannot read or reach, its note
    giving the system's reason without the path."""
    reason = (error.strerror or str(error)) if error is not None else "unknown"
    return {
        "index": index,
        "ref": ref,
        "path": str(path),
        "reason": "unreadable",
        # The note of a recorded file that cannot be read.
        "note": (
            f"artifacts[{index}] dropped: {ref!r} was recorded by the file-write "
            f"hook but cannot be read ({reason}); the report lists only files "
            "that can be read when it is written."
        ),
    }


def _unlisted_file_drop(index: int, ref: str, path: Path, *, exists: bool) -> dict[str, Any]:
    if exists:
        note = f"artifacts[{index}] dropped: {ref!r} is not a regular file."
    else:
        note = (
            f"artifacts[{index}] dropped: {ref!r} was recorded by the "
            "file-write hook but is no longer on disk; the report lists "
            "only files present when it is written."
        )
    return {
        "index": index,
        "ref": ref,
        "path": str(path),
        "reason": "not_regular" if exists else "absent",
        "note": note,
    }


def _validate_artifacts_resolve(
    artifacts: list[Mapping[str, str]], backend: Any
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    """Check 4: every backend-assembled artifact entry resolves.

    Artifacts arrive as typed records ``{"kind": <file|prenode|judgment>,
    "ref": <ref>}`` aggregated from MCP-tool calls (``graph.store_prenode``,
    ``comm.judge_prenode``) and the PostToolUse hook's records of the harness's
    file tool (``Write`` / ``Edit`` / ``NotebookEdit`` on Claude Code,
    ``apply_patch`` on Codex, ``write`` / ``edit`` / ``apply_patch`` /
    ``patch`` on OpenCode). Empty list is acceptable — the contract requires
    every entry to resolve, not that there be at least one entry.

    A ``kind: file`` entry whose path has since vanished is dropped from the
    normalized list rather than refused: the list is assembled from
    observations the caller cannot edit, so a path that no longer resolves is a
    stale observation and the record is what is on disk. A file the process
    cannot read or reach is dropped the same way (:func:`path_kind` draws the
    line between nothing there and a path that cannot be inspected), its note
    giving the system's reason. A file is listed
    once, by the first entry naming its project-relative ref, however many
    records name it, and a dropped file is dropped once, by the first entry
    naming its path. Returns ``(normalized entries, drops)``, each drop
    carrying the agent-facing ``note``, plus the ``index``, ``ref``, resolved
    ``path`` and ``reason`` (``absent``, ``not_regular``, ``outside_project``, ``unreadable``)
    the caller logs.
    """

    project_root = backend.paths.root
    normalised: list[dict[str, str]] = []
    drops: list[dict[str, Any]] = []
    listed_files: set[str] = set()
    dropped_paths: set[str] = set()
    for index, raw in enumerate(artifacts, 1):
        if not isinstance(raw, Mapping):
            raise ValidationError(
                f"report payload artifacts[{index}] must be a "
                f"{{kind, ref}} object; got {type(raw).__name__}."
            )
        kind = raw.get("kind")
        ref = raw.get("ref")
        if not isinstance(kind, str) or not kind.strip():
            raise ValidationError(
                f"report payload artifacts[{index}] missing 'kind'."
            )
        if not isinstance(ref, str) or not ref.strip():
            raise ValidationError(
                f"report payload artifacts[{index}] missing 'ref'."
            )
        kind = kind.strip()
        ref = ref.strip()
        if kind == "file":
            path = Path(ref)
            if not path.is_absolute():
                path = project_root / path
            # A path already dropped is not noted again.
            if str(path) in dropped_paths:
                continue
            found = path_kind(path)
            if found.kind == UNREADABLE_KIND:
                dropped_paths.add(str(path))
                drops.append(_unreadable_drop(index, ref, path, found.error))
                continue
            if not found.is_file:
                dropped_paths.add(str(path))
                drops.append(_unlisted_file_drop(index, ref, path, exists=found.exists))
                continue
            # The stored ref is project-relative posix. A hook records whatever
            # the harness passed — absolute for Claude Code's Write and Edit —
            # and the completion gate addresses products by their relative path,
            # so the relativisation happens here, once, where the root is known.
            # Both sides resolve: a symlinked project root would otherwise make
            # every relativisation raise.
            relative = _project_relative(project_root, str(path))
            if relative is None:
                dropped_paths.add(str(path))
                drops.append({
                    "index": index,
                    "ref": ref,
                    "path": str(path),
                    "reason": "outside_project",
                    "note": (
                        f"artifacts[{index}] dropped: {ref!r} resolves outside the "
                        "project root; the report lists only what the project holds."
                    ),
                })
                continue
            # A file written several times is one file of the report.
            if relative in listed_files:
                continue
            try:
                digest = product_hash.checked_file_hash(path)
            except OSError as exc:
                # One the process cannot read is dropped as a vanished one is.
                dropped_paths.add(str(path))
                drops.append(_unreadable_drop(index, ref, path, exc))
                continue
            if digest == product_hash.DELETED:
                # The entry changed after the stat. A hash sentinel is not
                # an artifact digest.
                dropped_paths.add(str(path))
                drops.append(_unlisted_file_drop(
                    index, ref, path, exists=path_kind(path, follow_symlinks=False).exists,
                ))
                continue
            listed_files.add(relative)
            ref = relative
            normalised.append({"kind": kind, "ref": ref, "hash": digest})
            continue
        elif kind == "prenode":
            try:
                backend.store.get_node(ref)
            except Exception as exc:
                raise ValidationError(
                    f"report payload artifacts[{index}] prenode label does not "
                    f"resolve in the graph: {ref!r} ({exc})."
                ) from exc
        elif kind == "judgment":
            row = _judgment_row(backend, ref)
            if row is None:
                raise ValidationError(
                    f"report payload artifacts[{index}] judgment id does not "
                    f"resolve in product_judgments: {ref!r}."
                )
        else:
            raise ValidationError(
                f"report payload artifacts[{index}] has unsupported kind "
                f"{kind!r}; expected file / prenode / judgment."
            )
        normalised.append({"kind": kind, "ref": ref})
    return normalised, drops


# The brief payload keys naming a directory the dispatch writes its products
# into. The record directories are cited evidence, not products, and are handled
# by `_scan_record_dir_artifacts`; the Digester has no directory at all.
_PRODUCT_DIR_KEYS: tuple[str, ...] = (
    "shared_directory",
    "calc_shared_directory",
    "code_shared_directory",
    "write_up_directory",
)


def _brief_boundary_seconds(brief: Mapping[str, Any]) -> float | None:
    """The brief's ``created_at`` as epoch seconds, or ``None`` when unreadable."""
    from datetime import datetime, timezone

    created_at = brief.get("created_at")
    if not isinstance(created_at, str) or not created_at:
        return None
    try:
        moment = datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return moment.replace(tzinfo=timezone.utc).timestamp()


def _report_carries_products(backend: Any, brief: Mapping[str, Any]) -> bool:
    """Whether this dispatch's report carries the revision's file products.

    True for an author's report, whose ``kind: file`` entries under judged
    locations are the revision's file products and whose directory is scanned;
    false for a critic's, which runs no scan and whose file entries, if any, are
    audit only. Critics do not write files: the brief carries the directory so
    the critic can read the author's work.

    An unresolvable role-set key reads as an author's — the safe direction, and
    what every report did before the flag existed.
    """
    role_set = brief.get("role_set")
    if not isinstance(role_set, str) or not role_set:
        return True
    try:
        return not backend._role_set_is_critic(role_set)
    except UnresolvedRoleSetKey:
        return True


def _report_covers_notes(backend: Any, brief: Mapping[str, Any]) -> bool:
    """Whether this report's scan covers the Digester's notes, and indexes them.

    True for an author's report whose brief's role set holds the ``digester``
    role while ``digester.notes_enabled`` is on. A role-set key that does not
    resolve covers none. The write hook indexes a note the harness's file tool
    wrote; a note that reached its folder any other way reaches the report, and
    its ``paper_notes`` row, through the scan and the index this answer gates.
    """
    if not _report_carries_products(backend, brief):
        return False
    role_set = brief.get("role_set")
    if not isinstance(role_set, str) or not role_set:
        return False
    try:
        roles = backend._roles_for_role_set_key(role_set)
    except UnresolvedRoleSetKey:
        return False
    if "digester" not in roles:
        return False
    config = backend.store.load_config()
    digester = config.get("digester") if isinstance(config, Mapping) else None
    return isinstance(digester, Mapping) and bool(digester.get("notes_enabled"))


def _catalogued_note_folders(backend: Any) -> dict[str, int]:
    """``{papers.folder: paper_id}`` over the catalogue: the folders a note can
    sit in and the paper its row names."""
    return backend.store.paper_ids_by_folder()


def _note_files(root: Path, folders: Mapping[str, int]) -> list[Path]:
    """The files ``literature/<folder>/<note>.md`` of the given folders, one level
    deep, each named by that path once resolved.

    An entry's name is tested against the note's shape before anything else is
    asked of it, so a paper folder's other files cost no system call. A folder
    that is a link is not listed; a file that is a link, or that resolves to
    another path, is passed over. A folder that cannot be listed and an entry
    that cannot be examined are passed over too.
    """
    found: list[Path] = []
    for folder in sorted(folders):
        directory = root / "literature" / folder
        try:
            if os.path.islink(directory) or not os.path.isdir(directory):
                continue
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in names:
            ref = f"literature/{folder}/{name}"
            if LITERATURE_NOTE_PATTERN.match(ref) is None:
                continue
            path = directory / name
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            if _project_relative(root, str(path)) == ref:
                found.append(path)
    return found


def _index_unrecorded_notes(
    backend: Any,
    brief: Mapping[str, Any],
    artifacts: Sequence[Mapping[str, Any]],
    *,
    note_folders: Mapping[str, int],
) -> None:
    """Give each note among the report's ``kind: file`` artifacts that has no
    ``paper_notes`` row written since the brief's creation one, with author role
    ``digester`` and the brief's target.

    The write hook indexes a note the harness's file tool wrote; this indexes
    one that reached its folder any other way. The test of an existing row is
    by path and instant, so a note the hook indexed gains none, a report written
    again adds none, and a note rewritten in a later round gets that round's.

    Each note is indexed on its own: a note that cannot be is logged with its
    path and passed over, and the notes after it are indexed. Nothing raised
    here reaches the caller.
    """
    since = brief.get("created_at")
    if _brief_boundary_seconds(brief) is None or not isinstance(since, str):
        return
    target_id = brief.get("target_id")
    for entry in artifacts:
        if entry.get("kind") != "file":
            continue
        ref = str(entry.get("ref") or "")
        match = LITERATURE_NOTE_PATTERN.match(ref)
        if match is None:
            continue
        paper_id = note_folders.get(match.group(1))
        if paper_id is None:
            continue
        try:
            if backend.store.paper_note_recorded_since(file_path=ref, since=since):
                continue
            backend.store.insert_paper_note(
                paper_id=paper_id,
                author_role="digester",
                file_path=ref,
                target_id=str(target_id) if target_id else None,
            )
        except Exception as exc:
            backend.logger.warning(
                "comm",
                "paper_note_index_failed",
                "The report's notes could not all be indexed in paper_notes.",
                context={
                    "role_set": brief.get("role_set"),
                    "brief_id": brief.get("id"),
                    "file_path": ref,
                    "exception_type": type(exc).__name__,
                    "exception": str(exc),
                },
            )


def _peer_file_records(
    backend: Any, root: Path, brief: Mapping[str, Any]
) -> dict[str, str]:
    """``{project-relative ref: session}`` over the ``file`` records of the
    dispatches at work on other briefs, the first session recording a ref
    naming it.

    Each spelling the records hold is made project-relative once, against the
    root resolved once: a binding whose end never arrived keeps every record
    its file tool made, many of them of the same file.
    """
    spellings: dict[str, str] = {}
    for row in backend.store.file_records_at_work_on_other_briefs(
        brief_id=brief.get("id")
    ):
        spellings.setdefault(str(row.get("ref") or ""), str(row.get("session_id")))
    resolved_root = Path(os.path.realpath(root))
    peers: dict[str, str] = {}
    for ref, session in spellings.items():
        relative = _relative_to_resolved_root(resolved_root, ref)
        if relative is not None:
            peers.setdefault(relative, session)
    return peers


def _relative_to_resolved_root(resolved_root: Path, ref: str) -> str | None:
    """:func:`~openphysics.store.product_judgments.project_relative` against a
    root already resolved."""
    path = Path(ref)
    if not path.is_absolute():
        path = resolved_root / path
    try:
        relative = Path(os.path.realpath(path)).relative_to(resolved_root).as_posix()
        relative.encode("utf-8")
    except (ValueError, OSError):
        return None
    return relative


def _scan_dispatch_files(
    brief: Mapping[str, Any],
    backend: Any,
    *,
    recorded: set[str],
    note_folders: Mapping[str, int] | None = None,
    passed_over: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    """Every file under the dispatch's own directories that no hook recorded,
    and, given ``note_folders``, every note under those paper folders that no
    hook recorded.

    The hook sees its own tool calls and nothing else, so a file landed by
    ``cp``, a redirect or a CAS export would never reach the report — and the
    report is the durable record the completion gate reads its file products
    from. The rule is general and costs a Coder or Calculator nothing. The
    Digester has no directory of its own: for a report that covers notes
    (:func:`_report_covers_notes`) the scan reads the notes
    ``literature/<folder>/<note>.md`` of the catalogued papers instead.

    Membership is mtime at or after the brief's ``created_at``, which is what
    makes it this dispatch's work rather than the project's. Under the
    project-wide ``write_up_directory``, and among the notes, where every loop
    writes, a file is skipped that another target's author reports already list
    as a product, or that a ``file`` record of a dispatch at work on another
    brief names (one that has not reported, read once and only where such a
    place holds a candidate): two loops do not cross-attribute a file the
    other's file tool wrote, nor one the other has reported. A file no tool
    recorded that a concurrent loop is still writing is attributed to whichever
    loop reports first. Each file skipped for a peer's record is appended to
    ``passed_over`` as ``{"ref", "session_id"}`` when the caller hands one.
    Where the brief's ``created_at`` cannot be read, the dispatch's own
    directories are listed with no mtime test and the notes are not listed.

    A file the process cannot examine or read is passed over: it cannot be
    hashed or judged, so it is no product of the report.

    What it misses: a file landed with its mtime preserved (``cp -p``,
    ``rsync -a``, ``tar -x``) is older than the brief and unrecorded, so it is
    not a product until a hook or a later touch records it. And a human's edit to
    a section or a note during the dispatch is attributed to that dispatch. Both
    are the safe direction.
    """
    payload = brief.get("payload") or {}
    root = backend.paths.root
    boundary = _brief_boundary_seconds(brief)
    target_id = brief.get("target_id")
    found: list[dict[str, str]] = []
    # The hook's refs arrive in whatever spelling the harness passed — absolute
    # for Claude Code's Write and Edit — so they are compared in the one form
    # every product is addressed by.
    seen: set[str] = {
        relative
        for ref in recorded
        if (relative := _project_relative(root, ref)) is not None
    }
    # Each candidate carries whether it sits where every loop writes, the place
    # another target's claim is honoured.
    candidates: list[tuple[Path, bool]] = []
    for key in _PRODUCT_DIR_KEYS:
        rel = payload.get(key)
        if not rel:
            continue
        directory = root / str(rel)
        # A directory that cannot be inspected (a parent that may not be
        # searched) is passed over like an absent one: nothing under it can be
        # hashed or judged.
        if not path_kind(directory).is_dir:
            continue
        candidates.extend(
            (path, key == "write_up_directory")
            for path in sorted(directory.rglob("*"))
            if path.name != _TARGET_STAMP_NAME
        )
    # A brief whose creation time cannot be read bounds nothing, and the index
    # gives no note a row under it: the notes are not scanned.
    if note_folders and boundary is not None:
        candidates.extend((path, True) for path in _note_files(root, note_folders))
    peers: dict[str, str] | None = None
    for path, shared in candidates:
        if os.path.islink(path) or not os.path.isfile(path):
            continue
        ref = _project_relative(root, str(path))
        if ref is None:
            continue
        if ref in seen:
            continue
        try:
            if boundary is not None and path.stat().st_mtime < boundary:
                continue
        except OSError:
            continue
        # A file the process cannot read cannot be hashed or judged.
        if not os.access(path, os.R_OK):
            continue
        if shared and backend.store.file_ref_claimed_elsewhere(
            ref=ref, target_id=str(target_id) if target_id else None
        ):
            continue
        if shared:
            if peers is None:
                peers = _peer_file_records(backend, root, brief)
            peer = peers.get(ref)
            if peer is not None:
                if passed_over is not None:
                    passed_over.append({"ref": ref, "session_id": peer})
                continue
        seen.add(ref)
        found.append({"kind": "file", "ref": ref})
    return found


# The brief payload keys naming a per-round record directory: the bare key for a
# single-family Calculator/Coder dispatch, the family-prefixed keys for a composed
# dual-family author/critic. Only these dirs are the cited audit trail.
_RECORD_DIR_KEYS: tuple[str, ...] = (
    "record_directory",
    "calc_record_directory",
    "code_record_directory",
)


def _count_record_files(record_dir: Path) -> tuple[int, list[tuple[Path, OSError]]]:
    """``(files counted, paths and errors for entries passed over)`` under a
    record directory, walked by :func:`os.scandir`: every regular file, links
    passed over. A subdirectory that cannot be listed, or an entry that cannot
    be told apart, is a part that could not be inspected."""
    count = 0
    unseen: list[tuple[Path, OSError]] = []
    stack = [record_dir]
    while stack:
        directory = stack.pop()
        try:
            with os.scandir(directory) as listing:
                entries = list(listing)
        except OSError as exc:
            unseen.append((directory, exc))
            continue
        for entry in entries:
            path = Path(entry.path)
            found = path_kind(path, follow_symlinks=False)
            if found.error is not None:
                unseen.append((path, found.error))
            elif found.is_dir:
                stack.append(path)
            elif found.is_file:
                count += 1
    return count, unseen


def _scan_record_dir_artifacts(
    brief: Mapping[str, Any],
    backend: Any,
) -> tuple[list[dict[str, Any]], list[str], list[tuple[str, OSError]]]:
    """Record the dispatch's record directories in the artifact list.

    Reports cite the immutable per-round ``record_directory``, and the citation
    is the directory: one entry naming it and how many files it holds. The
    directory is the audit trail's unit — it is immutable and complete by
    construction — so enumerating its files put one entry per file in the report
    payload for no read that wants them, and a report's size tracked how much
    the round happened to write (936 entries, 128 KB of a 149 KB row, in the
    observed case).

    Artifacts the agent recorded deliberately — the PostToolUse hook's records
    of the harness's file tool, ``record_session_artifact`` entries — keep their
    own entries; this scan is the directory's own line, which is also what makes
    it whole: the hook sees only its own tool calls, so files landed by ``cp``, a
    redirect, or a CAS export are counted here and nowhere else.

    Returns ``(record_dir_artifacts, empty_record_dirs, inspection_errors)``: one
    ``{"kind": "record_dir", "ref": ..., "file_count": N}`` per populated record
    dir, and the project-relative paths of any record dir holding no files —
    whether it exists but is empty or is absent on disk (a backend fault,
    surfaced as a degenerate empty case). A record dir that cannot be wholly
    inspected — its root, or a part under it (:func:`_count_record_files`) —
    is cited with the files counted where there are any, and is never called
    empty: its count is not taken as none. ``empty_record_dirs`` drives the
    record-bearing-dispatch warning. A brief with no record-dir key (a
    non-Calculator/Coder role) yields three empty lists.

    ``record_dir`` is a report-payload kind: it names a directory rather than one
    written artifact, so nothing writes it to ``session_artifact_records``, whose
    ``artifact_kind`` stays file / prenode / judgment.
    """
    payload = brief.get("payload") or {}
    root = Path(os.path.realpath(backend.paths.root))
    artifacts: list[dict[str, Any]] = []
    empty_dirs: list[str] = []
    inspection_errors: list[tuple[str, OSError]] = []
    for key in _RECORD_DIR_KEYS:
        rel = payload.get(key)
        if not rel:
            continue
        record_dir = Path(os.path.realpath(root / rel))
        found = path_kind(record_dir)
        if found.error is not None:
            # A directory that cannot be inspected is not one that holds no
            # files: it is neither counted nor called empty.
            inspection_errors.append((rel, found.error))
            continue
        if not found.is_dir:
            # Backend-created before dispatch, so a missing dir is a degenerate
            # "no files" case (out-of-band deletion / backend fault), not a clean
            # skip — surface it exactly as loudly as an exists-but-empty dir.
            empty_dirs.append(rel)
            continue
        file_count, unseen = _count_record_files(record_dir)
        inspection_errors.extend(
            ((Path(rel) / path.relative_to(record_dir)).as_posix(), error)
            for path, error in unseen
        )
        if not file_count:
            if not unseen:
                empty_dirs.append(rel)
            continue
        artifacts.append(
            {
                "kind": "record_dir",
                "ref": record_dir.relative_to(root).as_posix(),
                "file_count": file_count,
            }
        )
    return artifacts, empty_dirs, inspection_errors


def _judgment_row(backend: Any, judgment_id: str) -> Any:
    # A judgment artifact may be a Critic's prenode verdict or a Reviewer's
    # node verdict (graph.judge_node); both record with kind="judgment".
    with backend.store._connect() as conn:
        row = conn.execute(
            "SELECT judgment_id FROM product_judgments WHERE judgment_id = ?",
            (judgment_id,),
        ).fetchone()
        if row is not None:
            return row
        return conn.execute(
            "SELECT judgment_id FROM node_review_judgments WHERE judgment_id = ?",
            (judgment_id,),
        ).fetchone()


# --------------------------------------------------------------------------- #
# Two-path active-brief resolver (Layer 1 → legacy)                           #
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class _ResolvedBrief:
    brief: Mapping[str, Any]
    # The session id the binding is keyed on: the harness-injected subagent id
    # (Layer 1) or the synthesized per-dispatch ``seq:<uuid>`` id (sequential).
    # The per-dispatch artifact-bucket key — never a shared slot.
    binding_session_id: str | None
    attribution_layer: Literal["1", "legacy"]

    @property
    def stamp_session_id(self) -> str | None:
        """The id stamped on the report row for the transcript watcher: the
        harness-injected id only. The sequential path's ``seq:`` binding id is
        an artifact-bucket key, not a transcript-correlatable subagent id — the
        watcher correlates that path by ``brief_id``."""
        return self.binding_session_id if self.attribution_layer == "1" else None


def _resolve_active_brief(
    backend: Any, subagent_session_id: str | None, tool_id: str
) -> _ResolvedBrief:
    resolved = backend.resolve_active_brief(subagent_session_id)
    if resolved is None:
        raise ValidationError(
            f"{tool_id} requires an active brief; the subagent must call "
            f"comm.get_brief(brief_id) before issuing this tool."
        )
    brief, binding_session_id, layer = resolved
    if brief_payload_is_abandoned(brief.get("payload")):
        raise ValidationError(ABANDONED_DISPATCH)
    return _ResolvedBrief(
        brief=dict(brief),
        binding_session_id=binding_session_id,
        attribution_layer=layer,
    )


def _stamp_attribution_metadata(
    payload: dict[str, Any], resolved: _ResolvedBrief
) -> None:
    payload["_attribution_layer"] = resolved.attribution_layer
    # Stamp the resolved subagent id so the transcript watcher can
    # cross-check Layer-1 attribution against transcript-observed firing
    # subagents. ``stamp_session_id`` is None on the legacy-slot path; the
    # watcher uses brief_id for that case.
    if resolved.stamp_session_id is not None:
        payload["_subagent_session_id"] = resolved.stamp_session_id


# Working-directory roots by author family. A role-set drawing on Calculator
# work gets the ``calculations`` root; one drawing on Coder work gets ``code``.
# A role-set in neither family (Writer, Scout, ...) gets no working directory.
_CALC_FAMILY = frozenset({"calculator", "calculator-critic"})
_CODE_FAMILY = frozenset({"coder", "coder-critic"})
# Roles that work in the project-wide `write-up/` directory: the Writer drafts
# sections there, the Editor assembles them, the Writer-Critic reads a draft for
# review. Not a "family" in the calc/code sense — there is no second family to be
# dual against, no `<label-slug>.<rev>` subdirectory, and no per-round record
# counterpart; see `_write_up_dir_for`.
_WRITE_UP_ROLES = frozenset({"writer", "writer-critic", "editor"})

# Per-state next move for a brief naming a non-dispatchable target. The brief row
# is durable either way; what differs is who unblocks it. Phrased by role, not by
# thread, so it reads correctly in split-AO and joint-AO alike — both mains hold
# the same lifecycle tools. Every remedy here is the user's decision, and a
# main's under the effective `workflow.auto_target`.
_NOT_DISPATCHABLE_NEXT = {
    # The note of comm.write_brief for a draft target.
    "draft": (
        "A draft target is readied before it is dispatched. Under the effective "
        "workflow.auto_target you ready it (target.transition, draft → ready); "
        "otherwise the user accepts it: escalate rather than dispatching."
    ),
    # The note of comm.write_brief for a blocked target.
    "blocked": (
        "The user resolves the blocker and resumes (dashboard Resume — same "
        "revision, the loop continues), edits the target when the plan itself "
        "changed (a bumping edit re-readies it on a fresh revision), or accepts "
        "it as blocked. Surface the options; the user commits, or under the "
        "effective workflow.auto_target you do."
    ),
    # The note of comm.write_brief for a completed target.
    "completed": (
        "The user resumes it (dashboard Resume — same revision, e.g. a review "
        "pass or another round) or edits it when the plan changes (a bumping "
        "edit re-readies it on a fresh revision). Under the effective "
        "workflow.auto_target both are yours."
    ),
}

# The dispatch-point guard for a brief naming a target outside the user's active
# set. Fires here rather than as a standing status instruction: the moment that
# matters is the one where a lifecycle-driving brief is written, and the set the
# question is about (`active`) is the user's own sanction of what may be worked.
# The brief is durable and the lifecycle advances regardless — `active` scopes
# what the Orchestrator is shown and queues, it does not gate dispatch — so this
# is a warning, not a refusal.
_INACTIVE_TARGET_NOTE = (
    "target is not in the user's active set — the user has not sanctioned "
    "dispatch here. The brief is written and the lifecycle advances; before "
    "driving this loop further, confirm with the user or ask them to activate "
    "the target on the targets board."
)


# The tool-shaped tokens a brief's authored text can name: a dotted OpenPhysics
# tool id, or the flattened `mcp__openphysics__<tool>` alias Claude Code and
# Codex surface (`providers/_attribution._wire_name`). Whole tokens, then a
# registry lookup — a substring scan would find `graph.get_node` inside
# `graph.get_nodes`.
_TOOL_MENTION_RE = re.compile(
    r"mcp__openphysics__[A-Za-z0-9_]+|openphysics_[A-Za-z0-9_]+"
    r"|[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+"
)

#: The tool the open-prenode worklist routes its reader to (the oversize form
#: sends the judgment bodies there), so holding it is what makes the block
#: readable to the role-set it is served to.
_WORKLIST_READ_TOOL = "graph.get_prenode"


@functools.lru_cache(maxsize=1)
def _tool_mention_index() -> dict[str, str]:
    """Every registered tool id, keyed by each spelling a brief can name it by.

    Three spellings: the canonical dotted id and the two flattened wire forms —
    ``mcp__openphysics__<tool>`` (Claude Code, Codex) and
    ``openphysics_<tool>`` (OpenCode). All map back to the dotted id, which is
    what the warning names — the grant is a set of dotted ids, and an agent
    that wrote a flattened alias still means that tool. One entry per renderer
    in ``providers/_attribution.py``, so a harness added there extends this
    index by construction. The registry is static per process.
    """
    from ..providers._attribution import _opencode_wire_name, _wire_name
    from .server import build_registry

    index: dict[str, str] = {}
    for tool_id in build_registry():
        index[tool_id] = tool_id
        index[_wire_name(tool_id)] = tool_id
        index[_opencode_wire_name(tool_id)] = tool_id
    return index


def _authored_strings(value: Any) -> list[str]:
    """Every string reachable in a caller-supplied payload, at any depth."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [s for item in value.values() for s in _authored_strings(item)]
    if isinstance(value, (list, tuple)):
        return [s for item in value for s in _authored_strings(item)]
    return []


def _out_of_grant_tool_warning(
    backend: Any, *, role_set: str, payload: Mapping[str, Any]
) -> str | None:
    """Warn when the brief's own authored text names a tool its reader lacks.

    A brief is read by exactly one dispatched role-set, so a tool it names is
    usually an instruction that role-set must be able to follow. **Advisory by
    design, and deliberately so**: it never blocks, because the orchestrator may
    have meant the tool and mis-picked the role-set, or meant the role-set and
    mis-picked the tool, and only the orchestrator knows which.

    The match is a lexical one over the payload's text, so it reads mentions the
    author did not intend as calls — a tool id inside a code fence, a
    hyphenated-adjective use (``graph.get_nodes-style``), and a *negated*
    instruction, which matters most: ``failure_modes`` items are required to be
    phrased ``DO NOT …``, so telling a role not to reach for a tool it does not
    hold warns all the same. Each such warning is noise on a correct brief, and
    the cost of that noise is bounded by never blocking; distinguishing them
    would need to read the sentence around the mention, which is not a thing a
    write-path check should be doing.

    Scanned over the **caller-supplied** payload, before the target's own
    content is merged onto it: a multi-stage target's plan legitimately names
    tools belonging to other stages' role-sets, and the payload contract already
    rejects a caller value for those fields. An unresolvable role-set key warns
    nothing — no grant knowledge, no noise.
    """
    grant = backend.role_set_tool_grant(role_set)
    if grant is None:
        return None
    index = _tool_mention_index()
    named: list[str] = []
    for text in _authored_strings(payload):
        for mention in _TOOL_MENTION_RE.findall(text):
            tool_id = index.get(mention)
            if tool_id is None or tool_id in grant or tool_id in named:
                continue
            named.append(tool_id)
    if not named:
        return None
    tool_ids = ", ".join(f"`{tool_id}`" for tool_id in sorted(named))
    return (
        f"this brief names {tool_ids} — not in role_set '{role_set}'s tool "
        f"grant. The brief is written unchanged, but reconsider assigning this "
        f"task to this role_set."
    )


#: A whole token of the label alphabet in a brief's authored text. Stable
#: labels are upper-case letters, digits and underscores; matching the maximal
#: run of the wider alphabet keeps a label inside a longer token, or in
#: another case, from counting.
_LABEL_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_DRAFT_PREFIX = "draft:"


def _is_handle_or_path_token(text: str, start: int, end: int) -> bool:
    """Whether the token at ``text[start:end]`` is part of a handle or a path.

    A token after ``draft:`` is a prenode's handle. A token beside a ``/``, or
    after a ``.``, is a path segment; a ``.`` after the token makes it part of
    a file name only where a further token follows it, since a full stop that
    ends a sentence on a label still names the node.
    """
    if text[max(0, start - len(_DRAFT_PREFIX)):start].lower() == _DRAFT_PREFIX:
        return True
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    if before in {"/", "."} or after == "/":
        return True
    return (
        after == "."
        and end + 1 < len(text)
        and _LABEL_TOKEN_RE.fullmatch(text[end + 1]) is not None
    )


def _curator_repair_warning(
    backend: Any, *, role_set: str, payload: Mapping[str, Any]
) -> str | None:
    """Warn when a Curator's brief names flagged verified nodes no setting opens.

    With ``workflow.flag_repair_mode`` (read as stored, outside the
    ``full_auto`` umbrella) and the effective ``workflow.auto_node_edits`` both
    off, the store refuses an agent's edit of a verified node, so a Curator sent
    to repair one meets the refusal at its first write. The nodes a brief names
    are its ``graph_references``, each resolved as the contract resolves it
    (another spelling of a label counts), and the whole label tokens of its
    caller-authored text — the text the tool-grant warning reads — that are no
    part of a handle or a path. The reads run only for a role set that holds
    the Curator; a key that does not resolve gives no warning. Advisory like the
    tool-grant warning, and computed before the write: a read that fails gives
    no warning, so nothing about it can stand between the caller and the brief.

    The token match is lexical, so it also fires where a brief names such a
    node without sending the Curator to edit it: in a negated instruction (a
    ``failure_modes`` item ``DO NOT edit L``), as ``draft: L`` written with a
    space, which the store reads as the handle ``draft:L``, and inside a path
    written with backslashes. Each is noise on a correct brief, bounded, like
    the tool-grant warning's, by never refusing.
    """
    try:
        roles = backend._roles_for_role_set_key(role_set)
    except UnresolvedRoleSetKey:
        return None
    if "curator" not in roles:
        return None
    try:
        config = backend.store.load_config()
        workflow = config.get("workflow") if isinstance(config, Mapping) else None
        if bool((workflow or {}).get("flag_repair_mode", False)):
            return None
        if effective_workflow_flag(config, "auto_node_edits"):
            return None
        flagged = set(backend.store.flagged_node_labels())
        if not flagged:
            return None
        statuses: dict[str, str] = {}
        refs = payload.get("graph_references")
        for ref in refs if isinstance(refs, list) else []:
            if not isinstance(ref, str):
                continue
            node = getattr(backend.store.get_node(ref), "node", None)
            if node is not None and node.label in flagged:
                statuses[node.label] = node.status
        for text in _authored_strings(payload):
            for match in _LABEL_TOKEN_RE.finditer(text):
                label = match.group(0)
                if (
                    label in flagged
                    and label not in statuses
                    and not _is_handle_or_path_token(text, match.start(), match.end())
                ):
                    statuses[label] = backend.store.get_node(label).node.status
    except Exception:
        return None
    labels = sorted(label for label, status in statuses.items() if status == "verified")
    if not labels:
        return None
    return (
        f"the brief names flagged verified nodes ({_bounded_labels(labels)}) and "
        "neither `workflow.flag_repair_mode` nor `workflow.auto_node_edits` is on "
        "— the Curator's edits to them will be refused at its first write. For a "
        "repair, ask the user to switch on `flag_repair_mode` first; a read-only "
        "analysis needs neither."
    )


def _write_up_dir_for(backend: Any, *, role_set: str) -> Path | None:
    """The project-wide ``write-up/`` dir for a write-up role-set, else None.

    A **constant** path, not a per-target or per-brief resolution: every brief for
    every write-up role in every revision resolves to the same directory. There is
    nothing to key on and nothing to stamp — unlike the shared dirs, keyed on
    ``(target_id, revision)`` and located by their hidden identity stamp. Do not
    generalize that keying onto it: a per-brief ``write-up/<brief_id>/`` would
    fragment the Writer's own draft space across dispatches, which is exactly what
    the shared, mutable design exists to avoid.

    Not suppressed for a role-set co-composed with a calc/code role:
    ``write-up/`` is a distinct physical location from ``calculations/`` / ``code/``,
    so it does not "ride" on those dirs.
    """
    from ..errors import UnresolvedRoleSetKey

    try:
        roles = set(backend._roles_for_role_set_key(role_set))
    except UnresolvedRoleSetKey:
        return None
    if not (roles & _WRITE_UP_ROLES):
        return None
    return backend.paths.write_up_dir


@dataclass(frozen=True)
class _SharedDirSpec:
    """A shared working dir to resolve+create+stamp *after* the durable brief write.

    The record dir is deterministic (``<hexid>``-based) and its path is known
    pre-write; the shared dir is label-named and stamp-identified, so its final
    path (including any collision suffix) is only known once it is atomically
    created. Deferring it keeps write-first discipline — a failed brief write
    creates no directory.
    """

    payload_key: str
    shared_root: Path
    target_id: str
    revision: int
    target_label: str


def _assign_working_dirs(
    backend: Any,
    *,
    role_set: str,
    target_id: str | None,
    target_label: str | None,
    revision: int | None,
    round: int | None,
) -> tuple[dict[str, str], list[Path], list[_SharedDirSpec]]:
    """Resolve the brief's backend-filled working directories.

    Returns ``(record_fragment, record_dirs_to_create, shared_specs)``.
    ``record_fragment`` carries the deterministic per-round ``record_directory``
    key(s) for the caller to merge onto the row once ``record_dirs_to_create``
    have been created. ``shared_specs`` are the label-named, stamp-identified
    shared dirs the caller resolves+creates+stamps, then merges (their final path
    — including any collision suffix — is only known at create time). Both are
    handled after the durable brief write, so a failed write orphans no
    directory and no committed row names a directory that was never created. All
    empty when the role-set is in neither family or the target is unknown.
    """
    from ..errors import UnresolvedRoleSetKey
    from ..project import (
        record_working_dir_name,
        target_dir_faithful_slug,
        target_dir_id,
    )

    if target_id is None or target_label is None:
        return {}, [], []
    # The id segment names the record directory (and the git tag); a path separator
    # would escape the root. Reject up front.
    if not re.fullmatch(r"[A-Za-z0-9._-]+", target_dir_id(target_id)) or ".." in target_id:
        raise ValidationError(
            f"target id {target_id!r} is not safe as a working-directory segment."
        )
    # The shared dir is named by the label slug; the faithful slug guarantees a
    # single safe segment (no separators, no ``..``, non-empty), but assert it so a
    # future slug change cannot silently produce an escaping path.
    slug = target_dir_faithful_slug(target_label)
    if "/" in slug or "\\" in slug or slug in {".", ".."} or "\x00" in slug:
        raise ValidationError(
            f"target label {target_label!r} did not yield a safe directory segment."
        )
    try:
        roles = set(backend._roles_for_role_set_key(role_set))
        critic = backend._role_set_is_critic(role_set)
    except UnresolvedRoleSetKey:
        # An unresolvable role-set key cannot be assigned a directory; the brief
        # still writes (the key already passed is_known_role_set_key upstream).
        return {}, [], []
    # Which work families the role-set spans. A single-family author/critic gets
    # the bare ``shared_directory`` / ``record_directory`` keys (the common case).
    # A composed author spanning *both* families (e.g. ``calculator--coder``) gets a
    # distinct pair per family under family-prefixed keys, so the audit-derivation
    # work (``calculations/``) and the product code (``code/``) never share a path.
    families: list[tuple[str, Path, Path]] = []
    if roles & _CALC_FAMILY:
        families.append(
            ("calc", backend.paths.calculations_dir, backend.paths.record_calculations_dir)
        )
    if roles & _CODE_FAMILY:
        families.append(
            ("code", backend.paths.code_dir, backend.paths.record_code_dir)
        )
    if not families:
        return {}, [], []

    # The per-round record directory needs the real round: defaulting None→1 would
    # let an unnumbered brief overwrite round 1's immutable record. Require it.
    if not isinstance(round, int):
        raise ValidationError(
            "a Calculator/Coder author/critic brief must carry an integer `round` "
            "so its per-round record directory is uniquely named."
        )
    # A targeted brief always carries the target's revision (stamped from the
    # target row); the working-dir tree is per-(target, revision).
    revision_value = int(revision) if isinstance(revision, int) else 0

    project_root = backend.paths.root
    record_fragment: dict[str, str] = {}
    record_dirs_to_create: list[Path] = []
    shared_specs: list[_SharedDirSpec] = []
    dual = len(families) > 1
    for prefix, shared_root, record_root in families:
        record = record_root / record_working_dir_name(
            target_id, revision_value, round, critic=critic
        )
        # Single family -> bare keys (back-compat); both families -> family-prefixed.
        shared_key = f"{prefix}_shared_directory" if dual else "shared_directory"
        record_key = f"{prefix}_record_directory" if dual else "record_directory"
        record_fragment[record_key] = record.relative_to(project_root).as_posix()
        record_dirs_to_create.append(record)
        shared_specs.append(
            _SharedDirSpec(
                payload_key=shared_key,
                shared_root=shared_root,
                target_id=target_id,
                revision=revision_value,
                target_label=target_label,
            )
        )
    return record_fragment, record_dirs_to_create, shared_specs


def _materialize_shared_dirs(
    backend: Any, specs: list[_SharedDirSpec]
) -> dict[str, str]:
    """Resolve+create+stamp each shared dir post-write; return the payload fragment.

    Runs after the durable brief write (write-first discipline): each shared dir is
    atomically created and stamped, and its final project-relative path — including
    any collision suffix — is mapped under its ``payload_key`` for a targeted merge
    onto the brief row.
    """
    project_root = backend.paths.root
    fragment: dict[str, str] = {}
    existing = [
        _find_stamped_shared_dir(spec.shared_root, spec.target_id, spec.revision)
        for spec in specs
    ]
    for spec, held in zip(specs, existing, strict=True):
        shared = held or _resolve_shared_dir(
            spec.shared_root, spec.target_id, spec.revision, spec.target_label,
        )
        fragment[spec.payload_key] = shared.relative_to(project_root).as_posix()
    return fragment


# The hidden identity stamp inside every shared working directory. The dir is
# *named* by the target label (legible, and a human may rename it), but its
# identity — which (target, revision) loop it belongs to — rides on this file, so
# a target rename or a hand-rename of the folder never orphans the work.
_TARGET_STAMP_NAME = ".openphysics-target"

# Bound on the collision-suffix retry. Reaching it needs many live targets whose
# labels all faithfully-slugify to the same string — effectively unreachable, so
# the cap is a runaway guard, not an expected limit.
_SHARED_DIR_SUFFIX_LIMIT = 100


def _read_target_stamp(directory: Path) -> tuple[str, int] | None:
    """Return ``(target_id, revision)`` from a shared dir's stamp, or ``None``.

    ``None`` for any dir with no stamp, a malformed stamp, or a stamp missing
    or mis-typing the required keys. An inaccessible stamp raises. A malformed stamp is
    never fatal — it just means "not this loop's dir," so the scan keeps looking
    and creation falls through to a fresh (suffixed) dir rather than adopting it.
    """
    stamp = directory / _TARGET_STAMP_NAME
    try:
        handle, _ = open_regular_file(stamp)
        with handle:
            data = json.loads(handle.read().decode("utf-8"))
    except ValueError:
        return None
    except OSError as exc:
        if exc.errno in ABSENT_ERRNOS or isinstance(exc, NotRegularFileError):
            return None
        relative = stamp.relative_to(directory.parent.parent).as_posix()
        raise OpenPhysicsError(
            f"The working directory stamp at {relative!r} could not be accessed "
            f"({inspection_reason(exc)})."
        ) from exc
    if not isinstance(data, dict):
        return None
    tid = data.get("target_id")
    rev = data.get("revision")
    if not isinstance(tid, str) or not isinstance(rev, int) or isinstance(rev, bool):
        return None
    return tid, rev


def _write_target_stamp(directory: Path, target_id: str, revision: int) -> None:
    (directory / _TARGET_STAMP_NAME).write_text(
        json.dumps({"target_id": target_id, "revision": int(revision)}, sort_keys=True),
        encoding="utf-8",
    )


# How long to wait for a race-winner's stamp to appear before deciding a colliding
# directory is foreign. The write is a single ``write_text``, so a few short polls
# cover the winner's mkdir→stamp gap; a genuinely foreign/unstamped dir never
# settles and we suffix past it after the bound.
_STAMP_SETTLE_POLLS = 20
_STAMP_SETTLE_INTERVAL_S = 0.01


def _stamp_settles_to(directory: Path, want: tuple[str, int]) -> bool:
    """Poll ``directory``'s stamp briefly; ``True`` iff it reads ``want`` in time.

    Closes the create-then-stamp race: a concurrent same-loop creator that won the
    ``mkdir`` writes its stamp a moment later, so an immediate read can miss it and
    wrongly fork a second directory. A short bounded poll converges on the peer
    while still rejecting a foreign/unstamped dir (which never settles)."""
    for _ in range(_STAMP_SETTLE_POLLS):
        if _read_target_stamp(directory) == want:
            return True
        time.sleep(_STAMP_SETTLE_INTERVAL_S)
    return _read_target_stamp(directory) == want


def _resolve_shared_dir(
    shared_root: Path,
    target_id: str,
    revision: int,
    target_label: str,
) -> Path:
    """Resolve-or-create the ``(target, revision)`` shared dir by its stamp.

    Identity is the hidden stamp, not the path: scan the existing dirs and reuse
    whichever one's stamp matches ``(target_id, revision)`` — regardless of the
    folder's current name — so a target rename or a human folder-rename is
    transparent. When none matches, create a fresh label-named dir and stamp it:
    ``mkdir(exist_ok=False)`` is the race point — on collision the colliding dir is
    either a concurrent same-loop creator mid-stamp-write (converge on it) or a
    foreign/unstamped dir (suffix past it, never adopt), distinguished by a brief
    stamp poll (``_stamp_settles_to``). So two distinct targets whose labels slugify
    identically never share a dir, and two concurrent same-loop briefs converge on
    one. Creates and stamps here (unlike the old compute-only resolver); the caller
    runs it post-brief-write.
    """
    return _find_stamped_shared_dir(shared_root, target_id, revision) or _create_stamped_shared_dir(
        shared_root, target_id, revision, target_label,
    )


def _find_stamped_shared_dir(shared_root: Path, target_id: str, revision: int) -> Path | None:
    # Raise the underlying error for an unreadable directory because it may
    # belong to this loop. Skip a directory that disappears during the scan.
    root_kind = path_kind(shared_root)
    if root_kind.kind == UNREADABLE_KIND and root_kind.error is not None:
        raise root_kind.error
    if root_kind.is_dir:
        for entry in sorted(shared_root.iterdir()):
            entry_kind = path_kind(entry)
            if entry_kind.kind == UNREADABLE_KIND and entry_kind.error is not None:
                raise entry_kind.error
            if not entry_kind.is_dir:
                continue
            match = _read_target_stamp(entry)
            if match == (target_id, int(revision)):
                return entry
    return None


def _create_stamped_shared_dir(
    shared_root: Path, target_id: str, revision: int, target_label: str,
) -> Path:
    from ..project import target_working_dir_name

    base = target_working_dir_name(target_id, revision, target_label)
    shared_root.mkdir(parents=True, exist_ok=True)
    want = (target_id, int(revision))
    for attempt in range(_SHARED_DIR_SUFFIX_LIMIT):
        candidate = shared_root / (base if attempt == 0 else f"{base}-{attempt + 1}")
        try:
            candidate.mkdir(exist_ok=False)
        except FileExistsError:
            # The name is taken. It is either a concurrent same-loop creator that
            # won the `mkdir` but has not yet written its stamp (a race we must
            # converge on, not fork), or a foreign/unstamped dir we must never
            # adopt. Distinguish by polling the stamp briefly: a peer stamps within
            # a moment (`_write_target_stamp` is the next call after its `mkdir`),
            # a foreign dir never does. If it never becomes ours, suffix past it.
            if _stamp_settles_to(candidate, want):
                return candidate
            continue
        _write_target_stamp(candidate, target_id, revision)
        return candidate
    raise ValidationError(
        f"could not allocate a `shared_directory` for target {target_id!r} "
        f"revision {revision} under {shared_root} (too many name collisions)."
    )


# --------------------------------------------------------------------------- #
# Tools                                                                       #
# --------------------------------------------------------------------------- #


@mcp_tool(
    tool_id="comm.write_brief",
    namespace="comm",
    classification="communication",
    signature=tool_signature(
        required_param("role_set", str),
        required_param("payload", dict[str, Any]),
        optional_param("target_label", str | None),
        optional_param("round", int | None),
    ),
    description=(
        "Author a brief row for a target (named by `target_label`) and role_set. "
        "You are required to read the `openphysics-dispatch-workflow` skill "
        "before writing a brief. "
        "`role_set` is the dispatched staff member's role-set key (e.g. `calculator` "
        "or `calculator--coder`) — the key printed in that member's bundle; it must "
        "match a composed staff member or the call is rejected. `target_label`, when "
        "given, must reference an existing target; its deliverables, suggested "
        "stages, and one-off instructions are injected into the brief from the "
        "canonical row "
        "(do not restate them). `round` is required for every review-loop brief — "
        "both the author's and its critic's (it closes critic judgments, orders an "
        "author's edits against them, and names the per-round record directory); "
        "a brief of any other role that names a target carries one too, an "
        "Analyst's apart; omit it for a targetless brief. A brief is frozen "
        "once its subagent reads it and is never rewritten in place: a failed "
        "dispatch re-uses it — point the fresh subagent at this same brief — or "
        "is declared failed (`inflight -> ready`), which abandons this brief when "
        "nothing was produced so a corrected one can be written. A plan change "
        "goes through a target edit (a bumping edit starts a fresh loop). "
        "Payload contract:\n"
        + render_rules(WRITE_BRIEF_CONTRACT)
    ),
)
@envelope_domain_errors(formatter="format_comm_write_brief")
def write_brief(
    backend: Any,
    *,
    role_set: str,
    payload: Mapping[str, Any],
    target_label: str | None = None,
    round: int | None = None,
) -> str:
    enforce(WRITE_BRIEF_CONTRACT, payload, ctx=backend)
    role_set = str(role_set).strip()
    if not backend.is_known_role_set_key(role_set):
        available = ", ".join(backend.composed_role_set_keys()) or "(none)"
        raise ValidationError(
            f"brief role_set '{role_set}' is not a composed staff-member key. "
            f"Dispatch a staffed member by its key. Composed keys: {available}."
        )
    # Computed here, off the payload the caller supplied and before the target's
    # own content joins it, and carried onto whichever confirm this call
    # reaches: the brief is written on every path, so the note travels with it.
    grant_warning = _out_of_grant_tool_warning(
        backend, role_set=role_set, payload=payload
    )
    # Read on the same payload, and before the write for the same reason: the
    # write is what a caller retries, and a raise after it had landed would
    # append a second brief on the retry.
    repair_warning = _curator_repair_warning(
        backend, role_set=role_set, payload=payload
    )
    brief_warnings = [w for w in (grant_warning, repair_warning) if w is not None]
    # A review-loop role-set (an adversary-bearing author or any Critic —
    # `_role_set_is_review_loop`, grounded in `reviews`) must be dispatched against a
    # target. Its work is adversarially reviewed and closes a target that
    # carries the round/working-dirs/revision the loop needs; a targetless one
    # cannot close. Checked before target handling (a prose rule existed and was
    # ignored — an instruction-following failure, so enforce it) and before the
    # critic-round check, since a missing target is the more fundamental problem
    # (round/dirs/revision all hang off it).
    review_loop = backend._role_set_is_review_loop(role_set)
    if target_label is None and review_loop:
        raise ValidationError(
            f"a review-loop role_set ('{role_set}') must be dispatched against a "
            f"target: pass `target_label`. Its work is adversarially reviewed and "
            f"completes a target, which carries the round, working directories, and "
            f"revision the loop needs. Targetless briefs are for Scout, Curator, "
            f"Reviewer, Analyst, Editor, Cartographer."
        )
    # EVERY review-loop brief must carry an integer `round` — both sides of the
    # loop, grounded in the composed-manifest `reviews` declaration
    # (`_role_set_is_review_loop`), not the role-id suffix. The target check above
    # already rejected a targetless one, so this guards the guaranteed-targeted
    # path.
    #
    # A critic's judgments and round report close on
    # `(critic_role_set, round, target_id, revision)`; a round-less critic loop
    # writes NULL-round judgments that can never close, never derive APPROVED,
    # and never fire awaiting_curation — silently. An author's round is what
    # orders its edits against those verdicts: a round-less substantive edit
    # cannot say which judgments it supersedes, so a stale APPROVED would survive
    # a rewrite of the very content it certified.
    #
    # The requirement used to reach Calculator/Coder authors only, and then only
    # incidentally — `_assign_working_dirs` needs the round to name the per-round
    # record directory. Writer and Digester are review-loop authors with no
    # record directory, so they fell through it while still emitting prenodes a
    # Critic judges.
    if review_loop and (
        not isinstance(round, int) or round < 0
    ):
        raise ValidationError(
            f"a review-loop brief (role_set '{role_set}') must carry a "
            f"non-negative integer `round`. A critic's judgments and round report "
            f"close on (critic_role_set, round, target, revision); an author's "
            f"round orders its edits against those verdicts. Without it the loop "
            f"can never close or derive APPROVED."
        )
    # Every other brief that names a target carries a round as well, an
    # Analyst's apart (it asks about the target rather than working it): the
    # target's dispatch row counts the loop's rounds by its reports' rounds, so
    # a round-less report there is a round the row never sees. The round is
    # tested before the Analyst's keys, which walk the composition.
    if (
        target_label is not None
        and (not isinstance(round, int) or round < 0)
        and role_set not in backend._analyst_role_set_keys()
    ):
        raise ValidationError(
            f"a brief that names a target (role_set '{role_set}') must carry a "
            f"non-negative integer `round`: the target's row counts the loop's "
            f"rounds by it."
        )
    target_id: str | None = None
    target_revision: int | None = None
    target_content: dict[str, Any] = {}
    reuse = None
    if target_label is not None:
        try:
            target_id = backend.resolve_target(target_label)
        except NotFoundError as exc:
            raise ValidationError(
                f"brief target references unknown target: {target_label!r}."
            ) from exc
    with backend.store.atomic_write_batch(expected=(ValidationError,)) as conn:
        if target_id is not None:
            target_row = backend.store.target_get(target_id, conn=conn)
            # Re-derive the canonical authored label (working-dir slug, snapshots).
            target_label = target_row.get("label")
            # Snapshot the current target-revision onto the brief: an edited
            # target's fresh loop occupies a distinct uniqueness tuple, so
            # this brief never collides with a prior revision's brief/report rows.
            target_revision = target_row.get("revision")
            # Inject the target's content (the job description) into the brief from
            # the canonical row, snapshotted under the brief's revision. The brief
            # carries at most one full target; the orchestrator passes ``target_id``
            # and never restates these (the contract rejects caller values).
            target_content = {
                "deliverables": target_row.get("deliverables") or [],
                "suggested_stages": target_row.get("suggested_stages") or [],
                "one_off_instructions": target_row.get("one_off_instructions") or [],
            }
            prepared = backend.prepare_loop_brief(conn, target_row, role_set, round)
            if prepared.refusal:
                return backend.formatting.format_comm_write_brief(
                    error_envelope(ValidationError(prepared.refusal))
                )
            if prepared.warning:
                brief_warnings.append(prepared.warning)
            reuse = prepared.reuse
            target_content.update(prepared.payload)
        # Backend-fill the working directories (the contract rejects caller values):
        # the shared per-target dir + the recipient's per-round record dir for a
        # Calculator/Coder author or critic. A role-set in neither family adds
        # nothing.
        #
        # All three directory families follow one order, and it is the order both
        # failure directions demand: the durable brief write first, so a failed write
        # orphans no directory (the dispatch transition's write-first discipline);
        # then create the directory; then merge its path onto the row. A row is never
        # left asserting a directory that does not exist — if a `mkdir` fails (a
        # read-only root, a regular file already holding the name), the brief simply
        # does not name that directory and the error reaches the caller.
        if target_content:
            payload = {**payload, **target_content}
        record_dirs, record_dirs_to_create, shared_specs = _assign_working_dirs(
            backend,
            role_set=role_set,
            target_id=target_id,
            target_label=target_label,
            revision=target_revision,
            round=round,
        )
        result = reuse or backend.store.upsert_communication(
            kind="brief",
            role_set=role_set,
            target_id=target_id,
            revision=target_revision,
            round=round,
            payload=payload,
        )
    # Resolve+create+stamp the shared dir(s), then merge their final paths — the
    # stamp-identified path (incl. any collision suffix) is only known at create
    # time. Reuses an existing stamped dir on a re-brief.
    if shared_specs:
        shared_fragment = _materialize_shared_dirs(backend, shared_specs)
        if shared_fragment:
            backend.store.set_brief_working_directories(result["id"], shared_fragment)
    # Create record dirs after checking the shared directories' stamps.
    for directory in record_dirs_to_create:
        directory.mkdir(parents=True, exist_ok=True)
    if record_dirs:
        backend.store.set_brief_working_directories(result["id"], record_dirs)
    # A write-up role-set (Writer, Writer-Critic, Editor) gets the project-wide
    # `write-up/` dir. A constant path, so like the record dirs there is nothing
    # to resolve.
    write_up = _write_up_dir_for(backend, role_set=role_set)
    if write_up is not None:
        write_up.mkdir(parents=True, exist_ok=True)
        backend.store.set_brief_working_directories(
            result["id"],
            {"write_up_directory": write_up.relative_to(backend.paths.root).as_posix()},
        )
    # Dispatch producer: a review-loop brief naming a target drives it
    # ready → queued → inflight. A target left non-dispatchable (draft or terminal)
    # carries a warning so the orchestrator reconsiders the dispatch; an
    # already-inflight target is the normal mid-loop re-brief and is silent.
    #
    # An **Analyst** brief may name a target for context without being dispatched
    # *against* it — it is asking about the target (usually to write its plan),
    # not producing its deliverables. Such a brief neither advances the lifecycle
    # nor warns about a `draft` target, which is not "non-dispatchable" for a
    # question. Analyst-only by design: every other role, targetless or not, keeps
    # the ordinary dispatch behavior. `is_known_role_set_key` validated the key
    # upstream; a key that is none of the Analyst's drives the lifecycle.
    #
    # Whichever path the brief takes, its confirm carries one warning line,
    # joined here: the dispatch notes first, where the brief drives the
    # lifecycle, then the brief's own.
    warnings: list[str] = []
    if target_id is not None and role_set not in backend._analyst_role_set_keys():
        backend.advance_target_to_inflight(target_id, expected_revision=target_revision)
        target_row = backend.store.target_get(target_id)
        final_state = target_row.get("state")
        if final_state in _NOT_DISPATCHABLE_NEXT:
            # Delta only: the confirm line above already says the brief was
            # written and names the target.
            warnings.append(
                f"target state {final_state!r} — dispatch not started. "
                f"{_NOT_DISPATCHABLE_NEXT[final_state]}"
            )
        if not target_row.get("active"):
            # `active` is the user's dashboard focus, not a dispatch gate
            # The brief is written and the lifecycle advanced either way; the
            # warning exists because dispatching off the active set is usually a
            # mistake about which target was meant.
            warnings.append(_INACTIVE_TARGET_NOTE)
    warnings.extend(brief_warnings)
    return backend.formatting.format_comm_write_brief(
        result, warning=" ".join(warnings) or None
    )


def _later_review_round(
    backend: Any, conn: sqlite3.Connection, target_id: str, revision: int | None,
    role_set: str, round_number: int, brief_id: str,
) -> int | None:
    reported = backend.review_report_rounds(
        target_id, revision, conn=conn, after_brief_id=brief_id,
    )
    return max(
        (number for key, number in reported if key != role_set and number > round_number),
        default=None,
    )


@mcp_tool(
    tool_id="comm.write_relay",
    namespace="comm",
    classification="communication",
    signature=tool_signature(
        required_param("role_set", str),
        required_param("payload", dict[str, Any]),
    ),
    description=(
        "Append a relay handoff: a note to your successor session carrying "
        "what workflow.get_status cannot reconstruct: the user's direction as "
        "you last understood it, the open threads, the labels in play. "
        "`next_actions` holds what the user was weighing next, in their words. "
        "Write one only when you "
        "have such context to pass; skip it when get_status already captures "
        "the situation. Do not relay target/dispatch state. `get_status` "
        "owns that, always current. The next session reads only the most "
        "recent relay of your `role_set`. `role_set` is your own main-agent "
        "role-set key (the same one you use in `get_status`). "
        "Payload contract:\n"
        + render_rules(WRITE_RELAY_CONTRACT)
    ),
)
@envelope_domain_errors(formatter="format_comm_write_relay")
def write_relay(
    backend: Any,
    *,
    role_set: str,
    payload: Mapping[str, Any],
) -> str:
    enforce(WRITE_RELAY_CONTRACT, payload, ctx=backend)
    role_set = str(role_set).strip()
    if not backend.is_known_role_set_key(role_set):
        available = ", ".join(backend.composed_role_set_keys()) or "(none)"
        raise ValidationError(
            f"relay role_set '{role_set}' is not a composed staff-member key. "
            f"Pass your own main-agent role-set key. Composed keys: {available}."
        )
    if not backend._role_set_is_main(role_set):
        raise ValidationError(
            f"relay role_set '{role_set}' is not a main-agent staff member. "
            "A relay is a main-thread session handoff; only a main agent may "
            "write one."
        )
    result = backend.store.insert_relay(role_set=role_set, payload=payload)
    return backend.formatting.format_comm_write_relay(result)


@mcp_tool(
    tool_id="comm.get_latest_relay",
    namespace="comm",
    classification="communication",
    signature=tool_signature(optional_param("role_set", str | None)),
    description=(
        "Retrieve the most recent relay handoff (full structured payload), or an "
        "empty result when no relay exists. The resume read paired with "
        "comm.write_relay. `role_set` is your own main-agent role-set key (the "
        "same one you use in `get_status`); it selects the most recent relay of "
        "your `role_set`. Leave it unset to read the most recent relay of any "
        "lineage."
    ),
)
def get_latest_relay(backend: Any, *, role_set: str | None = None) -> str:
    key = str(role_set).strip() if role_set is not None else None
    if key and not backend.is_known_role_set_key(key):
        available = ", ".join(backend.composed_role_set_keys()) or "(none)"
        raise ValidationError(
            f"relay role_set '{key}' is not a composed staff-member key. "
            f"Pass your own main-agent role-set key. Composed keys: {available}."
        )
    result = backend.store.get_latest_relay(key or None)
    return backend.formatting.format_comm_get_latest_relay(result)


@mcp_tool(
    tool_id="comm.get_brief",
    namespace="comm",
    classification="communication",
    signature=tool_signature(
        required_param("brief_id", str),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        "Subagent startup call: fetch the brief by id, stash it as the active "
        "brief (so subsequent comm.write_report / comm.judge_prenode auto-fill "
        "role_set/target/round/brief_id), and return both the full brief and the "
        "role's operational-state subscription bundle (project_guidance, "
        "target_state, etc.) in one round-trip. A target-bound brief also lists "
        "the target's open prenodes with the latest verdict, feedback and "
        "suggested diff on each — the latest of the current target-revision. "
        "subagent_session_id is harness-filled; leave it unset."
    ),
)
def get_brief(
    backend: Any, *, brief_id: str, subagent_session_id: str | None = None
) -> str:
    """Fetch a brief and return brief + role-tailored operational state.

    The active-brief binding is what ``comm.write_report`` and
    ``comm.judge_prenode`` dereference to backend-fill ``role_set`` /
    ``target_id`` / ``round`` / ``brief_id`` / ``critic_role_set``
    (the caller does not supply those fields). When the PreToolUse hook
    injects ``subagent_session_id``
    (Layer 1), the binding is keyed by that id; otherwise a per-dispatch id
    is synthesized for the sequential (serial-dispatch) path.

    The role_set is read from the brief itself, and its
    ``startup_state_subscription`` drives which operational-state subscriptions
    populate the returned ``subscriptions`` field.
    """

    # Binding and pinning are one read event, serialized against retirement.
    with backend.store.atomic_write_batch(expected=(ValidationError,)):
        brief = backend.store.get_communication(brief_id)
        _require_communication_kind(brief, brief_id, "brief")

        if brief_payload_is_abandoned(brief.get("payload")):
            raise ValidationError(ABANDONED_DISPATCH)
        backend.set_active_brief(brief, subagent_session_id=subagent_session_id)

        brief_payload = brief.get("payload") or {}
        if brief_payload.get("resolved_success_criteria") is None:
            resolved_success, resolved_failure = _resolve_report_checklists(backend, brief)
            backend.store.set_brief_resolved_checklists(
                brief_id,
                success_criteria=resolved_success,
                failure_modes=resolved_failure,
            )
            brief = {
                **brief,
                "payload": {
                    **brief_payload,
                    "resolved_success_criteria": resolved_success,
                    "resolved_failure_modes": resolved_failure,
                },
            }

    role_set = brief.get("role_set")
    startup = backend.get_startup_brief(role_set=role_set, brief_id=brief_id) if role_set else None

    # The bound target's suggested_nodes as labels, with the read pointer. The
    # dispatch pulls the bodies it needs through graph.get_nodes; the brief
    # names the set rather than carrying it, so a target suggesting many nodes
    # does not push the render past the response bound.
    target_node_labels = _target_node_labels(backend, brief.get("target_id"))
    target_source_references = _target_source_references(
        backend, brief.get("target_id")
    )

    # The prior revision's thread. A revision bump supersedes the prior loop's
    # briefs and judgments; its reports survive and carry the findings, so the
    # first brief of a bumped revision names the last one rather than leaving the
    # dispatch to rediscover it. Derived here, never stored on the row.
    superseded_report_id = _superseded_revision_report_id(backend, brief)

    # The Critic reads a product worklist that includes its prenode judgments.
    # An Author reads the same open prenodes as graph.get_my_prenodes.
    critic_products = _critic_product_worklist(backend, brief)
    open_prenodes, worklist_judgments = [], {}
    if critic_products is None:
        open_prenodes, worklist_judgments = _open_prenode_worklist(
            backend,
            brief.get("target_id"),
            brief.get("role_set"),
            subagent_session_id,
        )

    return backend.formatting.format_comm_get_brief(
        {
            "brief": brief,
            "startup": startup,
            "target_node_labels": target_node_labels,
            # The target's source references, by reference like its nodes: the
            # paths and external refs travel, and the subagent reads what it
            # needs. Derived at read time off the target row, never stored on
            # the brief.
            "target_source_references": target_source_references,
            "superseded_report_id": superseded_report_id,
            "open_prenodes": open_prenodes,
            "worklist_judgments": worklist_judgments,
            "critic_products": critic_products,
            # The Author's own half of the per-product verdicts: the standing
            # verdict on each file and directory product it wrote, with the
            # feedback and the diff it has to act on.
            "file_products": _author_file_products(backend, brief),
            # The Author's own half of the whole-work verdict: what the Critic
            # said about the work as a whole, beside the per-product feedback.
            "target_completion": _author_target_completion(backend, brief),

        }
    )


def _superseded_revision_report_id(backend: Any, brief: Mapping[str, Any]) -> str | None:
    """The prior revision's closing report id, for the first brief of a bumped
    revision.

    ``None`` for an untargeted brief, for revision 0 (nothing was superseded),
    for any brief but the revision's first, and when the prior revision produced
    no report.
    """
    target_id = brief.get("target_id")
    revision = brief.get("revision")
    if not target_id or not isinstance(revision, int) or revision < 1:
        return None
    return backend.store.superseded_revision_report_id(
        brief_id=str(brief.get("id")),
        target_id=str(target_id),
        revision=revision,
    )


def _open_prenode_worklist(
    backend: Any, target_id: Any, role_set: Any, subagent_session_id: str | None
) -> tuple[list[Any], dict[str, list[dict[str, Any]]]]:
    """The target's open prenodes and the latest closed-round judgment on each.

    The set ``graph.get_my_prenodes`` lists — every open prenode of the
    dispatch's target, whichever round emitted it — read through the same two
    store calls, so the brief and the tool can never name different sets. The
    author must leave every one of them in a state it stands by and the critic
    must judge every one, so the block is served to both — and to them only.

    Two conditions, and both must hold. The role-set is in the target's review
    loop: a brief that names a target for context without being dispatched
    against it (an Analyst brief) is asking about the target, not working it.
    And its composed grant holds ``graph.get_prenode``: the block names prenode
    handles and routes the judgment bodies to that tool, so a role-set without
    it is being pointed at a read it cannot make. Both conditions carry weight —
    the Writer family is a review loop holding no prenode tool at all, and the
    Analyst holds the prenode reads while being exactly the role this block is
    not for. An unresolvable role-set key, and a key whose grant is unknown,
    keep the worklist (the degraded row may still be the loop's).

    Empty for a targetless dispatch: ownership of a prenode across rounds is the
    target, and without one there is no round-start worklist to name.
    """
    if not target_id:
        return [], {}
    key = str(role_set or "")
    if key:
        try:
            in_review_loop = backend._role_set_is_review_loop(key)
        except UnresolvedRoleSetKey:
            in_review_loop = True  # fail open
        if not in_review_loop:
            return [], {}
        grant = backend.role_set_tool_grant(key)
        if grant is not None and _WORKLIST_READ_TOOL not in grant:
            return [], {}
    records = list(
        backend.store.list_my_prenodes(
            session_key=subagent_session_id, target_id=str(target_id)
        )
    )
    if not records:
        return [], {}
    judgments = backend.store.latest_closed_judgments(
        [record.draft_handle for record in records], lapse_detail=True
    )
    return records, judgments


def _product_lapse_detail(
    backend: Any, target_id: str, revision: int | None, row: Mapping[str, Any],
    *, include_prenodes: bool = True,
) -> list[str]:
    standing = row["standing"]
    if standing is None or row["counts"] or row["vanished"]:
        return []
    return backend.store.product_lapse_detail(
        target_id=target_id,
        critic_role_set=standing["critic_role_set"],
        revision=revision,
        ref=row["ref"],
        kind=row["kind"],
        node_id=standing["node_id"],
        standing=standing,
        include_prenodes=include_prenodes,
    )


def _critic_product_worklist(
    backend: Any, brief: Mapping[str, Any]
) -> dict[str, list[dict[str, Any]]] | None:
    """Every product of the revision in two blocks, or ``None`` when the reader
    is not a Critic.

    This is what makes the round's obligation discoverable up front rather than
    by refusal: the Critic is handed the set the completion gate will read, each
    entry carrying the hash it must pass back with its verdict. An entry whose
    standing judgment has lapsed says **why** — the one-hop review model rests on
    the Critic re-judging a dependent actually looking at the dependency that
    moved, and this is where it is told which.

    ``to_judge`` is every product whose standing verdict, whichever Critic cast
    it, does not count at its current content — never judged, lapsed, deleted
    with a failing verdict, and the target completion when unjudged or lapsed.
    It is exactly the set the report refusal covers. ``standing`` is the rest:
    verdicts that still count, passing or failing, which carry forward. Deciding
    which block a product is in is the backend's job, not a rule the Critic
    applies.

    Gated on being a Critic and on having a target, and deliberately **not** on
    holding ``graph.get_prenode``: the Writer-Critic holds no prenode tool and
    still has products to judge. An unresolvable role-set key reads as not a
    Critic, so a degraded row falls back to the author's prenode block.
    """
    target_id = brief.get("target_id")
    role_set = brief.get("role_set")
    if not target_id or not isinstance(role_set, str) or not role_set:
        return None
    try:
        if not backend._role_set_is_critic(role_set):
            return None
    except UnresolvedRoleSetKey:
        return None
    revision = brief.get("revision")
    include_prenodes = _serves_prenode_rows(
        backend, bound=True, role_set=role_set, subagent_session_id=None
    )
    worklist: dict[str, list[dict[str, Any]]] = {"to_judge": [], "standing": []}
    for row in backend._open_product_approval_rows(
        str(target_id), role_set, revision=revision
    ):
        standing = row["standing"]
        entry = {
            "ref": row["ref"],
            "kind": row["kind"],
            "hash": row["hash"],
            "counts": row["counts"],
            "approved": row["approved"],
            "vanished": row["vanished"],
            "judged_deletion": standing is not None and standing.get("judged_hash") == product_hash.DELETED,
            "verdict": None if standing is None else standing["verdict"],
            "round": None if standing is None else standing["round"],
            "changed_since": _product_lapse_detail(
                backend, str(target_id), revision, row, include_prenodes=include_prenodes,
            ),
        }
        worklist["standing" if row["counts"] else "to_judge"].append(entry)
    return worklist


def _author_reads_verdicts(backend: Any, brief: Mapping[str, Any]) -> bool:
    """Whether this brief's reader is the Author the ledger's verdicts are for.

    Empty for a Critic (whose worklist carries them), for a dispatch that only
    names the target for context rather than working it, and for a targetless
    one.
    """
    target_id = brief.get("target_id")
    role_set = brief.get("role_set")
    if not target_id or not isinstance(role_set, str) or not role_set:
        return False
    try:
        return not backend._role_set_is_critic(
            role_set
        ) and backend._role_set_is_review_loop(role_set)
    except UnresolvedRoleSetKey:
        return False


def _author_critic_role_sets(
    backend: Any, brief: Mapping[str, Any]
) -> list[str]:
    """The critic role sets the ledger names for this brief's ``(target, revision)``.

    Read off the ledger rather than off the running staffing: a restaffed loop
    resolves no critic against the current composition
    (``_critic_role_set_for_author`` returns ``None``) while the ledger and the
    gate still carry its verdicts, so pairing against staffing would go silent
    in exactly the case the Author needs the feedback. The Author's blocks are
    read where the list names one, once, under its first key, which selects no
    row: a product carries one standing verdict whichever Critic cast it, and
    the entry names the key of the row.
    """
    return backend.store.critic_role_sets_for_target(
        target_id=str(brief.get("target_id")), revision=brief.get("revision")
    )


def _author_file_products(
    backend: Any, brief: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """The standing verdict on each of the Author's file and directory products.

    The report no longer carries per-product findings, and a Writer's loop
    emits no prenodes, so without this block a Writer-Critic's SERIOUS on a
    section reaches no surface its Author reads. The feedback and the suggested
    diff ride the brief in full, exactly as the prenode block inlines them; the
    header routes to ``comm.get_judgments`` for the compacted case.
    """
    if not _author_reads_verdicts(backend, brief):
        return []
    keys = _author_critic_role_sets(backend, brief)
    if not keys:
        return []
    target_id = str(brief.get("target_id"))
    revision = brief.get("revision")
    products: list[dict[str, Any]] = []
    for row in backend._open_product_approval_rows(
        target_id, keys[0], revision=revision
    ):
        if row["kind"] not in ("file", "directory"):
            continue
        standing = row["standing"] or {}
        products.append(
            {
                "ref": row["ref"],
                "kind": row["kind"],
                "verdicts": [
                    {
                        "critic_role_set": standing.get("critic_role_set"),
                        "verdict": standing.get("verdict"),
                        "round": standing.get("round"),
                        "counts": row["counts"],
                        "vanished": row["vanished"],
                        "judged_deletion": standing.get("judged_hash") == product_hash.DELETED,
                        "feedback": standing.get("feedback"),
                        "suggested_diff": standing.get("suggested_diff"),
                        "changed_since": _product_lapse_detail(backend, target_id, revision, row),
                    }
                ],
            }
        )
    return products


def _author_target_completion(
    backend: Any, brief: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """The standing target-completion verdict on the Author's own target.

    The Critic reads it on its worklist; the Author reads it here, because a
    failing whole-work verdict with every product passing is what asks for
    another round. One entry, the standing verdict, under the key of the Critic
    that cast it — none yet, no block.

    Empty for a Critic (whose worklist carries it), for a dispatch that only
    names the target for context rather than working it, and for a targetless
    one.
    """
    if not _author_reads_verdicts(backend, brief):
        return []
    keys = _author_critic_role_sets(backend, brief)
    if not keys:
        return []
    target_id = str(brief.get("target_id"))
    revision = brief.get("revision")
    include_prenodes = _serves_prenode_rows(
        backend, bound=True, role_set=brief.get("role_set"), subagent_session_id=None
    )
    blocks: list[dict[str, Any]] = []
    for row in backend._open_product_approval_rows(
        target_id, keys[0], revision=revision
    ):
        if row["kind"] != "target_completion" or row["standing"] is None:
            continue
        standing = row["standing"]
        blocks.append(
            {
                "critic_role_set": standing["critic_role_set"],
                "verdict": standing["verdict"],
                "round": standing["round"],
                "feedback": standing["feedback"],
                "suggested_diff": standing["suggested_diff"],
                "counts": row["counts"],
                "kind": row["kind"],
                "changed_since": _product_lapse_detail(
                    backend, target_id, revision, row, include_prenodes=include_prenodes,
                ),
            }
        )
    return blocks


def _target_node_labels(backend: Any, target_id: Any) -> list[str]:
    """The target's ``suggested_nodes``, deduped in order.

    Empty when the brief is untargeted, the target is gone, or it suggests
    nothing.
    """
    if not target_id:
        return []
    try:
        target = backend.store.target_get(str(target_id))
    except Exception:
        return []
    labels: list[str] = []
    for label in target.get("suggested_nodes") or []:
        text = str(label)
        if text and text not in labels:
            labels.append(text)
    return labels


def _target_source_references(backend: Any, target_id: Any) -> list[str]:
    """The target's ``suggested_artifacts``, deduped in order.

    The same shape as :func:`_target_node_labels`: empty when the brief is
    untargeted, the target is gone, or it cites nothing.
    """
    if not target_id:
        return []
    try:
        target = backend.store.target_get(str(target_id))
    except Exception:
        return []
    references: list[str] = []
    for item in target.get("suggested_artifacts") or []:
        text = str(item).strip()
        if text and text not in references:
            references.append(text)
    return references


def _budget_last_round(backend: Any, brief: Mapping[str, Any]) -> int | None:
    """``max_rounds`` for this brief when its round is the budget's last, else None.

    ``max_rounds`` is a count of rounds and ``communications.round`` is 0-based,
    so the budget's last round is index ``max_rounds - 1``. The budget is the
    project's ``workflow.max_rounds``, and it names a last round only where it
    is an integer of 1 or more and no boolean. While Critic review is off
    (:func:`~openphysics.common.review_is_off`) no round is the budget's last.

    One pure read, because two checks turn on it and must agree: the exhaustion
    marker fires **on** the last round, and the unjudged-product refusal is
    exempt **on** it. If they disagreed, a last round could be refused its report
    — and then exhaustion never runs, no report is ever written, and the target
    sits ``inflight`` invisibly.
    """
    round_value = brief.get("round")
    if not isinstance(round_value, int):
        return None
    config = backend.store.load_config() if hasattr(backend.store, "load_config") else {}
    if review_is_off(config):
        return None
    workflow_cfg = config.get("workflow") or {}
    max_rounds = workflow_cfg.get("max_rounds")
    if type(max_rounds) is not int or max_rounds < 1:
        return None
    if round_value < max_rounds - 1:
        return None
    return max_rounds


def _refuse_unjudged_products(
    backend: Any, brief: Mapping[str, Any], payload: Mapping[str, Any]
) -> None:
    """Refuse a Critic's complete, unblocked closing report while a product of
    this revision has no standing judgment that counts at its current content,
    whichever Critic cast it.

    The report declares the round's outcome in prose; the gate completes the
    target on the recorded judgments. A report declaring the round clean must not
    land ahead of the verdicts it summarizes.

    This is the **never-judged-at-this-content** set, not the counting rule: a
    product whose standing judgment fails holds the gate on a recorded verdict
    standing on its merits, and naming it here would read as pressure to flip
    that verdict. Read with this round as ``pending_round``, so the judgments
    this Critic is closing count, and another Critic's still open do not.

    Two exemptions, both structural. The budget's **last round** is exempt: the
    report lands and the loop exhausts instead. And a report marked ``blocked``
    or ``incomplete`` is exempt, since it never completes the target and is the
    residual's path to the Orchestrator — read off the raw payload, so where this
    check sits inside the enrichment window cannot matter.
    """
    role_set = brief.get("role_set")
    target_id = brief.get("target_id")
    if not isinstance(role_set, str) or not target_id:
        return
    if not backend._role_set_is_critic(role_set):
        return
    if _report_is_blocked(payload) or _report_is_incomplete(payload):
        return
    if _budget_last_round(backend, brief) is not None:
        return
    found = backend.unjudged_product_rows(
        str(target_id),
        role_set,
        revision=brief.get("revision"),
        pending_round=brief.get("round"),
    )
    if not found:
        return
    # A product that cannot be read can take no verdict: the way out is a
    # blocked report naming it, so it is named apart from the ones to judge.
    unreadable = [row["ref"] for row in found if row["hash"] == product_hash.UNREADABLE]
    # While a product cannot be read the target's completion cannot be judged
    # either, so it is not asked for.
    unjudged = [
        row["ref"]
        for row in found
        if row["hash"] != product_hash.UNREADABLE
        and not (unreadable and row["ref"] == TARGET_COMPLETION_REF)
    ]
    sentences: list[str] = []
    count = len(unjudged)
    if count:
        if count == 1:
            head = "1 product has no verdict"
            whose = "its current content"
            tail = "Judge it, then write the report."
        else:
            head = f"{count} products have no verdict"
            whose = "their current content"
            tail = "Judge them, then write the report."
        sentences.append(
            f"{head} from you at {whose}: {_bounded_labels(unjudged)}. {tail}"
        )
    if unreadable:
        # The refusal of a complete closing report over a product that cannot be read.
        sentences.append(
            f"{_bounded_labels(unreadable)} cannot be read, so no verdict can be "
            "recorded there: write the report as blocked and name it."
        )
    raise ValidationError(
        f"this report does not complete the target: {' '.join(sentences)}"
    )


def _mark_round_exhaustion_blocker(
    backend: Any, brief: Mapping[str, Any], payload: dict[str, Any]
) -> None:
    """Mark a Critic round-cap-exhaustion blocker on the report payload.

    When a Critic writes the budget's last round's report while any product in
    the target's scope is still not APPROVED, the loop is exhausted. The backend
    marks this deterministically — no orchestrator-authored report — by setting
    ``blocked`` and a ``blocked_on`` that names the stuck products. The Critic's
    own ``blocked`` (a Critic-level blocker) is preserved; the exhaustion note
    appends to ``blocked_on``.

    The stuck set is the completion gate's own predicate
    (``unapproved_products_for_target``), read with this round as
    ``pending_round`` because the judgments it just closed are stamped after
    this runs. A round that judged nothing therefore still trips the cap on the
    products standing unapproved from earlier rounds, and the cap can never
    block a loop the gate would complete.
    """
    role_set = brief.get("role_set")
    round_value = brief.get("round")
    target_id = brief.get("target_id")
    if not isinstance(role_set, str) or not backend._role_set_is_critic(role_set):
        return
    if not isinstance(round_value, int) or not target_id:
        return

    max_rounds = _budget_last_round(backend, brief)
    if max_rounds is None:
        return

    config = backend.store.load_config() if hasattr(backend.store, "load_config") else {}
    workflow_cfg = config.get("workflow") or {}
    verdict_threshold = workflow_cfg.get("verdict_threshold") or "WARNING"
    stuck = backend.store.unapproved_products_for_target(
        target_id=str(target_id),
        critic_role_set=role_set,
        verdict_threshold=verdict_threshold,
        revision=brief.get("revision"),
        pending_round=round_value,
    )
    if not stuck:
        return

    note = (
        f"Round cap reached ({round_value + 1}/{max_rounds}); not APPROVED: "
        + _bounded_labels([_card_ref(ref) for ref in stuck])
    )
    payload["blocked"] = True
    existing = payload.get("blocked_on")
    payload["blocked_on"] = f"{existing} {note}".strip() if existing else note


def _report_is_incomplete(payload: Mapping[str, Any]) -> bool:
    """True when any success/failure checklist item is not ``checked=True``.

    An unchecked item has already passed the contract by carrying a ``reason``;
    this derived flag lets the orchestrator's decision view surface that the
    report is incomplete without reading every checklist item.
    """
    for field in ("success_criteria", "failure_modes"):
        items = payload.get(field)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, Mapping) and item.get("checked") is not True:
                return True
    return False


def _report_is_blocked(payload: Mapping[str, Any]) -> bool:
    """Caller-set report-level ``blocked`` OR any checklist item ``blocked=True``.

    This is two of the three blocker sources; the third — mechanical round-cap
    exhaustion — is OR'd in afterwards by :func:`_mark_round_exhaustion_blocker`.
    The single derived top-level ``blocked`` is what the orchestrator dashboard
    (``list_blockers`` / ``workflow.get_status``) reads. Mere incompleteness is
    *not* a blocker: an item that is merely unchecked-with-reason does not count.
    """
    if payload.get("blocked") is True:
        return True
    for field in ("success_criteria", "failure_modes"):
        items = payload.get(field)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, Mapping) and item.get("blocked") is True:
                return True
    return False


def _report_has_guidance_candidates(payload: Mapping[str, Any]) -> bool:
    """True when the report carries any ``proposed_guidance_entries``.

    The orchestrator routes lesson candidates with ``guidance.propose``; this
    derived flag surfaces in the decision view so the orchestrator knows to pull
    ``full=true`` and harvest them, without reading every report's full payload.
    """
    candidates = payload.get("proposed_guidance_entries")
    return isinstance(candidates, list) and len(candidates) > 0


@mcp_tool(
    tool_id="comm.write_report",
    namespace="comm",
    classification="communication",
    signature=tool_signature(
        required_param("payload", dict[str, Any]),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        "Write a standardized round-report tied to the active brief; the "
        "dispatch identity, derived flags, artifact list and round commit are "
        "backend-filled from the brief and the run (see below). Requires an "
        "active brief (call comm.get_brief first). `summary` opens with two to "
        "four sentences for the reader of workflow.get_status; detail follows "
        "a line break. subagent_session_id is harness-filled; leave it unset. "
        "Payload contract:\n"
        + render_rules(WRITE_REPORT_CONTRACT)
    ),
)
@envelope_domain_errors(formatter="format_comm_write_report")
def write_report(
    backend: Any,
    *,
    payload: Mapping[str, Any],
    subagent_session_id: str | None = None,
) -> str:
    resolved = _resolve_active_brief(backend, subagent_session_id, "comm.write_report")
    brief = resolved.brief
    enforce(WRITE_REPORT_CONTRACT, payload, ctx=brief)

    # Read the recorded artifacts WITHOUT deleting them: validation below can
    # raise (e.g. a hook-recorded scratch file the agent later removed), and a
    # destructive read here would permanently lose the records — the retry would
    # then succeed with artifacts=[] and prenode→report provenance never links.
    # The rows read here are deleted by record_id only after the report row and
    # its artifact back-links are durable, at the end of this handler.
    # The bucket is keyed on the per-dispatch binding id — the injected
    # subagent id or the sequential path's ``seq:<uuid>`` — so this report can
    # only drain records this dispatch produced, never a crashed predecessor's.
    artifact_rows = backend.store.list_session_artifacts(
        resolved.binding_session_id
    )
    # Whether this dispatch's report carries the revision's file products,
    # decided once here and stamped on the row. A critic's brief carries the
    # directory to read the author's work, not to write into it, so a critic
    # runs no scan and its file entries, if any, are audit only.
    carries_products = _report_carries_products(backend, brief)
    # A Digester's notes sit in the paper folders, not in a directory of the
    # brief's: decided once here, for the scan below and the index after the
    # report's row is written.
    note_folders = (
        _catalogued_note_folders(backend)
        if _report_covers_notes(backend, brief)
        else {}
    )
    # The hook's records plus what it could not see: the scan of the dispatch's
    # own directories. Both go through one validation, so every `kind: file`
    # entry is relativised and hashed the same way, and the drop-vanished step
    # covers them alike. A file the scan passes over for another brief's
    # dispatch at work is logged once the report is written.
    passed_over: list[dict[str, str]] = []
    scanned_files = (
        _scan_dispatch_files(
            brief,
            backend,
            recorded={
                str(row.get("ref") or "")
                for row in artifact_rows
                if row.get("kind") == "file"
            },
            note_folders=note_folders,
            passed_over=passed_over,
        )
        if carries_products
        else []
    )
    resolved_artifacts, dropped_artifacts = _validate_artifacts_resolve(
        [*artifact_rows, *scanned_files], backend
    )
    artifacts: list[dict[str, Any]] = list(resolved_artifacts)

    # Add the dispatch's record directories (the cited audit trail) to artifacts
    # — one entry per dir carrying its file count, so the report cites the
    # immutable per-round dir rather than the mutable shared one, whatever wrote
    # into it. Dirs scanned off disk already exist, so no re-validation.
    scanned, empty_record_dirs, record_dir_errors = _scan_record_dir_artifacts(brief, backend)
    artifacts.extend(scanned)

    # Ahead of every write: a Critic's complete, unblocked closing report cannot
    # land while a product of the revision carries no standing verdict at that
    # product's current content. It cannot be a WRITE_REPORT_CONTRACT rule —
    # ``Rule.check`` sees only ``(payload, brief)``, and ``enforce`` runs before
    # the artifacts are read at all.
    _refuse_unjudged_products(backend, brief, payload)

    enriched_payload = dict(payload)
    enriched_payload["role_set"] = brief["role_set"]
    enriched_payload["brief_id"] = brief["id"]
    if brief.get("target_id") is not None:
        enriched_payload["target_id"] = brief["target_id"]
    if brief.get("round") is not None:
        enriched_payload["round"] = brief["round"]
    enriched_payload["report_uid"] = str(uuid.uuid4())
    enriched_payload["artifacts"] = artifacts
    enriched_payload["carries_products"] = carries_products
    enriched_payload["incomplete"] = _report_is_incomplete(payload)
    # Derive the top-level blocked = caller-set OR any-item-blocked, then let the
    # exhaustion marker OR in the mechanical (source-2) case on top.
    enriched_payload["blocked"] = _report_is_blocked(payload)
    enriched_payload["has_guidance_candidates"] = _report_has_guidance_candidates(payload)
    _stamp_attribution_metadata(enriched_payload, resolved)
    _mark_round_exhaustion_blocker(backend, brief, enriched_payload)

    # A report is uniquely identified by the brief it answers (option B): the
    # upsert keys on brief_id, not the (target_id, revision, round, role_set)
    # tuple. target_id/revision/round are still stored (denormalized immutable
    # snapshots from the brief) for target-scoped reads and the revision guard, but the
    # correlation authority is brief_id — so a bumped target's fresh-loop report
    # never collides with a prior loop's report.
    role_set = brief["role_set"]
    round_value = brief.get("round")
    target_id = brief.get("target_id")
    revision = brief.get("revision")
    closing = isinstance(round_value, int) and backend._role_set_is_critic(role_set)
    with backend.store.atomic_write_batch(expected=(ValidationError,)) as conn:
        backend.store.require_live_brief(brief["id"], conn=conn)
        if closing and target_id:
            later = _later_review_round(
                backend, conn, target_id, revision, role_set, round_value, brief["id"],
            )
            if later is not None:
                label = backend.store.target_get(target_id, conn=conn)["label"]
                raise ValidationError(
                    f"Another key reported round {later} on this revision of target "
                    f"'{label}' after this Critic brief was written. "
                    f"The Orchestrator must brief the Critic again for a round above {later}."
                )
        result = backend.store.upsert_communication(
            kind="report",
            role_set=role_set,
            target_id=target_id,
            revision=revision,
            round=round_value,
            payload=enriched_payload,
            brief_id=brief["id"],
        )
        if closing:
            backend.store.close_round_judgments(
                critic_role_set=role_set,
                round=round_value,
                target_id=target_id,
                revision=revision,
                report_id=result["id"],
            )
    _backlink_artifacts_to_report(backend, artifacts, report_id=result["id"])
    # A note no hook indexed gets its `paper_notes` row here, a note at a time.
    # The report's row is written before this step, and the step's failure
    # never reaches the caller: a note that cannot be indexed is logged and
    # passed over.
    if note_folders:
        _index_unrecorded_notes(backend, brief, artifacts, note_folders=note_folders)
    # The artifact records are folded into the durable report row (and its
    # back-links) above; only now are they deleted — by record_id, so a record
    # inserted since the read (never validated, never attached) survives for the
    # next report. Any raise before this point leaves every record intact and a
    # retry re-reads them. The sequence spans separate transactions on
    # purpose: every failure window errs toward KEEPING records, and a crash
    # after the report is durable but before this delete converges on retry —
    # the report upsert keys on the brief and the provenance back-link is
    # write-once, so re-running folds the same records and completes the
    # delete.
    backend.store.delete_session_artifact_records(
        [row["record_id"] for row in artifact_rows]
    )
    # A Critic report closes the round: snapshot the round's author-written work
    # and stamp the commit SHA on the author report for completion-time tagging.
    # Runs AFTER the store writes above, so it
    # is outside any SQLite transaction (it shells out to git). Best-effort.
    if isinstance(role_set, str) and backend._role_set_is_critic(role_set):
        _auto_commit_round(backend, brief)
    # A record-bearing dispatch (Calculator/Coder author or critic)
    # whose record dir holds no files left its report's audit trail empty. Warn the
    # author at point of use (return string) and log it; not a report payload flag —
    # an authoring-quality nudge, not a workflow-routing signal.
    # A hook-recorded file the round deleted before reporting is dropped from
    # the list rather than refused. Tell the author at point of use (return
    # string, below) and log it: the record is the audit trail, so what left it
    # is worth a line in the daemon log even though nothing failed.
    for dropped in dropped_artifacts:
        backend.logger.warning(
            "comm",
            "artifact_dropped",
            (
                "Hook-recorded artifact is no longer on disk; dropped from the report."
                if dropped["reason"] == "absent"
                else dropped["note"]
            ),
            context={
                "role_set": brief.get("role_set"),
                "brief_id": brief.get("id"),
                "index": dropped["index"],
                "ref": dropped["ref"],
                "path": dropped["path"],
                "reason": dropped["reason"],
            },
        )
    # A file kept from this report by another dispatch's record: the line that
    # finds a binding whose end never arrived.
    for shielded in passed_over:
        # The daemon-log line for a file the scan passes over for a peer's record
        backend.logger.info(
            "comm",
            "artifact_passed_over_for_peer",
            "File left out of the report: the file tool of a dispatch at work on "
            "another brief recorded it.",
            context={
                "role_set": brief.get("role_set"),
                "brief_id": brief.get("id"),
                "ref": shielded["ref"],
                "peer_session_id": shielded["session_id"],
            },
        )
    warning = _record_dir_warning(empty_record_dirs)
    if warning:
        backend.logger.warning(
            "comm",
            "empty_record_dir",
            "Record-bearing dispatch wrote no files to its record directory.",
            context={
                "role_set": brief.get("role_set"),
                "brief_id": brief.get("id"),
                "record_dirs": empty_record_dirs,
            },
        )
    record_dir_warnings = []
    for path, error in record_dir_errors:
        message = f"The record directory scan could not access {path!r} ({inspection_reason(error)})."
        record_dir_warnings.append(message)
        backend.logger.warning(
            "comm", "record_dir_inaccessible", message,
            context={"brief_id": brief.get("id"), "path": path},
        )
    carried_note = _carried_failing_prenodes_warning(backend, brief, enriched_payload)
    return backend.formatting.format_comm_write_report(
        result,
        warnings=[
            text
            for text in (
                *(dropped["note"] for dropped in dropped_artifacts),
                *record_dir_warnings,
                warning,
                carried_note,
            )
            if text
        ],
    )


# How many labels a point-of-write note names before it elides the rest: the
# product refs a report's write names, in its refusal and its notes, and the
# node labels of a brief's Curator repair warning.
_NOTE_LABEL_LIMIT = 6


def _bounded_labels(labels: Sequence[str]) -> str:
    """``ref, ref, …`` capped at :data:`_NOTE_LABEL_LIMIT`, with a
    ``(+N more)`` remainder marker — a target can carry dozens of products, a
    brief can name dozens of nodes, and the note has to stay readable."""
    shown = ", ".join(str(label) for label in labels[:_NOTE_LABEL_LIMIT])
    remainder = len(labels) - _NOTE_LABEL_LIMIT
    return f"{shown} (+{remainder} more)" if remainder > 0 else shown


def _carried_failing_prenodes_warning(
    backend: Any, brief: Mapping[str, Any], payload: Mapping[str, Any]
) -> str | None:
    """The note an Author's round-closing report earns for the failing prenodes it
    carried forward untouched, or ``None`` when it carried none.

    The stale tombstone: an open current-revision prenode whose standing
    verdict, the latest closed-round one whichever Critic cast it, fails the
    threshold, and which this round neither created nor edited. Prenodes this round minted and prenodes this round revised
    are deliberately out — the author acted on those, and the round's own critic
    round has not judged them yet. What is left is the set the author is carrying
    forward with a failure standing against it and no work done on it, which is
    the set that silently holds the completion gate for the rest of the loop.

    The round's boundary is its own brief's ``created_at``: ``nodes`` carries no
    round column, so the brief row — immutable, and the artifact that opened the
    round — is what the store can answer both "created this round" and "edited
    this round" against.
    """
    role_set = brief.get("role_set")
    target_id = brief.get("target_id")
    round_opened_at = brief.get("created_at")
    if not isinstance(role_set, str) or not target_id or not round_opened_at:
        return None
    if not isinstance(brief.get("round"), int):
        return None
    if backend._role_set_is_critic(role_set):
        return None
    critic_role_set = backend._critic_role_set_for_author(role_set)
    if not critic_role_set:
        return None
    carried = backend.untouched_failing_open_prenodes(
        target_id, critic_role_set, since=str(round_opened_at)
    )
    if not carried:
        return None
    count = len(carried)
    if count == 1:
        head = "1 open prenode carries a failing verdict and was"
        tail = "It is failing and should"
    else:
        head = f"{count} open prenodes carry a failing verdict and were"
        tail = "Each is failing and should"
    return (
        f"{head} neither created nor edited this round: {_bounded_labels(carried)}. "
        f"{tail} either be updated to be correct — if it is part of the final "
        "deliverable to be judged — or explicitly marked abandoned."
    )


def _record_dir_warning(empty_record_dirs: list[str]) -> str | None:
    """The point-of-use audit-capture warning, or None when every record dir has
    files. Names each empty record dir (a dual-family dispatch has two)."""
    if not empty_record_dirs:
        return None
    dirs = ", ".join(f"`{d}`" for d in empty_record_dirs)
    return (
        f"no files under your record_directory ({dirs}) — the evidence your report "
        "cites must exist there; run your derivation as a script that writes to it "
        "rather than an inline evaluation."
    )


def _stamped_family_dirs(
    root: Path, family: str, want: tuple[str, int]
) -> list[str] | None:
    """The project-relative paths of the directories under ``root/family``
    whose stamp reads ``want``, or ``None`` where the family root or one of
    its entries cannot be inspected (:func:`path_kind`): that family is then
    left out of the round's commit, and the rest of the reach is committed."""
    family_root = root / family
    found = path_kind(family_root)
    if found.kind == UNREADABLE_KIND:
        return None
    if not found.is_dir:
        return []
    try:
        entries = sorted(family_root.iterdir())
    except OSError:
        return None
    paths: list[str] = []
    for entry in entries:
        entry_kind = path_kind(entry)
        if entry_kind.kind == UNREADABLE_KIND:
            return None
        if entry_kind.is_dir and _read_target_stamp(entry) == want:
            paths.append(entry.relative_to(root).as_posix())
    return paths


def _auto_commit_round(backend: Any, critic_brief: Mapping[str, Any]) -> None:
    """Commit the round's author-written work when a Critic report closes a round.

    Reach (the round's tracked files), by role family:
    - Calculator/Coder: the per-(target, revision) ``shared_directory`` at the
      project root (``calculations/<label>.<rev>/`` / ``code/<label>.<rev>/``,
      located by its hidden identity stamp, not its name) — hook-independent and
      complete (captures Bash-created files the artifact hook never records).
    - Writer/Digester: the author report's ``artifacts`` (``kind=='file'``), since
      ``write-up/`` and ``literature/<folder>/`` are not per-target dirs.

    Correlation: the resulting SHA is stamped on the **author** report row
    (``payload_json.git_commit``), which the daemon reads at target completion to
    tag. Best-effort throughout; every failure is swallowed so it can never break
    ``comm.write_report``."""
    try:
        from ..capabilities.git import git_commit_paths

        target_id = critic_brief.get("target_id")
        author_report_id = (critic_brief.get("payload") or {}).get("author_report_id")
        if not target_id:
            return
        root = backend.paths.root
        add_paths: list[str] = []

        # Calc/Coder shared dirs for this (target, revision), located by the hidden
        # identity stamp (the dir is named by label and a human may rename it, so a
        # name glob would miss a renamed dir; the stamp is authoritative).
        revision = int(critic_brief.get("revision") or 0)
        for family in ("calculations", "code"):
            family_paths = _stamped_family_dirs(
                root, family, (str(target_id), revision)
            )
            if family_paths is not None:
                add_paths.extend(family_paths)

        # Writer/Digester (and any other) file artifacts from the author report.
        author_report = None
        if author_report_id:
            try:
                author_report = backend.store.get_communication(author_report_id)
            except Exception:
                author_report = None
        if author_report is not None:
            for entry in (author_report.get("payload") or {}).get("artifacts") or []:
                if isinstance(entry, Mapping) and entry.get("kind") == "file" and entry.get("ref"):
                    add_paths.append(str(entry["ref"]))

        if not add_paths:
            return
        label = target_id
        try:
            label = backend.store.target_get(str(target_id)).get("label") or target_id
        except Exception:
            pass
        reach = sorted(set(add_paths))
        message = f"chore(openphysics): {label} round {critic_brief.get('round')}"
        result = git_commit_paths(
            backend.paths, message=message, add_paths=reach, logger=backend.logger
        )
        status = result.get("status") if isinstance(result, Mapping) else None
        commit = result.get("commit") if isinstance(result, Mapping) else None
        if not commit and status == "nothing_to_commit":
            # The author already committed this round's work by hand. Anchor the
            # completion tag on the newest commit that touched
            # the reach paths, so tagging still has a target.
            commit = _newest_commit_touching(backend, reach)
        if commit and author_report_id:
            backend.store.set_report_git_commit(author_report_id, commit)
    except Exception:
        # Auto-commit is best-effort; a git problem never breaks report writing.
        return


def _newest_commit_touching(backend: Any, paths: list[str]) -> str | None:
    """The SHA of the newest commit that touched any of ``paths`` (git log -1).
    Used to anchor the completion tag when the round produced no fresh
    auto-commit because the author self-committed. ``None`` on any failure."""
    from ..capabilities.git import newest_commit_for_paths

    if not paths:
        return None
    return newest_commit_for_paths(backend.paths, reach=paths)


def _backlink_artifacts_to_report(
    backend: Any, artifacts: Sequence[Mapping[str, Any]], *, report_id: str
) -> None:
    """Back-fill ``provenance_report_id`` on prenode artifacts.

    Realistic workflow: subagent calls ``graph.store_prenode`` while working (no
    report id yet), then ``comm.write_report`` at the end. The prenode's
    ``nodes.provenance_report_id`` is NULL until this back-link runs; the link is
    one-way idempotent (a prenode already carrying a report id keeps it).

    Judgment closure is no longer handled here — ``comm.write_report`` closes a
    Critic round's judgments reliably via ``close_round_judgments`` (scoped on the
    brief's ``(critic_role_set, round, target_id)``), not via best-effort artifact
    attribution.
    """

    for entry in artifacts:
        kind = entry.get("kind")
        ref = entry.get("ref")
        if not isinstance(ref, str) or not ref:
            continue
        if kind == "prenode":
            backend.store.backfill_provenance_report_id(label=ref, report_id=report_id)


# Payload fields the orchestrator routes on. ``incomplete``, ``blocked``, and
# ``has_guidance_candidates`` are backend-derived flags — each tells the
# orchestrator a report carries something (unchecked items, a blocker, lesson
# candidates) worth a ``full=true`` pull, without carrying the detail in the
# compact decision view. The rest of the payload (checklists, suggested_diff,
# blocker-handoff fields, the candidate entries themselves) is omitted from the
# default read and fetched with full=true.
_REPORT_DECISION_FIELDS: tuple[str, ...] = (
    "summary",
    "open_questions",
    "blocked",
    "blocked_on",
    "incomplete",
    "has_guidance_candidates",
)


def _require_communication_kind(row: Mapping[str, Any], row_id: str, expected: str) -> None:
    kind = row["kind"]
    if kind == expected:
        return
    if kind in {"brief", "report"}:
        raise ValidationError(f"{row_id!r} names a {kind}. Use comm.get_{kind} to read it.")
    raise ValidationError(f"{row_id!r} names a {kind}. Supply a {expected} id.")


@mcp_tool(
    tool_id="comm.get_report",
    namespace="comm",
    classification="communication",
    signature=tool_signature(
        required_param("report_id", str),
        optional_param("full", bool, False),
    ),
    description=(
        "Retrieve a report row by id. By default the payload is the "
        "decision view (summary, open_questions, blocked, incomplete) — enough "
        "to route the next action. Pass full=true for the entire payload "
        "(checklists with each unticked item's reason, suggested_diff, "
        "blocked-handoff detail) when a decision needs it."
    ),
)
def get_report(backend: Any, *, report_id: str, full: bool = False) -> str:
    result = backend.store.get_communication(report_id)
    _require_communication_kind(result, report_id, "report")
    if not full and isinstance(result, Mapping):
        payload = result.get("payload")
        if isinstance(payload, Mapping):
            trimmed = {k: payload[k] for k in _REPORT_DECISION_FIELDS if k in payload}
            # The diff body is a full-read field; the decision view signals it
            # exists so the reader knows a full read is worth the tokens.
            if payload.get("suggested_diff"):
                trimmed["has_suggested_diff"] = True
            result = {**result, "payload": trimmed}
    return backend.formatting.format_comm_get_report(result)


@mcp_tool(
    tool_id="comm.dismiss_report",
    namespace="comm",
    classification="communication",
    signature=tool_signature(
        required_param("report_id", str),
        required_param("reason", str),
    ),
    description=(
        "Dismiss a targetless blocked or incomplete report from the Act-now "
        "surfaces, recording the user's decision that it needs no further "
        "action. Targetless only: a targeted report retires through its "
        "target's own lifecycle (accept_incomplete, resume, accept-blocked, "
        "completion). Commit this only for a decision the user has actually "
        "made. Refuses (``{ok:false, errors:[...]}``) unless ``report_id`` "
        "names a report row with no target whose payload is blocked or "
        "incomplete and not yet dismissed."
    ),
)
@envelope_domain_errors(formatter="format_comm_dismiss_report")
def dismiss_report(backend: Any, *, report_id: str, reason: str) -> str:
    result = backend.store.dismiss_targetless_report(
        report_id, reason=reason, actor="agent"
    )
    return backend.formatting.format_comm_dismiss_report(result)


@mcp_tool(
    tool_id="comm.judge_prenode",
    namespace="comm",
    classification="prenode_specific",
    signature=tool_signature(
        required_param("label", str),
        required_param("hash", str),
        required_param("verdict", str),
        required_param("feedback", str),
        optional_param("suggested_diff", str | None),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        f"Record one Critic verdict ({VERDICT.choices()}) on a prenode: label is "
        "its draft handle and hash is the prenode hash you were served with it. "
        "The verdict is refused when the prenode's hash no longer matches — "
        "re-read it and judge again. "
        "subagent_session_id is harness-filled; leave it unset."
    ),
)
@envelope_domain_errors(formatter="format_comm_judge_prenode")
def judge_prenode(
    backend: Any,
    *,
    label: str,
    hash: str,
    verdict: str,
    feedback: str,
    suggested_diff: str | None = None,
    subagent_session_id: str | None = None,
) -> str:
    resolved = _resolve_active_brief(backend, subagent_session_id, "comm.judge_prenode")
    _refuse_foreign_prenode(backend, resolved.brief, label)
    result = _record_judgment(
        backend,
        resolved,
        product_kind="prenode",
        product_ref=label,
        hash=hash,
        verdict=verdict,
        feedback=feedback,
        suggested_diff=suggested_diff,
    )
    return backend.formatting.format_comm_judge_prenode(result)


@mcp_tool(
    tool_id="comm.judge_file",
    namespace="comm",
    classification="communication",
    signature=tool_signature(
        required_param("path", str),
        required_param("hash", str),
        required_param("verdict", str),
        required_param("feedback", str),
        optional_param("suggested_diff", str | None),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        f"Record one Critic verdict ({VERDICT.choices()}) on a file product: path "
        "is the project-relative path of a write-up section, a literature note, "
        "or the author's code directory; hash is the product hash you were served "
        "with it, or `deleted` for one on your worklist that no longer exists. "
        "The verdict is refused when the product's hash no longer "
        "matches — re-read it and judge again. "
        "subagent_session_id is harness-filled; leave it unset."
    ),
)
@envelope_domain_errors(formatter="format_comm_judge_file")
def judge_file(
    backend: Any,
    *,
    path: str,
    hash: str,
    verdict: str,
    feedback: str,
    suggested_diff: str | None = None,
    subagent_session_id: str | None = None,
) -> str:
    resolved = _resolve_active_brief(backend, subagent_session_id, "comm.judge_file")
    kind, ref = _resolve_file_product(backend, resolved.brief, path)
    result = _record_judgment(
        backend,
        resolved,
        product_kind=kind,
        product_ref=ref,
        hash=hash,
        verdict=verdict,
        feedback=feedback,
        suggested_diff=suggested_diff,
    )
    return backend.formatting.format_comm_judge_file(result)


@mcp_tool(
    tool_id="comm.judge_target_completion",
    namespace="comm",
    classification="communication",
    signature=tool_signature(
        required_param("hash", str),
        required_param("verdict", str),
        required_param("feedback", str),
        optional_param("suggested_diff", str | None),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        f"Record your Critic verdict ({VERDICT.choices()}) on the target completion: "
        "whether the whole work achieves the target's deliverables. hash is the "
        "target-completion hash your worklist served. Independent of the product "
        "verdicts — say "
        "whether the deliverables would be achieved once the individual findings "
        "are fixed. The verdict is refused when the hash no longer matches — "
        "re-read the worklist and judge again. "
        "subagent_session_id is harness-filled; leave it unset."
    ),
)
@envelope_domain_errors(formatter="format_comm_judge_target_completion")
def judge_target_completion(
    backend: Any,
    *,
    hash: str,
    verdict: str,
    feedback: str,
    suggested_diff: str | None = None,
    subagent_session_id: str | None = None,
) -> str:
    resolved = _resolve_active_brief(
        backend, subagent_session_id, "comm.judge_target_completion"
    )
    brief = resolved.brief
    target_id = brief.get("target_id")
    role_set = brief.get("role_set")
    # No ref: the brief names the target. Without one there is no whole work to
    # judge, so the refusal mirrors `comm.judge_file`'s.
    if not target_id or not isinstance(role_set, str) or not role_set:
        raise ValidationError(
            "comm.judge_target_completion needs a target-bound critic brief; "
            "this dispatch has none."
        )
    result = _record_judgment(
        backend,
        resolved,
        product_kind="target_completion",
        product_ref=str(target_id),
        hash=hash,
        verdict=verdict,
        feedback=feedback,
        suggested_diff=suggested_diff,
    )
    return backend.formatting.format_comm_judge_target_completion(result)


@mcp_tool(
    tool_id="comm.get_judgments",
    namespace="comm",
    classification="communication",
    signature=tool_signature(
        optional_param("target_label", str | None),
        optional_param("ref", str | None),
        optional_param("subagent_session_id", str | None),
    ),
    description=(
        "Read the Critic's standing verdicts on a target's products: for each "
        "prenode, file, code directory and the target completion, the latest "
        "verdict, its feedback and suggested diff in full, and whether it still "
        "counts. A bound session reads its own target and leaves target_label "
        "unset; a main passes target_label. ref narrows to one product. "
        "subagent_session_id is harness-filled; leave it unset."
    ),
)
def get_judgments(
    backend: Any,
    *,
    target_label: str | None = None,
    ref: str | None = None,
    subagent_session_id: str | None = None,
) -> str:
    """The standing judgments on a target's products, bodies in full.

    The read half of the judgment channel: the Author's brief carries its own
    products' feedback and diff, and this serves them when the brief was
    compacted — and serves a main the verdicts on a target it holds no brief
    for, which is where a blocked target's cause is read.

    Prenode rows are served only to a caller whose composed grant holds
    ``graph.get_prenode``: a prenode's judgment quotes the prenode, so access is
    limited by the composed grant rather than by classifying the judgment rows.
    An unresolvable grant withholds them, as does an unbound caller the store
    does not hold as a main thread — including a subagent that reaches this tool
    before its ``comm.get_brief`` (:func:`_serves_prenode_rows`).
    """
    resolved = backend.resolve_active_brief(subagent_session_id)
    brief = None if resolved is None else resolved[0]
    role_set = None if brief is None else brief.get("role_set")
    target_id = _judgments_target(backend, brief, target_label)
    target = backend.store.target_get(target_id)
    revision = backend._current_target_revision(target_id)
    label = str(target.get("label") or target_id)

    keys = backend.store.critic_role_sets_for_target(
        target_id=target_id, revision=revision
    )
    # Each product carries one standing verdict labeled with the key that cast
    # it. The Critic key here selects no row.
    rows = (
        backend._open_product_approval_rows(target_id, keys[0], revision=revision)
        if keys else []
    )

    # Withhold before narrowing, so a caller naming a ref it may not read is
    # refused exactly as it would be for a ref that does not exist. Narrowing
    # first would answer "that one is withheld" for a real prenode and "no such
    # product" for anything else — an existence side channel.
    # `withheld` is therefore over the enumeration, not over what the narrowing
    # kept: it says this caller is not served prenode rows, which is true of the
    # call however it was narrowed.
    withheld = False
    include_prenodes = _serves_prenode_rows(
        backend,
        bound=brief is not None,
        role_set=role_set,
        subagent_session_id=subagent_session_id,
    )
    if not include_prenodes:
        kept = [row for row in rows if row["kind"] != "prenode"]
        withheld = len(kept) != len(rows)
        rows = kept

    if ref is not None and str(ref).strip():
        needle = _normalize_judgment_ref(backend, str(ref).strip())
        narrowed = [row for row in rows if row["ref"] == needle]
        if not narrowed:
            raise ValidationError(f"{ref} is no product of \"{label}\"")
        rows = narrowed

    rendered_rows = []
    for row in rows:
        standing = row["standing"] or {}
        rendered_rows.append({
            "kind": row["kind"],
            "ref": row["ref"],
            "label": standing.get("node_label_snapshot") or row["ref"],
            "critic_role_set": standing.get("critic_role_set"),
            "verdict": standing.get("verdict"),
            "round": standing.get("round"),
            "counts": row["counts"],
            "vanished": row["vanished"],
            "judged_deletion": standing.get("judged_hash") == product_hash.DELETED,
            "feedback": standing.get("feedback"),
            "suggested_diff": standing.get("suggested_diff"),
            "changed_since": _product_lapse_detail(
                backend, target_id, revision, row, include_prenodes=include_prenodes,
            ),
        })
    return backend.formatting.format_comm_get_judgments(
        {
            "target": {"id": target_id, "label": label, "revision": revision},
            "rows": rendered_rows,
            "withheld": withheld,
        }
    )


def _judgments_target(
    backend: Any, brief: Mapping[str, Any] | None, target_label: str | None
) -> str:
    """The target ``comm.get_judgments`` reads, from the binding or the argument.

    A bound session reads its brief's target and may name it, but no other: the
    brief is what scopes a dispatch. A main names the target it is asking about.
    """
    named = str(target_label).strip() if target_label is not None else ""
    bound = str((brief or {}).get("target_id") or "")
    if bound:
        if named and backend.resolve_target(named) != bound:
            raise ValidationError(
                f"a bound session reads its brief's target, "
                f"\"{_target_label(backend, bound)}\"; leave target_label unset"
            )
        return bound
    if not named:
        raise ValidationError("target_label is required outside a dispatch")
    return backend.resolve_target(named)


def _serves_prenode_rows(
    backend: Any,
    *,
    bound: bool,
    role_set: Any,
    subagent_session_id: str | None,
) -> bool:
    """Whether this caller is served the prenode rows.

    A **bound** caller is served them when its composed grant holds the tool the
    rows' bodies belong to; an unresolvable grant withholds.

    An **unbound** caller is served them only when its session id is one the
    store holds as a main thread (``session_kind='main'``, written by the
    identity hooks). Boundness is what the branch can test, not the shape of the
    id: a subagent that reaches this tool before its ``comm.get_brief`` has no
    binding either, and reading its lack of one as main-ness would hand a Writer
    verdicts its grant does not permit it to read. A caller with no session id
    at all is withheld them too.

    Withheld is the fail-closed answer everywhere, because the rows quote
    prenode content rather than pointing at it.
    """
    if bound:
        if not isinstance(role_set, str) or not role_set:
            return False
        grant = backend.role_set_tool_grant(role_set)
        return grant is not None and _WORKLIST_READ_TOOL in grant
    if not isinstance(subagent_session_id, str) or not subagent_session_id:
        return False
    return bool(backend.store.is_main_session(subagent_session_id))


def _normalize_judgment_ref(backend: Any, ref: str) -> str:
    """One product ref in the spelling the ledger stores it under.

    The three forms a product is addressed by: a ``draft:`` handle, a
    project-relative posix path, and the literal ``target-completion``.
    """
    from ..common import normalize_draft_handle
    from ..store.product_judgments import TARGET_COMPLETION_REF, normalize_product_ref

    if ref.lower().startswith("draft:"):
        return normalize_draft_handle(ref.split(":", 1)[1])
    if ref == TARGET_COMPLETION_REF:
        return ref
    relative = _project_relative(backend.paths.root, ref)
    if relative is None:
        raise ValidationError(
            f"`{ref}` is outside the project; a product path is project-relative."
        )
    return normalize_product_ref(relative)


def _refuse_foreign_prenode(
    backend: Any, brief: Mapping[str, Any], label: str
) -> None:
    """Refuse a handle whose prenode belongs to a target other than the brief's.

    The write-time ownership check ``comm.judge_file`` and
    ``comm.judge_target_completion`` already make and this tool lacked: a critic
    holding one target's brief could name any handle in the project, and the row
    it wrote carried that brief's target and revision. A prenode's target never
    moves between real targets, so the two must agree.
    """
    target_id = brief.get("target_id")
    if not target_id:
        return
    try:
        record = backend.store.get_prenode(label)
    except NotFoundError:
        # No such handle: `judge_product` raises the ledger's own refusal.
        return
    owner = record.origin_target_id
    if owner is not None and str(owner) == str(target_id):
        return
    handle = record.draft_handle
    brief_label = _target_label(backend, str(target_id))
    if owner is None:
        raise ValidationError(
            f"{handle} belongs to no target; this brief's target is "
            f"\"{brief_label}\""
        )
    raise ValidationError(
        f"{handle} belongs to \"{_target_label(backend, str(owner))}\", not "
        f"this brief's target"
    )


def _target_label(backend: Any, target_id: str) -> str:
    """A target's label for a refusal, falling back to its id."""
    try:
        return str(backend.store.target_get(target_id).get("label") or target_id)
    except Exception:
        return target_id


def _resolve_file_product(
    backend: Any, brief: Mapping[str, Any], path: str
) -> tuple[str, str]:
    """The ``(kind, ref)`` ``path`` names, refusing anything that is no product
    of this brief's ``(target, revision)``.

    A mistyped path cannot mint a phantom product: the ref must be one the
    revision actually produced — a ``kind: file`` entry of its author reports
    under a judged location, or one of the brief's directory refs — or, for a
    withdrawn one, a ref a Critic already judged in this revision.

    An absolute path is relativised first, the way the write path relativises a
    hook record: a Critic reading an absolute path off its own tooling would
    otherwise be refused a product that exists.
    """
    from ..store.product_judgments import normalize_product_ref, product_for_path

    relative = _project_relative(backend.paths.root, str(path))
    if relative is None:
        raise ValidationError(
            f"`{path}` is outside the project; a product path is "
            f"project-relative."
        )
    classified = product_for_path(normalize_product_ref(relative))
    if classified is None:
        raise ValidationError(
            f"{path!r} is not a judged product location. A file product is a "
            f"write-up section, a literature note, or the author's code "
            f"directory."
        )
    kind, ref = classified
    target_id = brief.get("target_id")
    role_set = brief.get("role_set")
    if not target_id or not isinstance(role_set, str):
        raise ValidationError(
            "comm.judge_file needs a target-bound critic brief; this dispatch "
            "has none."
        )
    known = {
        row["ref"]
        for row in backend._open_product_approval_rows(
            str(target_id), role_set, revision=brief.get("revision")
        )
        if row["kind"] in ("file", "directory")
    }
    if ref not in known:
        raise ValidationError(
            f"{ref!r} is no product of this target revision. Judge the products "
            f"your brief's worklist names."
        )
    return kind, ref


def _record_judgment(
    backend: Any,
    resolved: _ResolvedBrief,
    *,
    product_kind: str,
    product_ref: str,
    hash: str,
    verdict: str,
    feedback: str,
    suggested_diff: str | None,
) -> dict[str, Any]:
    """The shared write behind the judgment tools.

    ``critic_role_set`` is filled from the active brief's recipient role per the
    report field-fill rules. ``report_id`` (FK to the round-summary report) is
    filled by ``comm.write_report`` when it back-references the judgments it
    summarizes; here the column is left NULL.
    """
    brief = resolved.brief
    result = backend.store.judge_product(
        product_kind=product_kind,
        product_ref=product_ref,
        hash=hash,
        critic_role_set=brief["role_set"],
        verdict=verdict,
        feedback=feedback,
        round=brief.get("round"),
        target_id=brief.get("target_id"),
        revision=brief.get("revision"),
        brief_id=brief["id"],
        suggested_diff=suggested_diff,
        report_id=None,
        session_id=resolved.stamp_session_id,
    )
    if isinstance(result, dict):
        judgment_id = result.get("judgment_id")
        if judgment_id:
            # Keyed on the per-dispatch binding id: this judgment record
            # can only be drained by this dispatch's own write_report.
            backend.store.record_session_artifact(
                subagent_session_id=resolved.binding_session_id,
                artifact_kind="judgment",
                artifact_ref=str(judgment_id),
            )
        result = dict(result)
        result["_attribution_layer"] = resolved.attribution_layer
    return result


@mcp_tool(
    tool_id="comm.search",
    namespace="comm",
    classification="workflow_read",
    signature=tool_signature(
        optional_param("target_label", str | None),
        optional_param("role_set", str | None),
        optional_param("kind", CommunicationsKind | None),
        optional_param("since", str | None),
        optional_param("until", str | None),
        optional_param("substring", str | None),
        optional_param("limit", int, 50),
    ),
    description=(
        "Search briefs and reports by target / role_set / kind / time range / "
        "substring; returns header rows (id, kind, target, round, role_set, "
        "and the first 200 characters of the summary, a cut marked with what "
        "it leaves out). Bodies are fetched via comm.get_brief / "
        "comm.get_report. substring matches the payload text literally "
        "(wildcards are not interpreted). Use this to recover a prior brief or "
        "report from a partial description when its id is not in context. "
        "limit defaults to 50 and is capped at 500; when more rows match than "
        "are shown the result reports the true total and marks itself truncated "
        "(narrow the filters to see the rest)."
    ),
)
def search(
    backend: Any,
    *,
    target_label: str | None = None,
    role_set: str | None = None,
    kind: CommunicationsKind | None = None,
    since: str | None = None,
    until: str | None = None,
    substring: str | None = None,
    limit: int = 50,
) -> str:
    target_id = backend.resolve_target(target_label) if target_label is not None else None
    rows = backend.search_communications(
        target_id=target_id,
        role_set=role_set,
        kind=kind,
        since=since,
        until=until,
        substring=substring,
        limit=limit,
    )
    total = backend.store.count_communications(
        target_id=target_id,
        role_set=role_set,
        kind=kind,
        since=since,
        until=until,
        substring=substring,
    )
    return backend.formatting.format_comm_search(
        {
            "ok": True,
            "results": rows,
            "count": len(rows),
            "total": total,
            "truncated": total > len(rows),
        }
    )
