"""Change-log audit operations.

Owns the `change_log` table: append-only audit of node/target mutations
with session/turn attribution. Other mixins call `self._log_change(...)`
and `self._log_target_change(...)` to record their own writes; this
mixin owns the read APIs (`get_change_log`, `get_blame`, diff helpers).
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from typing import Any, Mapping, Sequence
from uuid import uuid4

from ..common import Actor, utc_now
from ._internal import ATTRIBUTION_SEVERITY, new_uid

# A node body is the one payload value with no bound of its own, and nothing
# reads an edit's stored bodies back as text — the renders state the size and
# the audit panel names the field — so a content row keeps a head plus the
# length rather than two copies of the body per edit.
CONTENT_HEAD_CHARS = 120

_CHANGE_LOG_INSERT = """
INSERT INTO change_log (
    uid, session_id, turn_id, attribution_status, node_id,
    node_label_snapshot, cascade_id, cascade_anchor_label, target_kind,
    target_id, target_label_snapshot, operation, actor, author_user, field, old_value,
    new_value, reason, created_at
) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def _bounded_body(value: str | None) -> str | None:
    if value is None or len(value) <= CONTENT_HEAD_CHARS:
        return value
    return f"{value[:CONTENT_HEAD_CHARS]}… (+{len(value) - CONTENT_HEAD_CHARS} chars)"


#: The tail :func:`_bounded_body` leaves on a value it shortened.
_BOUNDED_BODY_MARKER = re.compile(r"… \(\+(\d+) chars\)$")


def bounded_body_length(value: str) -> int | None:
    """The length of the body ``value`` excerpts, ``None`` if it is whole.

    The marker carries the remainder past the head, so the body behind an
    excerpt measures the head plus that remainder — the size a render states in
    place of the text. The head length is part of the shape, so a body whose
    own text ends in the marker's wording is not mistaken for an excerpt.
    """
    match = _BOUNDED_BODY_MARKER.search(value)
    if match is None or match.start() != CONTENT_HEAD_CHARS:
        return None
    return CONTENT_HEAD_CHARS + int(match.group(1))


def is_bounded_body(value: str) -> bool:
    """Whether ``value`` is a stored excerpt already carrying its own size.

    Renders cap on this rather than on their own budget: a second cap drops the
    store's size and quotes the excerpt's length in its place.
    """
    return bounded_body_length(value) is not None


@dataclass(slots=True)
class CascadeMark:
    """Stamps the rows one programmatic propagation writes so the pulse can
    collapse them into a single entry. ``cascade_id`` is minted once per
    triggering operation and shared by all its consequence rows — it is not a
    node foreign key, so it survives the trigger node's own deletion (a delete
    cascade's anchor is the node being deleted). ``anchor_label`` is the
    trigger's label snapshotted at write time, so the collapsed entry still
    names its source after that node is gone.

    """
    cascade_id: str
    anchor_label: str


#: The change-log operations whose one row records a cascade's flag-overlay
#: members (``new_value`` JSON; see ``_FlagsMixin._log_flag_cascade``).
FLAG_CASCADE_OPERATIONS = frozenset({"flag_cascade", "unflag_cascade"})

#: Subquery, one parameter (a node uid): the ids of the cascade rows that list
#: that node as a member. A cascade row is keyed on its trigger, so a
#: node-scoped read of the log includes these beside the rows keyed on the
#: node's own id. ``json_tree`` visits every key of the payload; ``uid`` is
#: the member key (a source is ``source_uid``).
MEMBER_CASCADE_IDS_SQL = """
SELECT c.id
FROM change_log c
CROSS JOIN json_tree(CASE WHEN json_valid(c.new_value) THEN c.new_value END) AS t
WHERE c.operation IN ('flag_cascade', 'unflag_cascade')
  AND t.key = 'uid' AND t.value = ?
"""


def flag_cascade_payload(new_value: str | None) -> dict[str, Any]:
    try:
        payload = json.loads(new_value) if new_value else None
    except (TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def flag_cascade_json(payload: Mapping[str, Any]) -> str:
    """Keep authored and rebound cascade records in the same JSON format."""
    return json.dumps(payload, sort_keys=True)


def flag_cascade_members(new_value: str | None) -> list[dict[str, Any]]:
    """The member entries a ``flag_cascade`` / ``unflag_cascade`` row lists,
    every kind together.

    Each entry names the node (``uid``, ``label``) and the reason its overlay
    carried; a stamped or re-pointed entry also names the tip it was stamped
    from (``source_uid``).
    """
    payload = flag_cascade_payload(new_value)
    members: list[dict[str, Any]] = []
    for kind in ("stamped", "cleared", "repointed"):
        entries = payload.get(kind)
        if isinstance(entries, list):
            members.extend(entry for entry in entries if isinstance(entry, dict))
    return members


#: The operations whose row records a verdict: a node's, and those of the three
#: products a Critic judges.
JUDGMENT_OPERATIONS = frozenset(
    {"judge_node", "judge_prenode", "judge_file", "judge_target_completion"}
)
_JUDGMENT_CASCADE_PREFIX = "cascade-judgment:"


def judgment_transaction(
    judgment: Mapping[str, Any], rows_by_id: Mapping[int, Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """The rows the judgment's own transaction wrote after its row, oldest first.

    ``rows_by_id`` maps a change id to its row, each row keyed as
    :meth:`_ChangelogMixin.get_change_log` names the columns (``change_id``,
    ``operation``, ``target_id``, …). A write transaction's rows take
    consecutive ids, and a judgment stamps every row of its transaction with its
    own ``created_at``, so the walk reads the ids that follow the judgment's
    row, one by one, for as long as each carries that ``created_at`` and is a
    row the judgment can have written after the rows already taken.

    What ``judge_node`` writes after its row, by arm:

    - a blocking verdict: the node's ``flag``, then the ``flag_cascade`` of the
      descendants that flag stamped, where it stamped any;
    - a passing review verdict that clears the node's direct flag: the node's
      ``unflag``; the promotions the clearing released, with the clearing's
      ``unflag_cascade`` among them where it released or re-pointed
      descendants; then either the node's own ``verify`` and the promotions
      after it, where the node was reviewed and pending closure, or, the node
      still provisional, the review pass below;
    - a passing review verdict on a provisional node: its ``review_pass``,
      where the node was not reviewed yet, then its own ``verify``, where its
      closure holds, then the promotions of the dependents that released;
    - any other verdict: nothing after its row.

    So the walk takes a ``flag`` or an ``unflag`` of the judged node, by the
    judgment's actor, only directly after the judgment's row; a
    ``flag_cascade`` only directly after that ``flag``; an ``unflag_cascade``
    only after that ``unflag``; a ``review_pass`` of the node, by the
    judgment's actor, only directly after the judgment's row or after that
    ``unflag``; the node's own ``verify`` only there or directly after that
    ``review_pass``; each of these once. A promotion of another node (a
    ``verify`` under a cascade mark anchored on the judged node's label) it
    takes only after that ``unflag``, before any ``review_pass``, or after the
    node's own ``verify``. The first id that is missing, or whose row is none
    of these where it stands, ends the walk. A row with no ``target_id`` names
    no judged node. Only a ``judge_node`` row has any: a product judgment
    writes its row alone.

    One case the rows cannot settle: a judgment that wrote nothing after its
    row, followed in its second by the same actor's flag or clearing of the
    node, takes that flag or clearing, with its cascade, as its own.
    """
    if judgment.get("operation") != "judge_node":
        return []
    mark = judgment.get("cascade_id")
    judgment_id = (
        mark.removeprefix(_JUDGMENT_CASCADE_PREFIX)
        if isinstance(mark, str) and mark.startswith(_JUDGMENT_CASCADE_PREFIX)
        else judgment.get("old_value")
    )
    if mark and judgment_id:
        effects = []
        for row in rows_by_id.values():
            if row.get("cascade_id") != mark or row.get("operation") not in {
                "flag", "unflag", "flag_cascade", "unflag_cascade", "review_pass", "verify",
            }:
                continue
            if row["operation"] in FLAG_CASCADE_OPERATIONS:
                try:
                    payload = json.loads(row.get("new_value") or "{}")
                except ValueError:
                    continue
                if not isinstance(payload, dict) or payload.get("judgment_id") != judgment_id:
                    continue
            effects.append(row)
        return sorted(effects, key=lambda row: int(row["change_id"]))
    # The contiguous-row walk is retained for verdicts recorded before v6.
    subject = judgment.get("target_id")
    created_at = judgment.get("created_at")
    actor = judgment.get("actor")
    label = judgment.get("node_label_snapshot")
    # Where the walk stands: after the judgment's row ("judged"), its flag
    # ("flag"), that flag's cascade ("flag_cascade"), its clearing ("unflag"),
    # its review pass ("review_pass"), or the node's own promotion ("verify").
    stage = "judged"
    unflag_cascade_taken = False
    taken: list[Mapping[str, Any]] = []
    next_id = int(judgment["change_id"]) + 1
    while True:
        row = rows_by_id.get(next_id)
        if row is None or row.get("created_at") != created_at:
            break
        operation = row.get("operation")
        on_subject = subject is not None and row.get("target_id") == subject
        by_actor = on_subject and row.get("actor") == actor
        under_mark = (
            label is not None
            and row.get("cascade_id") is not None
            and row.get("cascade_anchor_label") == label
        )
        if operation == "flag" and by_actor and stage == "judged":
            stage = "flag"
        elif operation == "flag_cascade" and under_mark and stage == "flag":
            stage = "flag_cascade"
        elif operation == "unflag" and by_actor and stage == "judged":
            stage = "unflag"
        elif (
            operation == "unflag_cascade"
            and under_mark
            and stage == "unflag"
            and not unflag_cascade_taken
        ):
            unflag_cascade_taken = True
        elif operation == "review_pass" and by_actor and stage in {"judged", "unflag"}:
            stage = "review_pass"
        elif operation == "verify" and on_subject and stage in {"judged", "unflag", "review_pass"}:
            stage = "verify"
        elif (
            operation == "verify"
            and not on_subject
            and under_mark
            and stage in {"unflag", "verify"}
        ):
            pass
        else:
            break
        taken.append(row)
        next_id += 1
    return taken


@dataclass(slots=True)
class ChangeLogEntry:
    change_id: int
    node_id: int | None
    session_id: str | None
    turn_id: str | None
    node_label_snapshot: str | None
    target_kind: str
    target_id: str | None
    target_label_snapshot: str | None
    operation: str
    actor: Actor
    field: str | None
    old_value: str | None
    new_value: str | None
    reason: str | None
    created_at: str
    attribution_status: str
    # Set when this row is a programmatic propagation consequence (flag /
    # invalidate / delete / promote / unflag cascade); NULL on origin events.
    # Rows sharing a ``cascade_id`` fold into one pulse entry anchored on
    # ``cascade_anchor_label``.
    cascade_id: str | None = None
    cascade_anchor_label: str | None = None


# The ``field`` a resume's companion audit row carries: its ``new_value`` is the
# id of the closing report that resume answered. Written beside the resume's own
# ``field='state'`` row — the same two-rows-per-operation shape a bumping edit
# uses for ``bump_revision`` — so the answered set is a lookup, not a
# timestamp comparison across two tables at second granularity.
RESUME_ANSWERED_FIELD = "answered_report"


class _ChangelogMixin:
    """Reads + audit-log writers for the `change_log` table."""

    def resume_answered_report_ids(self, target_id: str, *, conn=None) -> set[str]:
        """Report ids the target's resumes recorded as the report they answered.

        The predicate the blocked-target and incomplete-warning surfaces share:
        a closing report a resume answered is no longer standing (the report
        stays current-revision — resume does not bump — so revision scoping
        alone cannot retire it), until the loop writes a newer one.

        Keyed on the report's **identity**, not on a timestamp comparison.
        ``created_at`` is per-second on both sides and the resume's row lives in
        a different table from the report's, so no ordering derived from the two
        stamps can separate a resume from a report written in the same second —
        and getting that wrong silently drops a fresh blocker. The resume
        records what it answered instead (:data:`RESUME_ANSWERED_FIELD`), so the
        question is answered by lookup rather than by comparison.
        """
        self._require_initialized()
        with self._reading(conn) as conn:
            rows = conn.execute(
                """
                SELECT new_value FROM change_log
                WHERE target_kind = 'target' AND target_id = ?
                  AND operation = 'resume' AND field = ?
                  AND new_value IS NOT NULL
                """,
                (str(target_id), RESUME_ANSWERED_FIELD),
            ).fetchall()
        return {str(row["new_value"]) for row in rows}

    def get_change_log(
        self,
        *,
        limit: int | None = 100,
        operations: Sequence[str] | None = None,
        target_kinds: Sequence[str] | None = None,
        actors: Sequence[str] | None = None,
        since: str | None = None,
        until: str | None = None,
    ) -> list[ChangeLogEntry]:
        """Return recent change-log entries, newest first, filtered then limited.

        The filters apply before the row limit so a rare event type still
        surfaces inside the recent window. `operations` (coarse type) /
        `target_kinds` (node / target / paper) / `actors` (coarse
        human / agent / system) are membership filters; `since` / `until` bound
        `created_at` (ISO-8601, lexically ordered) as a `[since, until)` window.
        A filter passed as an empty sequence matches nothing (the caller disabled
        every value); `None` means the filter is not applied.
        """
        self._require_initialized()
        clauses: list[str] = []
        params: list[Any] = []

        def _membership(column: str, values: Sequence[str] | None) -> None:
            if values is None:
                return
            collected = [value for value in values if value]
            if not collected:
                clauses.append("0")  # explicit empty filter → match nothing
                return
            placeholders = ", ".join("?" for _ in collected)
            clauses.append(f"{column} IN ({placeholders})")
            params.extend(collected)

        _membership("operation", operations)
        _membership("target_kind", target_kinds)
        _membership("actor", actors)
        if since is not None:
            clauses.append("created_at >= ?")
            params.append(since)
        if until is not None:
            clauses.append("created_at < ?")
            params.append(until)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"""
            SELECT id AS change_id, node_id, session_id, turn_id, node_label_snapshot,
                   cascade_id, cascade_anchor_label, target_kind, target_id,
                   target_label_snapshot, operation, actor, field, old_value, new_value,
                   reason, created_at, attribution_status
            FROM change_log
            {where}
            ORDER BY id DESC
        """
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return [self._change_log_entry_from_row(row) for row in rows]

    def judgment_transactions_before(
        self, *, session_ids: Sequence[str], before_change_id: int
    ) -> list[ChangeLogEntry]:
        """The judgment rows of ``session_ids`` older than ``before_change_id``,
        with the rows of their transactions, newest first.

        Each judgment's transaction is :func:`judgment_transaction`'s walk; its
        rows may stand at ``before_change_id`` or past it. One query reads every
        row that shares a second with one of those judgments, whatever their
        number, and the walk picks the transactions out of them.
        """
        self._require_initialized()
        sessions = sorted({session for session in session_ids if session})
        if not sessions:
            return []
        operations = sorted(JUDGMENT_OPERATIONS)
        judgments_sql = (
            "SELECT id, created_at FROM change_log "
            f"WHERE operation IN ({', '.join('?' for _ in operations)}) "
            f"AND session_id IN ({', '.join('?' for _ in sessions)}) AND id < ?"
        )
        judgment_params = [*operations, *sessions, int(before_change_id)]
        with self._connect() as conn:
            fetched = conn.execute(
                f"""
                WITH judgments AS ({judgments_sql})
                SELECT id AS change_id, node_id, session_id, turn_id, node_label_snapshot,
                       cascade_id, cascade_anchor_label, target_kind, target_id,
                       target_label_snapshot, operation, actor, field, old_value, new_value,
                       reason, created_at, attribution_status
                FROM change_log
                WHERE created_at IN (SELECT created_at FROM judgments)
                  AND id >= (SELECT MIN(id) FROM judgments)
                ORDER BY id ASC
                """,
                tuple(judgment_params),
            ).fetchall()
        rows = [dict(row) for row in fetched]
        by_id = {int(row["change_id"]): row for row in rows}
        wanted = set(sessions)
        picked: dict[int, Mapping[str, Any]] = {}
        for row in rows:
            if (
                row["operation"] in JUDGMENT_OPERATIONS
                and row["session_id"] in wanted
                and int(row["change_id"]) < int(before_change_id)
            ):
                picked[int(row["change_id"])] = row
                for member in judgment_transaction(row, by_id):
                    picked[int(member["change_id"])] = member
        return [
            self._change_log_entry_from_row(picked[change_id])
            for change_id in sorted(picked, reverse=True)
        ]

    def list_change_operations(self) -> list[str]:
        """Return the distinct `operation` values the change log holds, sorted.

        `operation` carries no CHECK constraint — unlike `target_kind` and
        `actor`, whose vocabularies the schema closes — so the recorded values
        are the only thing an `operations` filter can be validated against.
        """
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT operation FROM change_log ORDER BY operation"
            ).fetchall()
        return [row["operation"] for row in rows]

    def list_change_rows_for_attribution(
        self, *, windows: Sequence[tuple[str, str]]
    ) -> list[dict[str, Any]]:
        """Unresolved non-human rows whose ``created_at`` falls in any window.

        The windows are the caller's answer to "which rows could this tick's
        evidence possibly move?" — the attribution window around each newly
        parsed call, plus the young rows whose own window is still open. A row
        outside all of them keeps the status it has: re-scoring it against the
        same evidence is what made a two-week backlog cost minutes a tick
        (``transcript-sync-rematches-the-whole-backlog-every-tick``). There is
        no unbounded form: a caller with nothing to score passes no windows.

        Bounds are inclusive and compared as text — ``created_at`` is written
        by ``utc_now()``, zero-padded UTC ISO-8601, so its lexical order is its
        chronological order.
        """
        self._require_initialized()
        if not windows:
            return []
        clauses = " OR ".join("(created_at >= ? AND created_at <= ?)" for _ in windows)
        params: list[Any] = []
        for low, high in windows:
            params.extend((low, high))
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id AS change_id, node_id, session_id, turn_id, node_label_snapshot,
                       target_kind, target_id, target_label_snapshot,
                       operation, actor, field, old_value, new_value, created_at,
                       attribution_status
                FROM change_log
                WHERE actor != 'human'
                  AND attribution_status IN ('unattributed', 'ambiguous')
                  AND ({clauses})
                ORDER BY id ASC
                """,
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]

    def apply_change_attributions(self, attributions: Sequence[Mapping[str, Any]]) -> int:
        """Write each verdict's session, turn and status onto its change row.

        Bumps `changes` for the activity pulse, and `sessions` where a row's
        `session_id` or `attribution_status` moved: those are the fields of a
        `change_event` unit attribution sharpens after the row is written, and
        `sessions` is the revision a sharing preview signs for them
        (sharing.md §"Preview validity"). The turn is local.
        """
        self._require_initialized()
        updated = 0
        published_moved = False
        with self._write_transaction() as conn:
            for attribution in attributions:
                change_id = attribution.get("change_id")
                if change_id in (None, ""):
                    continue
                status = str(attribution.get("status") or "unattributed")
                session_id = attribution.get("session_id") if status in {"certain", "probable"} else None
                turn_id = attribution.get("turn_id") if status in {"certain", "probable"} else None
                published_moved |= (
                    conn.execute(
                        "SELECT 1 FROM change_log WHERE id = ? "
                        "AND (session_id IS NOT ? OR attribution_status IS NOT ?)",
                        (int(change_id), session_id, status),
                    ).fetchone()
                    is not None
                )
                updated += conn.execute(
                    """
                    UPDATE change_log
                    SET session_id = ?, turn_id = ?, attribution_status = ?
                    WHERE id = ?
                    """,
                    (session_id, turn_id, status, int(change_id)),
                ).rowcount
            inherited = self._inherit_system_attribution(conn)
            if updated or inherited:
                # Refinement is an in-place UPDATE (stable change_id, unchanged
                # created_at), so the pulse refetches on this bump and patches
                # the row: it sharpens, never re-flashes as new.
                self._bump_revision_in_conn(conn, "changes", actor="system")
            if published_moved or inherited:
                self._bump_revision_in_conn(conn, "sessions", actor="system")
        return updated

    def get_session_diff(self, session_id: str) -> dict[str, Any]:
        self._require_initialized()
        with self._connect() as conn:
            changes = self._load_change_entries(conn, "session_id = ?", (session_id,))
        return self._build_change_diff(changes)

    def get_turn_diff(self, turn_id: str) -> dict[str, Any]:
        self._require_initialized()
        with self._connect() as conn:
            changes = self._load_change_entries(conn, "turn_id = ?", (turn_id,))
        return self._build_change_diff(changes)

    def get_diff_since(self, since_time: str) -> dict[str, Any]:
        self._require_initialized()
        with self._connect() as conn:
            changes = self._load_change_entries(
                conn,
                "created_at >= ? AND attribution_status IN ('ambiguous', 'unattributed')",
                (since_time,),
            )
        return self._build_change_diff(changes)

    def get_blame(self, label: str) -> dict[str, Any]:
        self._require_initialized()
        with self._connect() as conn:
            node_id = self._resolve_node_id(conn, label, allow_drafts=True)
            node = self._load_node(conn, node_id)
            created = conn.execute(
                """
                SELECT id AS change_id, *
                FROM change_log
                WHERE node_id = ? AND operation = 'create'
                ORDER BY created_at ASC, id ASC
                LIMIT 1
                """,
                (node_id,),
            ).fetchone()
            node_uid = conn.execute(
                "SELECT uid FROM nodes WHERE node_id = ?", (node_id,)
            ).fetchone()["uid"]
            # The newest event that touched the node: its own rows, or a
            # cascade row that lists it as a member.
            modified = conn.execute(
                f"""
                SELECT id AS change_id, *
                FROM change_log
                WHERE node_id = ? OR id IN ({MEMBER_CASCADE_IDS_SQL})
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """,
                (node_id, node_uid),
            ).fetchone()
            return {
                "label": node.label,
                "node_id": node_id,
                "created": self._blame_entry(conn, created),
                "last_modified": self._blame_entry(conn, modified),
            }

    def _change_log_entry_from_row(self, row: sqlite3.Row) -> ChangeLogEntry:
        return ChangeLogEntry(
            change_id=row["change_id"],
            node_id=row["node_id"],
            session_id=row["session_id"],
            turn_id=row["turn_id"],
            node_label_snapshot=row["node_label_snapshot"],
            target_kind=row["target_kind"],
            target_id=row["target_id"],
            target_label_snapshot=row["target_label_snapshot"],
            operation=row["operation"],
            actor=row["actor"],
            field=row["field"],
            old_value=row["old_value"],
            new_value=row["new_value"],
            reason=row["reason"],
            created_at=row["created_at"],
            attribution_status=row["attribution_status"],
            cascade_id=row["cascade_id"],
            cascade_anchor_label=row["cascade_anchor_label"],
        )

    def _load_change_entries(self, conn: sqlite3.Connection, where_clause: str, params: Sequence[Any]) -> list[ChangeLogEntry]:
        rows = conn.execute(
            f"""
            SELECT id AS change_id, node_id, session_id, turn_id, node_label_snapshot,
                   cascade_id, cascade_anchor_label, target_kind, target_id,
                   target_label_snapshot, operation, actor, field, old_value, new_value,
                   reason, created_at, attribution_status
            FROM change_log
            WHERE {where_clause}
            ORDER BY created_at ASC, id ASC
            """,
            tuple(params),
        ).fetchall()
        return [self._change_log_entry_from_row(row) for row in rows]

    def _blame_entry(self, conn: sqlite3.Connection, change: sqlite3.Row | None) -> dict[str, Any] | None:
        if change is None:
            return None
        session = None
        if change["session_id"]:
            session = conn.execute(
                """
                SELECT session_id, display_name, session_kind, provider, model, started_at, ended_at,
                       ss.snapshot_json AS staffing_snapshot, brief_id, role_attribution,
                       role_attribution_confidence
                FROM agent_sessions
                JOIN staffing_snapshots ss ON ss.snapshot_hash = staffing_snapshot_hash
                WHERE session_id = ?
                """,
                (change["session_id"],),
            ).fetchone()
        turn = None
        if change["turn_id"]:
            turn = conn.execute(
                """
                SELECT turn_id, turn_index, started_at, ended_at
                FROM turns
                WHERE turn_id = ?
                """,
                (change["turn_id"],),
            ).fetchone()
        return {
            "change": {
                "change_id": change["change_id"],
                "operation": change["operation"],
                "actor": change["actor"],
                "field": change["field"],
                "target_kind": change["target_kind"],
                "target_id": change["target_id"],
                "target_label_snapshot": change["target_label_snapshot"],
                "reason": change["reason"],
                "created_at": change["created_at"],
                "attribution_status": change["attribution_status"],
            },
            "session": self._session_blame_payload(session),
            "turn": dict(turn) if turn is not None else None,
        }

    def _session_blame_payload(self, row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return {
            "session_id": row["session_id"],
            "display_name": row["display_name"],
            "session_kind": row["session_kind"],
            "provider": row["provider"],
            "model": row["model"],
            "started_at": row["started_at"],
            "ended_at": row["ended_at"],
            "staffing_snapshot": json.loads(row["staffing_snapshot"] or "{}"),
            "brief_id": row["brief_id"],
            "role_attribution": row["role_attribution"],
            "role_attribution_confidence": row["role_attribution_confidence"],
        }

    def _load_change_history(
        self, conn: sqlite3.Connection, node_id: int, uid: str,
    ) -> tuple[list[ChangeLogEntry], dict[int, tuple[str, dict[str, Any]]]]:
        """The node's own rows plus the cascade rows that list it as a member:
        an overlay stamp or clear is recorded on its trigger's row, and a
        node's history shows the cascades that changed its flag state."""
        matches = conn.execute(
            """
            SELECT c.id, substr(t.path, 3, instr(t.path, '[') - 3) AS kind,
                   json_extract(c.new_value, t.path) AS flag_member
            FROM change_log c
            CROSS JOIN json_tree(CASE WHEN json_valid(c.new_value) THEN c.new_value END) AS t
            WHERE c.operation IN ('flag_cascade', 'unflag_cascade')
              AND t.key = 'uid' AND t.atom = ?
              AND kind IN ('stamped', 'cleared', 'repointed')
            """,
            (uid,),
        )
        members = {row["id"]: (row["kind"], json.loads(row["flag_member"])) for row in matches}
        changes = self._load_change_entries(
            conn, "node_id = ? OR id IN (SELECT value FROM json_each(?))",
            (node_id, json.dumps(list(members))),
        )
        return changes, members

    def _build_change_diff(self, changes: Sequence[ChangeLogEntry]) -> dict[str, Any]:
        created = sorted(
            {
                change.node_label_snapshot
                for change in changes
                if change.operation == "create" and change.node_label_snapshot
            }
        )
        modified = sorted(
            {
                change.node_label_snapshot
                for change in changes
                if change.operation in {"update", "promote", "review_pass", "verify", "unverify", "clear_review_pass", "lock", "unlock"}
                and change.node_label_snapshot
            }
        )
        flagged_labels: set[str] = set()
        for change in changes:
            if change.operation in {"flag", "unflag"} and change.node_label_snapshot:
                flagged_labels.add(change.node_label_snapshot)
            elif change.operation in FLAG_CASCADE_OPERATIONS:
                # The cascade row is anchored on the tip; the nodes whose flag
                # state it changed are its members.
                flagged_labels.update(
                    str(member["label"])
                    for member in flag_cascade_members(change.new_value)
                    if member.get("label")
                )
        flagged = sorted(flagged_labels)
        status_changes = sorted(
            {
                change.node_label_snapshot
                for change in changes
                if change.operation in {"promote", "review_pass", "verify", "unverify", "clear_review_pass", "delete", "resolve_draft", "lock", "unlock"}
                and change.node_label_snapshot
            }
        )
        new_edges: list[dict[str, str]] = []
        for change in changes:
            if change.field == "dependencies" and change.new_value and change.node_label_snapshot:
                for dep in [item for item in change.new_value.split(",") if item]:
                    new_edges.append({"label": change.node_label_snapshot, "depends_on": dep})
        target_changes = [
            {
                "target_kind": change.target_kind,
                "target_id": change.target_id,
                "target_label": change.target_label_snapshot,
                "operation": change.operation,
                "field": change.field,
            }
            for change in changes
            if change.target_kind != "node"
        ]
        target_counts = Counter(change.target_kind for change in changes if change.target_kind)
        return {
            "created": created,
            "modified": modified,
            "flagged": flagged,
            "status_changes": status_changes,
            "new_edges": new_edges,
            "target_changes": target_changes,
            "summary": {
                "new": len(created),
                "modified": len(modified),
                "flagged": len(flagged),
                "status_changes": len(status_changes),
                "target_counts": dict(sorted(target_counts.items())),
            },
            "attribution_status": self._aggregate_attribution_status(change.attribution_status for change in changes),
            "changes": list(changes),
        }

    def _inherit_system_attribution(self, conn: sqlite3.Connection) -> int:
        """Attribute agent-triggered system-cascade rows to the responsible
        session. Return the number of rows it re-attributed.

        System rows are side-effects (e.g. downstream review invalidation) of an
        agent write in the same transaction. Only rows with a same-instant agent
        write are considered — the cascade is agent-triggered, not human or
        daemon. The responsible session is sourced first from the durable
        active-brief binding window (``agent_sessions`` started_at/ended_at) that
        contains the row's ``created_at``; that is unambiguous for sequential
        dispatch and for parallel dispatch with bounded windows. When the binding
        is ambiguous (e.g. an id-injecting harness with no subagent-stop hook
        leaves several windows open), it falls back to the same-timestamp
        attributed agent session — still skipping when that too is ambiguous, so
        concurrent subagents are never guessed between.
        """
        rows = conn.execute(
            """
            SELECT id, created_at
            FROM change_log
            WHERE actor = 'system' AND attribution_status IN ('unattributed', 'ambiguous')
            """
        ).fetchall()
        inherited = 0
        for row in rows:
            created_at = row["created_at"]
            agent_triggered = conn.execute(
                "SELECT 1 FROM change_log WHERE created_at = ? AND actor = 'agent' LIMIT 1",
                (created_at,),
            ).fetchone()
            if agent_triggered is None:
                continue
            bindings = conn.execute(
                """
                SELECT DISTINCT session_id FROM agent_sessions
                WHERE brief_id IS NOT NULL AND started_at <= ?
                  AND (ended_at IS NULL OR ended_at >= ?)
                """,
                (created_at, created_at),
            ).fetchall()
            if len(bindings) == 1:
                inherited += conn.execute(
                    """
                    UPDATE change_log
                    SET session_id = ?, attribution_status = 'probable'
                    WHERE id = ?
                    """,
                    (bindings[0]["session_id"], row["id"]),
                ).rowcount
                continue
            # Fallback: the same-instant attributed agent session, when unique.
            same_instant = conn.execute(
                """
                SELECT session_id, MIN(turn_id) AS turn_id
                FROM change_log
                WHERE created_at = ? AND actor = 'agent'
                  AND attribution_status IN ('certain', 'probable') AND session_id IS NOT NULL
                GROUP BY session_id
                """,
                (created_at,),
            ).fetchall()
            if len(same_instant) != 1:
                continue
            inherited += conn.execute(
                """
                UPDATE change_log
                SET session_id = ?, turn_id = ?, attribution_status = 'probable'
                WHERE id = ?
                """,
                (same_instant[0]["session_id"], same_instant[0]["turn_id"], row["id"]),
            ).rowcount
        return inherited

    def _new_cascade_mark(
        self, anchor_label: str, *, judgment_id: str | None = None,
    ) -> CascadeMark:
        """Mint a cascade marker shared by one operation's consequence rows."""
        if judgment_id is not None:
            return CascadeMark(
                cascade_id=_JUDGMENT_CASCADE_PREFIX + judgment_id, anchor_label=anchor_label,
            )
        return CascadeMark(cascade_id=f"cascade-{uuid4().hex[:16]}", anchor_label=anchor_label)

    def _log_change(
        self,
        conn: sqlite3.Connection,
        node_id: int | None,
        label_snapshot: str | None,
        operation: str,
        actor: Actor,
        *,
        field: str | None = None,
        old_value: str | None = None,
        new_value: str | None = None,
        created_at: str | None = None,
        session_id: str | None = None,
        cascade: CascadeMark | None = None,
        reason: str | None = None,
    ) -> None:
        self._log_target_change(
            conn,
            target_kind="node",
            target_id=str(node_id) if node_id is not None else None,
            target_label_snapshot=label_snapshot,
            operation=operation,
            actor=actor,
            field=field,
            old_value=old_value,
            new_value=new_value,
            created_at=created_at,
            node_id=node_id,
            node_label_snapshot=label_snapshot,
            cascade=cascade,
            session_id=session_id,
            reason=reason,
        )
        # Every node-table mutation logs a `_log_change` row, so bumping
        # the typed-SSE revisions here centralizes the emitter
        # wiring (mirror of the `targets_revision` bumper in targets.py).
        # `cluster_graph` invalidates lazily on every base-DAG mutation;
        # the cartography pipeline takes over the bump on real cluster
        # recomputes.
        self._bump_revision_in_conn(conn, "graph", actor=actor)
        self._bump_revision_in_conn(conn, "cluster_graph", actor=actor)

    def _log_target_change(
        self,
        conn: sqlite3.Connection,
        *,
        target_kind: str,
        target_id: str | None,
        target_label_snapshot: str | None,
        operation: str,
        actor: Actor,
        author_user: str = "",
        field: str | None = None,
        old_value: str | None = None,
        new_value: str | None = None,
        created_at: str | None = None,
        node_id: int | None = None,
        node_label_snapshot: str | None = None,
        cascade: CascadeMark | None = None,
        session_id: str | None = None,
        reason: str | None = None,
    ) -> None:
        # A row is born attributed (``certain``) when the write boundary knows
        # the session that produced it; otherwise it is ``unattributed`` and the
        # transcript watcher resolves it later. ``turn_id`` is not known
        # at the boundary, so it stays the watcher's to fill. ``reason`` is why
        # the transition happened: an actor's stated justification
        # (``target.accept_incomplete``'s required reason), or, on a node's
        # ``unverify``, the generated account of what took its status away —
        # ``nodes`` pairs ``flagged`` with ``flag_reason`` but gives ``status``
        # no why of its own.
        attribution_status = "certain" if session_id is not None else "unattributed"
        if field == "content":
            old_value = _bounded_body(old_value)
            new_value = _bounded_body(new_value)
        conn.execute(
            _CHANGE_LOG_INSERT,
            (
                new_uid("chg"),
                session_id,
                attribution_status,
                node_id,
                node_label_snapshot,
                cascade.cascade_id if cascade else None,
                cascade.anchor_label if cascade else None,
                target_kind,
                target_id,
                target_label_snapshot,
                operation,
                actor,
                author_user,
                field,
                old_value,
                new_value,
                reason,
                created_at or utc_now(),
            ),
        )
        # The single change-log channel the activity pulse subscribes to:
        # one bump per row covers every new event regardless of which aggregate
        # (graph / targets / briefs / literature) the mutation also bumped.
        self._bump_revision_in_conn(conn, "changes", actor=actor)

    def _log_verifications(
        self, conn: sqlite3.Connection, rows: Sequence[tuple[int, str]],
        *, now: str, cascade: CascadeMark | None, anchor_id: int | None,
    ) -> None:
        self._log_verification_changes(
            conn, [(node_id, label, None) for node_id, label in rows],
            verified=True, now=now, cascade=cascade, anchor_id=anchor_id,
        )

    def _log_verification_changes(
        self, conn: sqlite3.Connection, rows: Sequence[tuple[int, str, str | None]],
        *, verified: bool, now: str, cascade: CascadeMark | None, anchor_id: int | None = None,
    ) -> None:
        """Append closure changes in dependency order, moving their revisions together."""
        operation, old_status, new_status = (
            ("verify", "provisional", "verified") if verified else ("unverify", "verified", "provisional")
        )
        conn.executemany(
            _CHANGE_LOG_INSERT,
            (
                (
                    new_uid("chg"), None, "unattributed", node_id, label,
                    cascade.cascade_id if cascade and node_id != anchor_id else None,
                    cascade.anchor_label if cascade and node_id != anchor_id else None,
                    "node", str(node_id), label, operation, "system", "", "status",
                    old_status, new_status, reason, now,
                )
                for node_id, label, reason in rows
            ),
        )
        for revision in ("changes", "graph", "cluster_graph"):
            self._bump_revision_in_conn(conn, revision, amount=len(rows))

    def has_dispatch_blessing(self, conn, target_id, refusal_id):
        """Recognize spent requests even if an older engine cleared the allowance."""
        return conn.execute(
            "SELECT 1 FROM change_log WHERE target_kind='target' AND target_id=? "
            "AND operation='bless_dispatch' AND CASE WHEN json_valid(new_value) "
            "THEN json_extract(new_value, '$.refusal_id') END = ? LIMIT 1",
            (target_id, refusal_id),
        ).fetchone() is not None

    def log_dispatch_blessing(self, conn, target, request, user):
        self._log_target_change(
            conn, target_kind="target", target_id=target["id"],
            target_label_snapshot=target["label"], operation="bless_dispatch",
            actor="human", author_user=user, new_value=self._audit_value({
                "refusal_id": request["id"], "role_set": request["role_set"],
                "revision": request["revision"],
            }),
        )

    def _log_config_change(
        self,
        conn: sqlite3.Connection,
        *,
        path: str,
        operation: str,
        actor: Actor,
        old_value: str | None = None,
        new_value: str | None = None,
        created_at: str | None = None,
        reason: str | None = None,
    ) -> None:
        """Append a ``target_kind='config'`` audit row for a settings mutation.

        The dotted config path is both the subject id and its label snapshot —
        config has no mutable label, so the two coincide. ``field`` carries the
        leaf name so a grouped read can bucket by knob within a section. Values
        are the JSON-serialized before/after, matching how the collection-change
        helpers stringify non-scalars.

        Config writes reach this through the settings owner
        (``store/project_state.py``), which holds the paths; this module owns the
        table.
        """
        leaf = path.rsplit(".", 1)[-1]
        self._log_target_change(
            conn,
            target_kind="config",
            target_id=path,
            target_label_snapshot=path,
            operation=operation,
            actor=actor,
            field=leaf,
            old_value=old_value,
            new_value=new_value,
            created_at=created_at,
            reason=reason,
        )

    def _aggregate_attribution_status(self, statuses):
        collected = [status for status in statuses if status]
        if not collected:
            return "unattributed"
        return max(collected, key=lambda item: ATTRIBUTION_SEVERITY.get(item, ATTRIBUTION_SEVERITY["unattributed"]))

    # --- shared-material install ------------------------------------------

    def apply_shared_change_events(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Write one `change_log` row per `change_event` unit.

        `uid` is a portable identity, so the write is an upsert. The integer `id`
        and `turn_id` are local: a turn is this machine's own record of a live
        session, so an imported row carries none.

        `target_id` arrives as the subject's portable identity and resolves to
        whatever the column keys on for that kind — a node's row id, a paper's row
        id from its citation identity, the Goal id or the dotted settings path as
        they stand. A subject this workspace does not hold leaves the column
        empty, and `target_label_snapshot` is what the row still says about it
        (sharing.md §"Bulk helpers and their order"). The attributed session
        follows the same rule: a session this workspace does not hold leaves the
        column empty and the row keeps its actor and its attribution status.
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            index = self._node_ids_by_uid(conn)
            for row in rows:
                node_uid = row.get("node_id")
                session_id = row.get("session_id")
                if not self._shared_session_exists(conn, session_id):
                    session_id = None
                conn.execute(
                    """
                    INSERT INTO change_log (
                        uid, session_id, attribution_status, node_id,
                        node_label_snapshot, cascade_id, cascade_anchor_label,
                        target_kind, target_id, target_label_snapshot, operation,
                        actor, author_user, field, old_value, new_value, reason,
                        created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(uid) DO UPDATE SET
                        session_id = excluded.session_id,
                        attribution_status = excluded.attribution_status,
                        node_id = excluded.node_id,
                        node_label_snapshot = excluded.node_label_snapshot,
                        cascade_id = excluded.cascade_id,
                        cascade_anchor_label = excluded.cascade_anchor_label,
                        target_kind = excluded.target_kind,
                        target_id = excluded.target_id,
                        target_label_snapshot = excluded.target_label_snapshot,
                        operation = excluded.operation,
                        actor = excluded.actor,
                        author_user = excluded.author_user,
                        field = excluded.field,
                        old_value = excluded.old_value,
                        new_value = excluded.new_value,
                        reason = excluded.reason,
                        created_at = excluded.created_at
                    """,
                    (
                        str(row["uid"]),
                        session_id,
                        row.get("attribution_status"),
                        None if node_uid is None else index.get(str(node_uid)),
                        row.get("node_label_snapshot"),
                        row.get("cascade_id"),
                        row.get("cascade_anchor_label"),
                        row.get("target_kind"),
                        _shared_local_subject(
                            conn, index, row.get("target_kind"), row.get("target_id")
                        ),
                        row.get("target_label_snapshot"),
                        row.get("operation"),
                        row.get("actor"),
                        row.get("author_user"),
                        row.get("field"),
                        row.get("old_value"),
                        row.get("new_value"),
                        row.get("reason"),
                        row.get("created_at"),
                    ),
                )



#: The citation-identity kinds, in the `paper_key` priority order. A `paper`
#: subject travels as `<kind>:<value>`, which is what the `literature_entry`
#: family's identity is.
_SHARED_CITATION_COLUMNS: Mapping[str, str] = {
    "texkey": "inspire_texkey",
    "arxiv": "arxiv_id",
    "doi": "doi",
}


def _shared_local_subject(
    conn: sqlite3.Connection,
    node_index: Mapping[str, int],
    target_kind: Any,
    subject: Any,
) -> str | None:
    """The stored `target_id` a published subject identity resolves to."""
    if subject is None:
        return None
    if target_kind == "node":
        node_id = node_index.get(str(subject))
        return None if node_id is None else str(node_id)
    if target_kind == "paper":
        kind, _, value = str(subject).partition(":")
        column = _SHARED_CITATION_COLUMNS.get(kind)
        if column is None or not value:
            return None
        row = conn.execute(
            f"SELECT paper_id FROM papers WHERE {column} = ?", (value,)
        ).fetchone()
        return None if row is None else str(row["paper_id"])
    return str(subject)
