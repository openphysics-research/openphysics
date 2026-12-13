"""Table owner for `node_review_judgments`.

Per-node verdicts are first-class append-only rows. Each `judge_node` call
appends one immutable row, then the *system* derives the node's review state
from the verdict against the configured `workflow.review_threshold`: a verdict
strictly less severe than the threshold applies the local review pass
(`_apply_review_pass_in_conn`), a blocking verdict direct-flags the node with
the feedback as the flag reason, and a below-threshold verdict on a
direct-flagged node clears the flag when the actor may clear flags (human
always; agent iff the effective `workflow.auto_flag_clearing`). Flag events
produced here carry the `judgment_id` linkage on `flag_history`; the
nodes/flag_history writes themselves stay with their owning mixins
(`flags.py`, `node_lifecycle.py`).

`origin` separates the two parties that reach this derivation. A `review`
verdict is a Reviewer's pass over the node and drives every branch above. An
`incidental` verdict is a defect noticed outside a review pass, raised by any
agent through `graph.flag_node`: its blocking arm is the same flag, and below
the threshold it is an annotation only — no review pass, no flag clear, and
inert to the judgment-derived clear (`_agent_clearable_judgment`).
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Sequence

from ..common import Actor, effective_workflow_flag, utc_now
from ..errors import ValidationError
from ..vocab import VERDICT
from .flag_state import flag_states, own_flag_sql, own_flag_tip, read_flag_graph
from .node_models import NodeReviewJudgmentRecord
from .product_judgments import _verdict_meets_threshold


_VERDICT_SET = frozenset(VERDICT.members)
_ORIGIN_SET = frozenset({"review", "incidental"})


class _NodeReviewJudgmentsMixin:
    """Writes and reads for the `node_review_judgments` table."""

    def review_threshold(self) -> str:
        """The configured `workflow.review_threshold` (verdicts strictly less
        severe than it confer the review pass; it and worse block/flag)."""
        workflow = self.load_config().get("workflow") or {}
        return workflow.get("review_threshold") or VERDICT.default

    def judge_node(
        self,
        *,
        label: str,
        verdict: str,
        feedback: str,
        suggested_diff: str | None = None,
        role_set: str | None = None,
        actor: Actor = "agent",
        origin: str = "review",
        judgment_id: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Append one verdict row for a stable node and derive its state.

        ``origin`` is ``review`` (a Reviewer's pass over the node) or
        ``incidental`` (a defect noticed outside one). Writes a `change_log`
        row with `operation='judge_node'` either way. State effects (returned
        in ``effects``):

        - ``review_pass`` — passing review-origin verdict on a provisional
          node; promotion to verified follows on dependency closure.
        - ``flagged`` — blocking verdict raises an own flag with the feedback
          as its reason. Descendants can inherit that concern.
        - ``unflagged`` — passing review-origin verdict on a direct-flagged
          node, when the actor may clear flags.
        - ``flag_stands`` — passing review-origin verdict on a direct-flagged
          node while agent flag clearing is disabled; the judgment stands as a
          clear-suggestion for the user.
        - ``inherited_flag_stands`` — passing review-origin verdict on a node
          whose concern comes from an ancestor. Inheritance follows the
          remaining upstream own flags.
        - ``recorded`` — no state change: a passing verdict on an already
          verified/locked node, or any passing incidental verdict (the row is
          the whole act).
        """
        self._require_initialized()
        if verdict not in _VERDICT_SET:
            raise ValidationError(f"verdict must be one of {sorted(_VERDICT_SET)}.")
        if origin not in _ORIGIN_SET:
            raise ValidationError(f"origin must be one of {sorted(_ORIGIN_SET)}.")
        self._validate_actor(actor)
        # A review pass names the party that judged the node: `nodes.reviewed_by`
        # is deliberately the `('agent','human')` subset, unlike the same row's
        # full-vocabulary `status_changed_by`, because the review pass is a
        # Reviewer's graph-level promotion-gate judgement — the system
        # *derives* promotion from a pass, it never casts one. Rejecting the
        # actor here keeps both CHECKs exactly as the contract writes them and
        # keeps `node_review_judgments.actor`'s reserved `system` member intact
        # for a future system-authored row that confers no review pass.
        if actor == "system":
            raise ValidationError(
                "judge_node actor must be 'agent' or 'human'; a review verdict is a "
                "reviewer's judgement and the system does not cast one."
            )
        feedback_text = self._require_text("feedback", feedback)
        ident = self._normalize_optional_identifier(judgment_id, prefix="judgment")
        threshold = self.review_threshold()
        now = utc_now()
        with self._write_transaction() as conn:
            node_id = self._resolve_node_id(conn, label, allow_drafts=False)
            row = self._get_node_row(conn, node_id)
            conn.execute(
                """
                INSERT INTO node_review_judgments (
                    judgment_id, node_id, node_label_snapshot, role_set, actor,
                    origin, verdict, suggested_diff, feedback, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ident,
                    node_id,
                    row["label"],
                    self._optional_text(role_set),
                    actor,
                    origin,
                    verdict,
                    self._optional_text(suggested_diff),
                    feedback_text,
                    now,
                ),
            )
            cascade = self._new_cascade_mark(row["label"], judgment_id=ident)
            self._log_change(
                conn,
                node_id,
                row["label"],
                "judge_node",
                actor,
                field="verdict",
                new_value=verdict,
                created_at=now,
                session_id=session_id,
                cascade=cascade,
            )
            effects: list[str] = []
            clear = None
            result_flag = None
            if _verdict_meets_threshold(verdict, threshold):
                # The passing arm is the *review* pass, and only a review-origin
                # verdict casts one. An incidental verdict below the threshold
                # is one agent's aside about a node nobody asked it to review:
                # it is not the graph-level promotion-gate judgement the pass
                # confers, and it carries none of the standing a flag clear
                # answers. So the row lands (evidence, readable, linked where a
                # read resolves judgments) and nothing else moves.
                if origin == "review":
                    flag = flag_states(conn, rows=(row,))[node_id]
                    if flag.own:
                        if actor == "human" or self._agent_flag_clearing_enabled():
                            clear = self._unflag_in_conn(
                                conn, node_id, actor=actor, now=now, judgment_id=ident, cascade=cascade,
                            )
                            effects.append("unflagged")
                        else:
                            self._bind_flag_review(conn, flag, ident)
                            effects.append("flag_stands")
                    elif flag.flagged:
                        effects.append("inherited_flag_stands")
                    if clear is None:
                        result_flag = flag
                    row = self._get_node_row(conn, node_id)
                    if row["status"] == "provisional":
                        promoted = self._apply_review_pass_in_conn(
                            conn, node_id, actor=actor, now=now, cascade=cascade,
                            flag=flag if clear is None else None,
                        )
                        effects.append("review_pass")
                        if promoted and clear is not None and clear.unflagged:
                            graph = read_flag_graph(conn)
                            unflagged = set(clear.unflagged)
                            released = {
                                flag.node_id for flag in graph.nodes.values()
                                if flag.label in unflagged
                            }
                            flags = graph.derive()
                            clear.reopened = sorted(
                                flags[reopened].label for reopened in
                                self._flag_clear_frontier(conn, graph, flags, released)
                            )
            else:
                # A blocking verdict always lands a flag event carrying *this*
                # judgment's id, even when the node is already a direct tip
                # under an identical feedback string: the linkage is what
                # `_load_active_flag_judgment` resolves, so without a fresh
                # event an older judgment would keep rendering — wrong actor,
                # wrong timestamp, and a dropped `suggested_diff`. Asserted
                # rather than assumed so `effects` never claims a flag the
                # store did not write.
                flagged = self._flag_in_conn(
                    conn,
                    node_id,
                    reason=feedback_text,
                    actor=actor,
                    now=now,
                    judgment_id=ident,
                    cascade=cascade,
                )
                if not flagged:  # pragma: no cover - unreachable: judgment-linked
                    raise AssertionError(
                        "a blocking judgment must produce a flag event carrying its judgment_id"
                    )
                effects.append("flagged")
            if not effects:
                effects.append("recorded")
            node = self._load_node(conn, node_id, flag=result_flag)
        return {
            "judgment_id": ident,
            "node_id": node_id,
            "node_label_snapshot": node.label,
            "role_set": self._optional_text(role_set),
            "actor": actor,
            "origin": origin,
            "verdict": verdict,
            "suggested_diff": self._optional_text(suggested_diff),
            "feedback": feedback_text,
            "created_at": now,
            "threshold": threshold,
            "effects": effects,
            "clear": clear,
            "node": node,
        }

    def _agent_flag_clearing_enabled(self) -> bool:
        return effective_workflow_flag(self.load_config(), "auto_flag_clearing")

    def suggest_next_review_node(
        self, *, session_key: str | None = None, recent: int = 5
    ) -> dict[str, Any] | None:
        """The advisory next node for a reviewer's crawl.

        Candidates are the reviewable set: provisional, unreviewed, unflagged
        nodes every one of whose dependencies is trusted — ``verified``/
        ``locked`` **or** ``local_verified`` (a standing pass pending closure
        counts, so the crawl advances past the promotion frontier) — and
        unflagged. Among them, prefer the candidate whose dependencies overlap
        most with what the calling agent recently touched (its last ``recent``
        judgments and their dependencies, read from the per-dispatch
        ``session_artifact_records`` bucket keyed by ``session_key``), then
        the one introducing the fewest dependencies outside that set, then
        the oldest. Returns ``{"label", "reviewable"}`` (``reviewable`` is the
        candidate-pool size) or ``None`` when nothing is reviewable.
        """
        self._require_initialized()
        with self._connect() as conn:
            graph = read_flag_graph(conn)
            flags = graph.derive()
            candidates = [
                row for row in conn.execute(
                    """
                    SELECT n.node_id, n.label, n.created_at
                    FROM nodes n
                    WHERE n.status = 'provisional' AND n.review_state = 'unreviewed'
                      AND NOT EXISTS (
                          SELECT 1 FROM dependencies d JOIN nodes p ON p.node_id = d.depends_on_node_id
                          WHERE d.node_id = n.node_id
                            AND p.status NOT IN ('verified', 'locked') AND p.review_state != 'local_verified'
                      )
                    ORDER BY n.created_at, n.node_id
                    """
                )
                if not flags[row["node_id"]].flagged and not any(
                    flags[parent].flagged for parent in graph.parents.get(row["node_id"], ())
                )
            ]
            if not candidates:
                return None
            touched: set[int] = set()
            if session_key is not None:
                judged_rows = conn.execute(
                    """
                    SELECT j.node_id
                    FROM session_artifact_records r
                    JOIN node_review_judgments j ON j.judgment_id = r.artifact_ref
                    WHERE r.subagent_session_id = ? AND r.artifact_kind = 'judgment'
                    ORDER BY r.record_id DESC
                    LIMIT ?
                    """,
                    (session_key, int(recent)),
                ).fetchall()
                judged_ids = [int(row["node_id"]) for row in judged_rows if row["node_id"] is not None]
                touched.update(judged_ids)
                for judged_id in judged_ids:
                    touched.update(
                        int(row["depends_on_node_id"])
                        for row in conn.execute(
                            "SELECT depends_on_node_id FROM dependencies WHERE node_id = ?",
                            (judged_id,),
                        ).fetchall()
                    )
            scored = []
            for index, row in enumerate(candidates):
                deps = graph.parents.get(row["node_id"], set())
                overlap = len(deps & touched)
                unseen = len(deps - touched)
                # Highest overlap wins; fewest unseen dependencies next; the
                # candidate ORDER BY (oldest first) settles the rest via index.
                scored.append((-overlap, unseen, index, row["label"]))
            scored.sort()
        return {"label": scored[0][3], "reviewable": len(candidates)}

    def list_node_review_judgments(
        self,
        *,
        label: str | None = None,
        node_id: int | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        self._require_initialized()
        clauses: list[str] = []
        params: list[Any] = []
        if label is not None:
            clauses.append("node_label_snapshot = ?")
            params.append(str(label))
        if node_id is not None:
            clauses.append("node_id = ?")
            params.append(int(node_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT judgment_id, node_id, node_label_snapshot, role_set, actor,
                       origin, verdict, suggested_diff, feedback, created_at
                FROM node_review_judgments
                {where}
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (*params, int(limit)),
            ).fetchall()
        return [self._node_review_judgment_row_to_dict(row) for row in rows]

    def _node_review_judgment_row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "judgment_id": row["judgment_id"],
            "node_id": row["node_id"],
            "node_label_snapshot": row["node_label_snapshot"],
            "role_set": row["role_set"],
            "actor": row["actor"],
            "origin": row["origin"],
            "verdict": row["verdict"],
            "suggested_diff": row["suggested_diff"],
            "feedback": row["feedback"],
            "created_at": row["created_at"],
        }

    def _agent_clearable_judgment(
        self, conn: sqlite3.Connection, node_id: int, *, threshold: str
    ) -> sqlite3.Row | None:
        """The judgment that qualifies this node's flag for a judgment-derived
        clear: the node carries a *direct* flag (inherited overlays clear with
        their tip), and the review bound to the standing concern is strictly
        below ``threshold``. For concerns that predate generations, check the
        original event ordering.

        A below-threshold incidental verdict leaves the review binding alone.
        For legacy concerns, the ordering check also considers only reviews.
        """
        flag = own_flag_tip(conn, node_id)
        if flag is None:
            return None
        concern = self._flag_concern(conn, flag.uid)
        legacy_install = None if concern is None else concern.get("legacy_install")
        if concern is not None and legacy_install is None:
            review_id = concern.get("review")
            if review_id is None:
                return None
            row = self._flag_judgment_row(conn, node_id, review_id)
            if row is not None and row["origin"] == "review" and _verdict_meets_threshold(row["verdict"], threshold):
                return row
            return None
        row = conn.execute(
            """
            SELECT judgment_id, node_id, node_label_snapshot, role_set, actor,
                   origin, verdict, suggested_diff, feedback, created_at,
                   rowid AS insertion_id
            FROM node_review_judgments
            WHERE node_id = ? AND origin = 'review'
            ORDER BY created_at DESC, rowid DESC
            LIMIT 1
            """,
            (int(node_id),),
        ).fetchone()
        if row is None:
            return None
        event = self._matching_flag_event(conn, flag) if legacy_install is None else self._early_v6_event(
            conn, flag, legacy_install, review_id=row["judgment_id"],
        )
        if event is None:
            return None
        if not self._judgment_postdates_flag(conn, row, event):
            return None
        if not _verdict_meets_threshold(row["verdict"], threshold):
            return None
        return row

    def _judgment_postdates_flag(
        self, conn: sqlite3.Connection, judgment: sqlite3.Row, event: sqlite3.Row
    ) -> bool:
        """Whether ``judgment`` was cast after the 'flagged' ``event`` — the
        temporal guard behind every judgment-derived clear.

        ``utc_now`` has second granularity, so a judgment cast in the same second
        as the flag it answers is indistinguishable by timestamp alone, and a
        bare ``>=`` would let a judgment cast *before* the flag qualify. Equal
        timestamps therefore fall back to insertion order, and only where it is
        decidable: when the event links a judgment, ``node_review_judgments``
        rowids order the two rows within that second, and a candidate inserted
        after the linked one is genuinely the later verdict (the linked row
        itself is the verdict the flag derives *from*, never an answer to it).
        A same-second event with no linkage — a user/plain flag, an
        edit-cascade or overlay stamp — carries no such ordering against the
        judgment table, so the flag stands."""
        if judgment["created_at"] > event["created_at"]:
            return True
        if judgment["created_at"] < event["created_at"] or event["judgment_id"] is None:
            return False
        linked = conn.execute(
            "SELECT rowid AS insertion_id FROM node_review_judgments WHERE judgment_id = ?",
            (event["judgment_id"],),
        ).fetchone()
        if linked is None:
            return False
        return int(judgment["insertion_id"]) > int(linked["insertion_id"])

    def sweep_agent_clearable_flags(self) -> dict[str, Any]:
        """Clear every direct flag whose most recent judgment is below the
        review threshold and newer than the flag. Run when the effective
        `workflow.auto_flag_clearing` flips on, so judgments the toggle
        previously held record-only take effect at once. Returns
        ``{"cleared": [labels]}``."""
        self._require_initialized()
        threshold = self.review_threshold()
        now = utc_now()
        cleared: list[str] = []
        with self._write_transaction() as conn:
            rows = conn.execute(
                f"SELECT n.node_id, n.label FROM nodes n WHERE {own_flag_sql('n')} ORDER BY n.node_id"
            ).fetchall()
            eligible = []
            for row in rows:
                judgment = self._agent_clearable_judgment(conn, row["node_id"], threshold=threshold)
                if judgment is not None:
                    eligible.append((row["node_id"], judgment["judgment_id"]))
            if eligible:
                graph = read_flag_graph(conn)
                before = graph.derive()
                anchor = graph.nodes[eligible[0][0]]
                cascade = self._new_cascade_mark(anchor.label)
                tips = []
                for node_id, judgment_id in eligible:
                    flag = graph.nodes[node_id]
                    tips.append(flag.uid)
                    self._write_own_flag(
                        conn, flag, raising=False, reason=flag.reason, actor="system", now=now,
                        judgment_id=judgment_id,
                    )
                    graph.set_own(node_id, False, None)
                    cleared.append(flag.label)
                after = graph.derive()
                lost = self._record_inheritance_change(
                    conn, before, after, anchor=anchor, cause="sweep", now=now,
                    cascade=cascade, cleared_tips=tips,
                )
                self._promote_released_flags(
                    conn, graph, after, lost | {node_id for node_id, _ in eligible},
                    now=now, cascade=cascade,
                )
        return {"cleared": cleared}

    def _judgment_row_to_record(self, row: sqlite3.Row) -> NodeReviewJudgmentRecord:
        return NodeReviewJudgmentRecord(
            judgment_id=row["judgment_id"],
            verdict=row["verdict"],
            feedback=row["feedback"],
            suggested_diff=row["suggested_diff"],
            role_set=row["role_set"],
            actor=row["actor"],
            origin=row["origin"],
            created_at=row["created_at"],
        )

    def _load_clear_suggestion_judgment(
        self, conn: sqlite3.Connection, node_id: int
    ) -> NodeReviewJudgmentRecord | None:
        """The below-threshold judgment standing against this node's live flag
        while agent flag clearing is disabled — the user-facing unflag
        suggestion. None when clearing is enabled (a qualifying judgment would
        already have cleared the flag, and the sweep handles the flip)."""
        if self._agent_flag_clearing_enabled():
            return None
        row = self._agent_clearable_judgment(
            conn, node_id, threshold=self.review_threshold()
        )
        return None if row is None else self._judgment_row_to_record(row)

    def _load_active_flag_judgment(
        self, conn: sqlite3.Connection, node_id: int
    ) -> NodeReviewJudgmentRecord | None:
        """The judgment that raised the standing concern, if it has one."""
        flag = own_flag_tip(conn, node_id)
        if flag is None:
            return None
        event = self._standing_flag_event(conn, flag)
        if event is None or event["judgment_id"] is None:
            return None
        row = self._flag_judgment_row(conn, node_id, event["judgment_id"])
        return None if row is None else self._judgment_row_to_record(row)

    @staticmethod
    def _flag_judgment_row(
        conn: sqlite3.Connection, node_id: int, judgment_id: str
    ) -> sqlite3.Row | None:
        return conn.execute(
            """
            SELECT judgment_id, node_id, node_label_snapshot, role_set, actor,
                   origin, verdict, suggested_diff, feedback, created_at
            FROM node_review_judgments
            WHERE judgment_id = ? AND node_id = ?
            """,
            (judgment_id, node_id),
        ).fetchone()

    def active_flag_judgment(self, *, label: str) -> dict[str, Any] | None:
        """Public read of :meth:`_load_active_flag_judgment` for a flagged node
        (None when the node is unflagged or its flag has no judgment behind it)."""
        self._require_initialized()
        with self._connect() as conn:
            node_id = self._resolve_node_id(conn, label, allow_drafts=False)
            record = self._load_active_flag_judgment(conn, node_id)
        if record is None:
            return None
        return {
            "judgment_id": record.judgment_id,
            "verdict": record.verdict,
            "feedback": record.feedback,
            "suggested_diff": record.suggested_diff,
            "role_set": record.role_set,
            "actor": record.actor,
            "origin": record.origin,
            "created_at": record.created_at,
        }

    # --- shared-material install ------------------------------------------

    def apply_shared_node_review_judgments(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Write one `node_review_judgments` row per `node_review_judgment` unit.

        `judgment_id` is a portable identity, so the write is an upsert. The
        subject is nullable — a judgment outlives the node it was cast on — so a
        node this workspace does not hold leaves `node_id` empty and
        `node_label_snapshot` says what the verdict was about (sharing.md
        §"Bulk helpers and their order").
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            index = self._node_ids_by_uid(conn)
            for row in rows:
                node_uid = row.get("node_id")
                conn.execute(
                    """
                    INSERT INTO node_review_judgments (
                        judgment_id, node_id, node_label_snapshot, role_set,
                        actor, author_user, origin, verdict, suggested_diff,
                        feedback, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(judgment_id) DO UPDATE SET
                        node_id = excluded.node_id,
                        node_label_snapshot = excluded.node_label_snapshot,
                        role_set = excluded.role_set,
                        actor = excluded.actor,
                        author_user = excluded.author_user,
                        origin = excluded.origin,
                        verdict = excluded.verdict,
                        suggested_diff = excluded.suggested_diff,
                        feedback = excluded.feedback,
                        created_at = excluded.created_at
                    """,
                    (
                        str(row["judgment_id"]),
                        None if node_uid is None else index.get(str(node_uid)),
                        row.get("node_label_snapshot"),
                        row.get("role_set"),
                        row.get("actor"),
                        row.get("author_user"),
                        row.get("origin"),
                        row.get("verdict"),
                        row.get("suggested_diff"),
                        row.get("feedback"),
                        row.get("created_at"),
                    ),
                )

    def delete_shared_node_review_judgments(self, unit_ids: Sequence[str]) -> None:
        """Delete the `node_review_judgments` rows a sharing install's result drops.

        One row per `node_review_judgment` unit, by its portable identity (sharing.md
        §"Bulk helpers and their order").

        A flag event linked to a deleted judgment keeps the event with the link
        cleared.
        """
        ids = sorted({str(unit_id) for unit_id in unit_ids})
        if not ids:
            return
        with self._write_transaction() as conn:
            conn.executemany(
                "DELETE FROM node_review_judgments WHERE judgment_id = ?", [(unit_id,) for unit_id in ids]
            )

    @staticmethod
    def _shared_judgment_exists(conn: sqlite3.Connection, judgment_id: Any) -> bool:
        """Whether a published judgment reference names a row that is here."""
        if judgment_id is None:
            return False
        return (
            conn.execute(
                "SELECT 1 FROM node_review_judgments WHERE judgment_id = ? LIMIT 1",
                (str(judgment_id),),
            ).fetchone()
            is not None
        )
