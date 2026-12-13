"""Table owner for `flag_history` and the node-flag overlay operation family."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping, Sequence

from ..common import Actor, effective_workflow_flag, stable_hash, utc_now
from ..errors import ConflictError, ValidationError
from ._internal import new_uid
from .changelog import CascadeMark, ChangeLogEntry, flag_cascade_json
from .flag_state import (
    FlagState, flag_reason_sql, flag_states, inherited_flag_reason, own_flag_sql,
    own_flag_state, own_flag_tip, read_flag_graph,
)
from .node_models import FlagClearResult, FlagHistoryRecord, FlagTipRecord, NodeWriteResult

def substantive_edit_reason(fields: set[str]) -> str:
    """The reason a substantive edit records against its own subject, naming the
    fields it changed, for the edit's ``unverify`` change-log row."""
    return "substantive edit: " + ", ".join(sorted(fields))


class _FlagsMixin:
    """Public flag/unflag entry point + flag-history + overlay propagation."""

    def flag_node(
        self,
        *,
        label: str,
        reason: str | None = None,
        flagged: bool = True,
        actor: Actor = "agent",
        flag_token: str | None = None,
    ) -> NodeWriteResult:
        self._require_initialized()
        with self._write_transaction(expected=(ConflictError, ValidationError)) as conn:
            node_id = self._resolve_node_id(conn, label, allow_drafts=True)
            now = utc_now()
            receipt = None
            if flagged:
                if self._get_node_row(conn, node_id)["status"] == "prenode":
                    raise ValidationError(
                        f"{label} is a prenode; prenodes carry no flag. Concerns "
                        "about draft work are recorded as Critic verdicts on the "
                        "prenode; flag the stable node the draft was curated into."
                    )
                reason_value = self._require_text("reason", reason or "")
                self._flag_in_conn(conn, node_id, reason=reason_value, actor=actor, now=now)
            else:
                if actor == "agent" and not effective_workflow_flag(
                    self.load_config(), "auto_flag_clearing"
                ):
                    raise ConflictError("Agent flag clearing is disabled for this project.")
                receipt = self._unflag_in_conn(
                    conn, node_id, actor=actor, now=now, reason=self._optional_text(reason),
                    flag_token=flag_token,
                )
            node = self._load_node(conn, node_id)
        return NodeWriteResult(node=node, clear=receipt)

    def _latest_flag_event(self, conn: sqlite3.Connection, node_id: int) -> sqlite3.Row | None:
        return conn.execute(
            """
            SELECT uid, judgment_id, reason, created_at, action, flag_event_id
            FROM flag_history WHERE node_id = ? AND source_node_id IS NULL
            ORDER BY flag_event_id DESC LIMIT 1
            """,
            (node_id,),
        ).fetchone()

    def _own_flag_token(self, conn: sqlite3.Connection, flag: FlagState) -> str | None:
        if not flag.own:
            return None
        concern = self._flag_concern(conn, flag.uid)
        if concern is not None:
            return stable_hash([flag.uid, flag.reason, concern["generation"]])
        event = self._standing_flag_event(conn, flag)
        return stable_hash([flag.uid, flag.reason, event["uid"] if event else None])

    def _flag_concern(self, conn: sqlite3.Connection, uid: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT value_json, updated_at FROM project_state_values WHERE key = ?",
            (f"flag_generation:{uid}",),
        ).fetchone()
        if row is None:
            return None
        value = json.loads(row["value_json"])
        if isinstance(value, str):
            return {
                "generation": value, "raised_at": row["updated_at"], "legacy_install": row["updated_at"],
            }
        if isinstance(value, dict) and value.get("event") is None:
            value.setdefault("raised_at", row["updated_at"])
        return value

    def _matching_flag_event(self, conn: sqlite3.Connection, flag: FlagState) -> sqlite3.Row | None:
        event = self._latest_flag_event(conn, flag.node_id)
        if event is None or event["action"] != "flagged" or event["reason"] != flag.reason:
            return None
        return event

    def _early_v6_event(
        self, conn: sqlite3.Connection, flag: FlagState, installed_at: str, *, review_id: str | None = None,
    ) -> sqlite3.Row | None:
        """Recover a local replacement only with evidence from the original install."""
        event = self._matching_flag_event(conn, flag)
        if event is None or event["created_at"] < installed_at or event["judgment_id"] is None:
            return None
        # A first-switch build wrote no event identity with the install marker.
        # A distinct earlier concern in that checkpoint, plus both local audit
        # rows, can order a same-second replacement and review without using an
        # imported clock. Missing or competing evidence leaves the flag standing.
        previous = conn.execute(
            """
            SELECT uid, action, reason FROM flag_history
            WHERE node_id = ? AND source_node_id IS NULL AND flag_event_id < ?
            ORDER BY flag_event_id DESC LIMIT 1
            """,
            (flag.node_id, event["flag_event_id"]),
        ).fetchone()
        if previous is None or previous["action"] != "flagged" or previous["reason"] == flag.reason:
            return None
        if conn.execute(
            """
            SELECT 1 FROM change_log j JOIN change_log f
            ON f.node_id = j.node_id AND f.cascade_id = j.cascade_id
            WHERE j.node_id = ? AND j.operation = 'judge_node' AND j.old_value = ?
              AND f.operation = 'flag' AND f.new_value = ? AND f.created_at = ? AND f.id > j.id
              AND (? IS NULL OR EXISTS (
                  SELECT 1 FROM change_log r WHERE r.node_id = j.node_id
                  AND r.operation = 'judge_node' AND r.old_value = ? AND r.id > f.id
              ))
            """,
            (flag.node_id, event["judgment_id"], flag.reason, event["created_at"], review_id, review_id),
        ).fetchone() is None:
            return None
        receipts = conn.execute(
            """
            SELECT origin_id, source_checkpoint FROM sharing_pending_sources
            WHERE considered_at >= ? AND kind = 'full'
            UNION
            SELECT origin_id, base_checkpoint FROM sharing_drafts
            WHERE base_adopted_at >= ? AND base_checkpoint IS NOT NULL
            """,
            (installed_at, installed_at),
        ).fetchall()
        if len(receipts) != 1:
            return None
        from ..sharing.materialize import cached_concern_evidence

        origin, checkpoint = receipts[0]
        if not cached_concern_evidence(
            self.paths, origin, checkpoint, uid=flag.uid, previous_event=previous["uid"],
            new_event=event["uid"], judgment_id=review_id,
        ):
            return None
        return event

    def _standing_flag_event(self, conn: sqlite3.Connection, flag: FlagState) -> sqlite3.Row | None:
        concern = self._flag_concern(conn, flag.uid)
        if concern is None:
            return self._matching_flag_event(conn, flag)
        if (installed_at := concern.get("legacy_install")) is not None:
            return self._early_v6_event(conn, flag, installed_at)
        if concern.get("event") is None:
            return None
        return conn.execute(
            "SELECT uid, judgment_id, reason, created_at FROM flag_history WHERE uid = ? AND node_id = ?",
            (concern["event"], flag.node_id),
        ).fetchone()

    def _bind_flag_review(self, conn: sqlite3.Connection, flag: FlagState, judgment_id: str) -> None:
        concern = self._flag_concern(conn, flag.uid)
        if concern is None or "legacy_install" in concern:
            event = self._matching_flag_event(conn, flag) if concern is None else self._early_v6_event(
                conn, flag, concern["legacy_install"],
            )
            event_uid = event["uid"] if event else None
            concern = {
                "generation": event_uid if concern is None else concern["generation"],
                "event": event_uid,
                "raised_at": event["created_at"] if event else (concern or {}).get("raised_at", utc_now()),
            }
        self._write_state_value_in_conn(
            conn, f"flag_generation:{flag.uid}", {**concern, "review": judgment_id},
        )

    def _mark_installed_concern(self, conn: sqlite3.Connection, uid: str) -> None:
        """Invalidate a displayed token even if an install carries no new event."""
        self._write_state_value_in_conn(
            conn, f"flag_generation:{uid}", {"generation": new_uid("flagrev")},
        )

    def _drop_installed_concern_mark(self, conn: sqlite3.Connection, uid: str) -> None:
        self._delete_state_value_in_conn(conn, f"flag_generation:{uid}")

    def _flag_in_conn(
        self, conn: sqlite3.Connection, node_id: int, *, reason: str,
        actor: Actor, now: str, judgment_id: str | None = None, cascade: CascadeMark | None = None,
    ) -> bool:
        own = own_flag_tip(conn, node_id)
        if judgment_id is None and own is not None and own.reason == reason:
            event = self._standing_flag_event(conn, own)
            if event is None or event["judgment_id"] is None:
                return False
        if own is not None:
            self._write_own_flag(
                conn, own, raising=True, reason=reason, actor=actor, now=now,
                judgment_id=judgment_id, cascade=cascade,
            )
            return True
        graph = read_flag_graph(conn)
        before = graph.derive()
        anchor = graph.nodes[node_id]
        self._write_own_flag(
            conn, anchor, raising=True, reason=reason, actor=actor, now=now,
            judgment_id=judgment_id, cascade=cascade,
        )
        graph.set_own(node_id, True, reason)
        self._record_inheritance_change(
            conn, before, graph.derive(), anchor=anchor, cause="flag", now=now,
            cascade=cascade or self._new_cascade_mark(anchor.label), judgment_id=judgment_id,
        )
        return True

    def _write_own_flag(
        self, conn: sqlite3.Connection, flag: FlagState, *, raising: bool,
        reason: str | None, actor: Actor, now: str, judgment_id: str | None = None,
        cascade: CascadeMark | None = None, clear_reason: str | None = None,
    ) -> None:
        self._update_node_columns(
            conn, flag.node_id, flagged=int(raising),
            flag_reason=reason if raising else None, updated_at=now,
        )
        event_uid = new_uid("flagev")
        if raising:
            self._write_state_value_in_conn(
                conn, f"flag_generation:{flag.uid}",
                {"generation": event_uid, "event": event_uid, "raised_at": now},
            )
        else:
            self._drop_installed_concern_mark(conn, flag.uid)
        conn.execute(
            """
            INSERT INTO flag_history (uid, node_id, action, reason, actor, judgment_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (event_uid, flag.node_id, "flagged" if raising else "unflagged",
             reason, actor, judgment_id, now),
        )
        self._log_change(
            conn, flag.node_id, flag.label, "flag" if raising else "unflag", actor,
            old_value=None if raising else reason, new_value=reason if raising else None,
            created_at=now, cascade=cascade, reason=clear_reason,
        )

    def _ensure_own_flag(
        self, conn: sqlite3.Connection, node_id: int, *, reason: str, now: str,
        cascade: CascadeMark | None,
    ) -> bool:
        flag = own_flag_state(self._get_node_row(conn, node_id))
        if flag.own or flag.status == "prenode":
            return False
        self._write_own_flag(
            conn, flag, raising=True, reason=reason, actor="system", now=now, cascade=cascade,
        )
        return True

    def _unflag_in_conn(
        self, conn: sqlite3.Connection, node_id: int, *, actor: Actor, now: str,
        judgment_id: str | None = None, reason: str | None = None, flag_token: str | None = None,
        cascade: CascadeMark | None = None,
    ) -> FlagClearResult:
        own = own_flag_tip(conn, node_id)
        if own is None:
            current = flag_states(conn, (node_id,))[node_id]
            if current.inherited_from_id is not None:
                raise ConflictError(
                    f"{current.label} inherits its flag from {current.inherited_from_label}. "
                    f"Clear the flag on {current.inherited_from_label} to address that concern."
                )
            if flag_token is not None:
                raise ConflictError(f"The flag on {current.label} has changed. Review it before clearing.")
            return FlagClearResult(outcome="noop")
        if flag_token is not None and flag_token != self._own_flag_token(conn, own):
            raise ConflictError(f"The flag on {own.label} has changed. Review it before clearing.")

        graph = read_flag_graph(conn)
        before = graph.derive()
        mark = cascade or self._new_cascade_mark(own.label)
        self._write_own_flag(
            conn, own, raising=False, reason=own.reason, actor=actor, now=now,
            judgment_id=judgment_id, clear_reason=reason, cascade=cascade,
        )
        graph.set_own(node_id, False, None)
        after = graph.derive()
        lost = self._record_inheritance_change(
            conn, before, after, anchor=own, cause="clear", now=now,
            cascade=mark, judgment_id=judgment_id,
        )
        verification = self._verification_rows(conn)
        promoted = self._promote_released_flags(
            conn, graph, after, lost | {node_id}, now=now, cascade=mark,
            anchor_id=node_id if cascade is None else None, rows=verification,
        )
        unflagged = {member for member in lost if not after[member].flagged}
        reopened = self._flag_clear_frontier(
            conn, graph, after, unflagged, rows=verification, promoted=promoted,
        )
        return FlagClearResult(
            outcome="cleared",
            flag_inherited_from=after[node_id].inherited_from_label,
            released=sorted(after[member].label for member in lost),
            unflagged=sorted(after[member].label for member in unflagged),
            reopened=sorted(after[member].label for member in reopened),
        )

    def _record_inheritance_change(
        self, conn: sqlite3.Connection, before: dict[int, FlagState], after: dict[int, FlagState],
        *, anchor: FlagState | None, cause: str, now: str, cascade: CascadeMark | None,
        judgment_id: str | None = None, cleared_tips: Sequence[str] = (),
    ) -> set[int]:
        stamped: list[dict[str, Any]] = []
        cleared: list[dict[str, Any]] = []
        repointed: list[dict[str, Any]] = []
        lost: set[int] = set()
        for member in after.values():
            old = before.get(member.node_id)
            old_id = old.inherited_from_id if old else None
            new_id = member.inherited_from_id
            reason_changed = (
                cause == "migration" and old is not None and old_id is not None
                and not old.own and not member.own and old.reason != member.reason
            )
            if old_id == new_id and not reason_changed:
                continue
            entry: dict[str, Any] = {"uid": member.uid, "label": member.label}
            if old_id is not None:
                old_label = old.inherited_from_label
                entry.update(
                    old_source_uid=old.inherited_from_uid, old_source_label=old_label,
                    old_reason=old.reason if cause == "migration" else inherited_flag_reason(old_label),
                )
            if new_id is not None:
                new_label = member.inherited_from_label
                entry.update(source_uid=member.inherited_from_uid, source_label=new_label,
                             reason=inherited_flag_reason(new_label))
                (repointed if old_id is not None and cause != "flag" else stamped).append(entry)
            else:
                lost.add(member.node_id)
                entry["reason"] = entry["old_reason"]
                cleared.append(entry)
        payload: dict[str, Any] = {"cause": cause}
        if anchor is None:
            if stamped or cleared or repointed:
                self._log_change(
                    conn, None, "Schema migration", "flag_cascade", "system",
                    field="flag_overlay", created_at=now,
                    new_value=flag_cascade_json({
                        **payload, "stamped": stamped, "cleared": cleared, "repointed": repointed,
                    }),
                )
            return lost
        payload["anchor_uid"] = anchor.uid
        if judgment_id is not None:
            payload["judgment_id"] = judgment_id
        if cleared_tips:
            payload["cleared_tip_uids"] = list(cleared_tips)
        for operation, members in (
            ("flag_cascade", {"stamped": stamped}),
            ("unflag_cascade", {"cleared": cleared, "repointed": repointed}),
        ):
            if any(members.values()):
                audit_reason = next(group[0]["reason"] for group in members.values() if group)
                self._log_change(
                    conn, anchor.node_id, anchor.label, operation, "system",
                    field="flag_overlay", new_value=flag_cascade_json({**payload, **members}),
                    reason=audit_reason, created_at=now, cascade=cascade,
                )
        return lost

    def list_flag_tips(self) -> list[FlagTipRecord]:
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT n.node_id, n.uid, n.label, n.status, {flag_reason_sql('n')} AS reason,
                       CASE WHEN generation.key IS NULL THEN
                           (SELECT CASE WHEN fh.action = 'flagged' AND fh.reason IS {flag_reason_sql('n')}
                                        THEN fh.created_at END
                            FROM flag_history fh WHERE fh.node_id = n.node_id AND fh.source_node_id IS NULL
                            ORDER BY fh.flag_event_id DESC LIMIT 1)
                       ELSE COALESCE(json_extract(generation.value_json, '$.raised_at'),
                                     event.created_at, generation.updated_at)
                       END AS flagged_at,
                       CASE WHEN json_type(generation.value_json) = 'text'
                            THEN generation.updated_at END AS legacy_install,
                       (n.status = 'provisional' AND n.review_state = 'local_verified'
                        AND EXISTS (SELECT 1 FROM change_log c WHERE c.node_id = n.node_id
                                    AND c.operation = 'unverify' AND c.cascade_id IS NULL))
                            AS repair_pending
                FROM nodes n
                LEFT JOIN project_state_values generation ON generation.key = 'flag_generation:' || n.uid
                LEFT JOIN flag_history event ON event.uid = json_extract(generation.value_json, '$.event')
                WHERE {own_flag_sql('n')} AND n.status != 'prenode'
                """
            ).fetchall()
            if not rows:
                return []
            graph = read_flag_graph(conn)
            pending = any(row["repair_pending"] for row in rows)
            sources = graph.nearest_sources() if pending or len(rows) > 1 else {}
            verification = self._verification_rows(conn) if pending else {}
            result = []
            for row in rows:
                node_id = row["node_id"]
                inherited_from = next((tip for tip in sources.get(node_id, ()) if tip != node_id), None)
                flagged_at = row["flagged_at"]
                if row["legacy_install"] is not None and (
                    event := self._early_v6_event(conn, graph.nodes[node_id], row["legacy_install"])
                ) is not None:
                    flagged_at = event["created_at"]
                repair_pending = False
                if row["repair_pending"] and len(sources.get(node_id, ())) == 1:
                    repair_pending = node_id in self._released_promotions(
                        graph, verification, graph.descendants((node_id,), stable_only=True),
                        lambda member: any(tip != node_id for tip in sources.get(member, ())),
                    )
                result.append(FlagTipRecord(
                    label=row["label"], reason=row["reason"], flagged_at=flagged_at,
                    downstream_affected=len(graph.descendants((node_id,), stable_only=True)) - 1,
                    repair_pending=repair_pending,
                    flag_inherited_from=graph.nodes[inherited_from].label if inherited_from is not None else None,
                ))
            return sorted(result, key=lambda tip: (tip.flagged_at or "", tip.label))

    def _load_flag_history(
        self, conn: sqlite3.Connection, subject: FlagState, changes: Sequence[ChangeLogEntry],
        members: Mapping[int, tuple[str, dict[str, Any]]],
    ) -> list[FlagHistoryRecord]:
        """The node's flag events, oldest first.

        Tip events are its ``flag_history`` rows. Overlay events — the stamps,
        clears, and re-points cascades applied to it — are derived from the
        ``flag_cascade`` / ``unflag_cascade`` rows that list its uid as a member
        (``flag_event_id`` is ``None`` on those).

        One sequence orders both kinds: the change-log id. A tip event writes
        its ``flag_history`` row and its ``flag`` / ``unflag`` / ``reflag``
        change-log row in one transaction, so the node's i-th row of each is
        the same event and the change-log id stands in for the history row; an
        overlay event is its cascade row's id. Timestamps are per-second and
        cannot order events across transactions. Should the two counts ever
        disagree (a history this store did not write), the order falls back to
        timestamp, overlay events before tip events on a tie, then write order
        within a kind."""
        tip_rows = conn.execute(
            """
            SELECT fh.flag_event_id, fh.action, fh.reason, fh.actor, fh.created_at, source.label AS source_label
            FROM flag_history fh
            LEFT JOIN nodes source ON source.node_id = fh.source_node_id
            WHERE fh.node_id = ?
            ORDER BY fh.flag_event_id ASC
            """,
            (subject.node_id,),
        ).fetchall()
        own_change_ids = sorted(
            change.change_id for change in changes
            if change.node_id == subject.node_id and change.operation in {"flag", "unflag", "reflag"}
        )
        paired = len(own_change_ids) == len(tip_rows)
        keyed: list[tuple[tuple[Any, ...], FlagHistoryRecord]] = []
        for index, row in enumerate(tip_rows):
            key = (
                (own_change_ids[index],)
                if paired
                else (row["created_at"], 1, int(row["flag_event_id"]))
            )
            keyed.append(
                (
                    key,
                    FlagHistoryRecord(
                        flag_event_id=row["flag_event_id"],
                        action=row["action"],
                        reason=row["reason"],
                        source_label=row["source_label"],
                        actor=row["actor"],
                        created_at=row["created_at"],
                    ),
                )
            )
        for change in changes:
            match = members.get(change.change_id)
            if match is None:
                continue
            kind, member = match
            source_label = None if kind == "cleared" else member.get("source_label")
            if source_label is None and kind != "cleared" and member.get("source_uid"):
                source = conn.execute(
                    "SELECT label FROM nodes WHERE uid = ?", (member["source_uid"],),
                ).fetchone()
                source_label = source["label"] if source is not None else None
            key = (change.change_id,) if paired else (change.created_at, 0, change.change_id)
            keyed.append(
                (
                    key,
                    FlagHistoryRecord(
                        flag_event_id=None,
                        action="unflagged" if kind == "cleared" else "flagged",
                        reason=member.get("reason"),
                        source_label=source_label,
                        actor="system",
                        created_at=change.created_at,
                    ),
                )
            )
        keyed.sort(key=lambda item: item[0])
        return [item[1] for item in keyed]

    # --- shared-material install ------------------------------------------

    def apply_shared_flag_events(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Write one `flag_history` row per `flag_event` unit.

        `uid` is a portable identity, so the write is an upsert. The subject node
        is required; a cascade source this workspace does not hold leaves the
        nullable `source_node_id` empty, which is what the column says when there
        is no source to name, and so does the judgment the event derives from. The overlay itself is derived and the install's
        derived-state pass recomputes it (sharing.md §"Bulk helpers and their
        order").
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            index = self._node_ids_by_uid(conn)
            for row in rows:
                uid = str(row["uid"])
                source_uid = row.get("source_node_id")
                judgment_id = row.get("judgment_id")
                if not self._shared_judgment_exists(conn, judgment_id):
                    judgment_id = None
                conn.execute(
                    """
                    INSERT INTO flag_history (
                        uid, node_id, action, reason, source_node_id, actor,
                        author_user, judgment_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(uid) DO UPDATE SET
                        node_id = excluded.node_id,
                        action = excluded.action,
                        reason = excluded.reason,
                        source_node_id = excluded.source_node_id,
                        actor = excluded.actor,
                        author_user = excluded.author_user,
                        judgment_id = excluded.judgment_id,
                        created_at = excluded.created_at
                    """,
                    (
                        uid,
                        self._shared_node_id(
                            index, row.get("node_id"), subject=f"flag event {uid}"
                        ),
                        row.get("action"),
                        row.get("reason"),
                        None if source_uid is None else index.get(str(source_uid)),
                        row.get("actor"),
                        row.get("author_user"),
                        judgment_id,
                        row.get("created_at"),
                    ),
                )

    def delete_shared_flag_events(self, unit_ids: Sequence[str]) -> None:
        """Delete the `flag_history` rows a sharing install's result drops.

        One row per `flag_event` unit, by its portable identity (sharing.md
        §"Bulk helpers and their order").
        """
        ids = sorted({str(unit_id) for unit_id in unit_ids})
        if not ids:
            return
        with self._write_transaction() as conn:
            conn.executemany(
                "DELETE FROM flag_history WHERE uid = ?", [(unit_id,) for unit_id in ids]
            )
