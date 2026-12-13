"""Table owner for `node_edit_proposals` — the node-edit proposal vestibule.

An agent proposes a concrete edit; the user reviews the actual diff and accepts
or rejects it. Proposing is ungated because a proposal writes nothing to its
subject: no flag, no edit permission, no severity inflation. The authorization is
the user's accept, and the integrity mechanism is the ordinary edit cascade,
which fires unchanged because accept applies the edit through the human write
path.

Subjects are `nodes` rows of either kind. A stable node accepts all six
proposable fields; a prenode husk accepts `content` and `description` only,
because a prenode carries no variable or assumption metadata and its declared
dependencies live on `draft_handles`. `subject_kind` is derived from the
subject's status at read time and never stored.

Rows are a pending queue, wiped on accept and on reject. The durable record is
`change_log`: `propose_edit`, then `accept_edit_proposal` (carrying the proposer
attribution in `reason`) or `reject_edit_proposal`.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Iterable, Mapping, Sequence

from ..common import NodeRecord, normalize_label, stable_hash, utc_now
from ..errors import ConflictError, NotFoundError, ValidationError
from ..tex_check import format_tex_errors_for_user, validate_node_content
from ._internal import new_uid
from .flag_state import FlagState, flag_states


# Every field a proposal may carry, in the order they render.
PROPOSABLE_FIELDS: tuple[str, ...] = (
    "content",
    "description",
    "dependencies",
    "variables_introduced",
    "variables_used",
    "assumptions",
)

# A prenode holds only these two: `node_variables` / `node_assumptions` are
# stable-node metadata, and a draft's dependencies live on
# `draft_handles.declared_dependencies`.
PRENODE_PROPOSABLE_FIELDS: tuple[str, ...] = ("content", "description")

# Stored as canonical JSON arrays; the rest are stored as plain text.
_LIST_FIELDS: frozenset[str] = frozenset(
    {"dependencies", "variables_introduced", "variables_used", "assumptions"}
)


class _ProposalsMixin:
    """Writes and reads for the `node_edit_proposals` table."""

    # --- propose ---------------------------------------------------------

    def propose_node_edit(
        self,
        *,
        label: str,
        content: str | None = None,
        description: str | None = None,
        dependencies: Sequence[str] | None = None,
        variables_introduced: Sequence[str] | None = None,
        variables_used: Sequence[str] | None = None,
        assumptions: Sequence[str] | None = None,
        rationale: str,
        proposer: str | None = None,
    ) -> dict[str, Any]:
        """Record one proposed edit against a stable node or a prenode husk.

        `label` is a current stable label or a `draft:` handle. At least one
        field must be proposed. Stable-node dependencies are resolved here so a
        typo fails at propose time rather than at the user's accept. Nothing is
        written to the subject.
        """

        self._require_initialized()
        rationale_text = self._require_text("rationale", rationale)
        proposer_name = self._optional_text(proposer) or "agent"
        supplied: dict[str, Any] = {
            "content": content,
            "description": description,
            "dependencies": dependencies,
            "variables_introduced": variables_introduced,
            "variables_used": variables_used,
            "assumptions": assumptions,
        }
        proposed_fields = [
            name for name in PROPOSABLE_FIELDS if supplied[name] is not None
        ]
        if not proposed_fields:
            raise ValidationError(
                "A proposal must propose at least one of "
                f"{', '.join(PROPOSABLE_FIELDS)}."
            )
        with self._write_transaction() as conn:
            subject = self._proposal_subject_row(conn, label)
            is_prenode = subject["status"] == "prenode"
            if is_prenode:
                unsupported = [
                    name
                    for name in proposed_fields
                    if name not in PRENODE_PROPOSABLE_FIELDS
                ]
                if unsupported:
                    raise ValidationError(
                        f"Prenode {subject['label']} accepts proposals for "
                        f"{' and '.join(PRENODE_PROPOSABLE_FIELDS)} only; "
                        f"cannot propose {', '.join(unsupported)}."
                    )
            proposed: dict[str, Any] = {}
            for name in proposed_fields:
                value = supplied[name]
                if name == "dependencies":
                    dep_ids, _ = self._resolve_dependencies(
                        conn, value, allow_drafts=False, surface="stable"
                    )
                    # Sorted like every dependency read: stored caller-order
                    # would render a false diff against the alphabetical
                    # `current` and read as a change where none is proposed.
                    proposed[name] = sorted(self._labels_for_ids(conn, dep_ids))
                elif name in _LIST_FIELDS:
                    proposed[name] = self._normalize_text_list(value)
                elif name == "content" and not is_prenode:
                    # Fail the agent's propose, not the user's accept: the
                    # stable apply path refuses invalid TeX, and a proposal
                    # that can never apply is dead weight in the queue (the
                    # same reasoning that resolves dependencies above).
                    text_value = self._require_text(name, str(value))
                    tex_errors = validate_node_content(text_value)
                    if tex_errors:
                        raise ValidationError(
                            "Stable node content has invalid TeX. "
                            f"{format_tex_errors_for_user(tex_errors)}"
                        )
                    proposed[name] = text_value
                else:
                    proposed[name] = self._require_text(name, str(value))
            now = utc_now()
            base_hash = self._proposal_base_digest(conn, subject)
            conn.execute(
                """
                INSERT INTO node_edit_proposals (
                    uid, subject_node_id, subject_label_snapshot, content, description,
                    dependencies, variables_introduced, variables_used, assumptions,
                    base_hash, rationale, proposer, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_uid("prop"),
                    subject["node_id"],
                    subject["label"],
                    *(self._proposal_column(proposed, name) for name in PROPOSABLE_FIELDS),
                    base_hash,
                    rationale_text,
                    proposer_name,
                    now,
                ),
            )
            proposal_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            self._log_change(
                conn,
                subject["node_id"],
                subject["label"],
                "propose_edit",
                "agent",
                new_value=rationale_text,
                reason=proposer_name,
                created_at=now,
            )
        return {
            "id": proposal_id,
            "subject_kind": "prenode" if is_prenode else "node",
            "subject": subject["label"],
            "subject_label_snapshot": subject["label"],
            "proposer": proposer_name,
            "rationale": rationale_text,
            "created_at": now,
            "proposed_fields": [
                name for name in PROPOSABLE_FIELDS if name in proposed
            ],
        }

    # --- read ------------------------------------------------------------

    def list_node_edit_proposals(self) -> list[dict[str, Any]]:
        """Every pending proposal, joined to its subject's live state.

        `current` carries the subject's present value for exactly the fields the
        proposal names, so the caller diffs the two without a second read.
        `stale` recomputes the base digest: true means the subject moved since
        the proposal was written and accept will refuse it.
        """

        self._require_initialized()
        with self._read_transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM node_edit_proposals ORDER BY id ASC"
            ).fetchall()
            if not rows:
                return []
            subject_ids = sorted({int(row["subject_node_id"]) for row in rows})
            placeholders = ",".join("?" for _ in subject_ids)
            subjects = {
                int(subject["node_id"]): subject
                for subject in conn.execute(
                    f"SELECT * FROM nodes WHERE node_id IN ({placeholders})",
                    tuple(subject_ids),
                ).fetchall()
            }
            flags = flag_states(conn, rows=subjects.values())
            # A subject row cannot be missing: the FK cascades, so a deleted
            # subject takes its proposals with it.
            return [
                self._proposal_entry(
                    conn, row, subjects[row["subject_node_id"]], flags[row["subject_node_id"]]
                )
                for row in rows
            ]

    def pending_proposal_ids_by_label(self) -> dict[str, list[int]]:
        """Pending proposal ids per subject label — one query for the whole graph."""

        self._require_initialized()
        with self._read_transaction() as conn:
            return self._load_pending_proposal_ids_by_label(conn)

    def _load_pending_proposal_ids_by_label(
        self, conn: sqlite3.Connection
    ) -> dict[str, list[int]]:
        """Connection-scoped body of :meth:`pending_proposal_ids_by_label`, so
        the graph snapshot reads it in the same transaction as the nodes it
        marks."""
        rows = conn.execute(
            """
            SELECT n.label AS label, p.id AS id
            FROM node_edit_proposals p
            JOIN nodes n ON n.node_id = p.subject_node_id
            ORDER BY p.id ASC
            """
        ).fetchall()
        grouped: dict[str, list[int]] = {}
        for row in rows:
            grouped.setdefault(row["label"], []).append(int(row["id"]))
        return grouped

    # --- accept / reject -------------------------------------------------

    def accept_node_edit_proposal(self, *, proposal_id: int) -> NodeRecord:
        """Apply a pending proposal as the user's own edit, then wipe the row.

        A stable subject goes through `_store_node_internal` with
        `actor='human'` — the same path the dashboard's node write takes — so
        `_validate_editable`, the substantive-edit cascade, and the per-field
        `update` rows all behave exactly as they do for a hand edit. A locked
        subject refuses there and the whole transaction rolls back, proposal row
        included.

        A prenode husk cannot go through `store_node` (it refuses prenodes) nor
        `store_prenode` (it refuses a resolved draft), which is the gap this
        vestibule exists to cover. It shares the direct human text amendment
        path: an open prenode invalidates reviews on substantive edits, while
        rewriting a resolved husk's content clears its Stage content-dirty links.
        """

        self._require_initialized()
        with self._write_transaction() as conn:
            row = self._proposal_row(conn, proposal_id)
            subject = self._get_node_row(conn, int(row["subject_node_id"]))
            if self._proposal_base_digest(conn, subject) != row["base_hash"]:
                raise ConflictError(
                    f"Proposal {proposal_id} no longer applies: "
                    f"{subject['label']} changed since proposed; re-propose."
                )
            proposed = self._proposal_proposed_values(row)
            now = utc_now()
            node_id = int(subject["node_id"])
            if subject["status"] == "prenode":
                self._edit_prenode_text_in_conn(conn, subject, proposed, now=now)
            else:
                # The public `store_node` opens its own write transaction, which
                # would deadlock against this one; `_store_node_internal` is the
                # same code path with the connection handed in — how
                # `store_nodes_batch` reaches it too.
                # The subject is the row this proposal was written against, so
                # the write is an update by construction — `may_update` states
                # that rather than meeting the existing-label refusal.
                self._store_node_internal(
                    label=subject["label"],
                    actor="human",
                    may_update=True,
                    conn=conn,
                    **proposed,
                )
            self._log_change(
                conn,
                node_id,
                subject["label"],
                "accept_edit_proposal",
                "human",
                new_value=row["rationale"],
                reason=row["proposer"],
                created_at=now,
            )
            conn.execute(
                "DELETE FROM node_edit_proposals WHERE id = ?", (int(row["id"]),)
            )
            return self._load_node(conn, node_id)

    def accept_and_clear_node_edit_proposal(
        self, *, proposal_id: int, flag_token: str | None, reason: str | None = None,
    ) -> dict[str, Any]:
        """Accept and clear the concern shown on the card in a single write."""
        self._require_initialized()
        with self.atomic_write_batch(expected=(ConflictError, ValidationError)) as conn:
            proposal = self._proposal_row(conn, proposal_id)
            node_id = int(proposal["subject_node_id"])
            flag = flag_states(conn, (node_id,))[node_id]
            if flag.own and flag_token is None:
                raise ConflictError(f"Review the flag on {flag.label} before clearing it.")
            if not flag.own:
                self._unflag_in_conn(
                    conn, node_id, actor="human", now=utc_now(), flag_token=flag_token,
                )
            self.accept_node_edit_proposal(proposal_id=proposal_id)
            clear = self._unflag_in_conn(
                conn, node_id, actor="human", now=utc_now(),
                flag_token=flag_token, reason=self._optional_text(reason),
            )
            return {"accept": "accepted", "node": self._load_node(conn, node_id), "clear": clear}

    def reject_node_edit_proposal(
        self, *, proposal_id: int, reason: str | None = None
    ) -> dict[str, Any]:
        """Discard a pending proposal, recording the rejection in `change_log`."""

        self._require_initialized()
        with self._write_transaction() as conn:
            row = self._proposal_row(conn, proposal_id)
            subject = self._get_node_row(conn, int(row["subject_node_id"]))
            self._log_change(
                conn,
                int(subject["node_id"]),
                subject["label"],
                "reject_edit_proposal",
                "human",
                old_value=row["rationale"],
                reason=self._optional_text(reason),
                created_at=utc_now(),
            )
            conn.execute(
                "DELETE FROM node_edit_proposals WHERE id = ?", (int(row["id"]),)
            )
            return {
                "proposal_id": int(row["id"]),
                "subject_kind": "prenode" if subject["status"] == "prenode" else "node",
                "subject": subject["label"],
                "rejected": True,
            }

    # --- helpers ---------------------------------------------------------

    def _proposal_subject_row(
        self, conn: sqlite3.Connection, label: str
    ) -> sqlite3.Row:
        """The `nodes` row a proposal addresses — stable label or `draft:` handle.

        A prenode's `nodes.label` *is* its draft handle, so one lookup serves
        both; a bare label can never normalize into the `draft:` namespace.
        """
        text = str(label).strip()
        resolved = (
            self._normalize_draft_handle(text)
            if self._is_draft_label(text)
            else normalize_label(text)
        )
        row = conn.execute(
            "SELECT * FROM nodes WHERE label = ?", (resolved,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"No node or prenode found for {resolved}.")
        return row

    def _proposal_row(self, conn: sqlite3.Connection, proposal_id: int) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM node_edit_proposals WHERE id = ?", (int(proposal_id),)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Edit proposal not found: {proposal_id}")
        return row

    def _proposal_column(self, proposed: dict[str, Any], name: str) -> str | None:
        """One proposal column's stored form: canonical JSON for a list field."""
        if name not in proposed:
            return None
        value = proposed[name]
        if name in _LIST_FIELDS:
            return json.dumps(value, separators=(",", ":"))
        return str(value)

    def _proposal_proposed_values(self, row: sqlite3.Row) -> dict[str, Any]:
        """The proposal's non-NULL fields, decoded back to their live shapes."""
        values: dict[str, Any] = {}
        for name in PROPOSABLE_FIELDS:
            stored = row[name]
            if stored is None:
                continue
            values[name] = (
                self._load_json_string_list(stored) if name in _LIST_FIELDS else stored
            )
        return values

    def _proposal_base_digest(
        self, conn: sqlite3.Connection, subject: sqlite3.Row
    ) -> str:
        """Digest of the subject's current proposable-field values.

        The one staleness helper: propose pins it, accept re-checks it, and the
        listing recomputes it to mark a proposal stale.
        """
        return stable_hash(self._proposal_current_values(conn, subject))

    def _proposal_current_values(
        self,
        conn: sqlite3.Connection,
        subject: sqlite3.Row,
        fields: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """The subject's live values for `fields` (default: all it can hold)."""
        node_id = int(subject["node_id"])
        holds = (
            PRENODE_PROPOSABLE_FIELDS
            if subject["status"] == "prenode"
            else PROPOSABLE_FIELDS
        )
        wanted = holds if fields is None else [f for f in holds if f in set(fields)]
        current: dict[str, Any] = {}
        introduced: list[str] | None = None
        used: list[str] | None = None
        for name in wanted:
            if name in ("content", "description"):
                current[name] = subject[name]
            elif name == "dependencies":
                current[name] = self._load_dependency_labels(conn, node_id)
            elif name == "assumptions":
                current[name] = self._load_assumptions(conn, node_id)
            else:
                if introduced is None:
                    introduced, used = self._load_variables(conn, node_id)
                current[name] = (
                    introduced if name == "variables_introduced" else used
                )
        return current

    def _proposal_entry(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        subject: sqlite3.Row,
        flag: FlagState,
    ) -> dict[str, Any]:
        proposed = self._proposal_proposed_values(row)
        is_prenode = subject["status"] == "prenode"
        subject_flag = None if is_prenode else flag.source
        return {
            "id": int(row["id"]),
            "subject_kind": "prenode" if is_prenode else "node",
            "subject": subject["label"],
            "subject_label_snapshot": row["subject_label_snapshot"],
            "proposer": row["proposer"],
            "rationale": row["rationale"],
            "created_at": row["created_at"],
            "stale": self._proposal_base_digest(conn, subject) != row["base_hash"],
            "proposed": proposed,
            "current": self._proposal_current_values(conn, subject, proposed.keys()),
            "subject_flag": subject_flag,
            "subject_flag_reason": (
                flag.reason if subject_flag == "direct" else None
            ),
            "subject_flag_inherited_from": None if is_prenode else flag.inherited_from_label,
            "subject_flag_token": self._own_flag_token(conn, flag) if not is_prenode else None,
        }

    # --- shared-material install ------------------------------------------

    def apply_shared_node_edit_proposals(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Write one `node_edit_proposals` row per `node_edit_proposal` unit.

        `uid` is a portable identity, so the write is an upsert; the subject is
        required, a proposal being moot without the node it was made against. A
        null proposed value means the field was not proposed and travels as null
        (sharing.md §"Bulk helpers and their order").
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            index = self._node_ids_by_uid(conn)
            for row in rows:
                uid = str(row["uid"])
                conn.execute(
                    """
                    INSERT INTO node_edit_proposals (
                        uid, subject_node_id, subject_label_snapshot, content,
                        description, dependencies, variables_introduced,
                        variables_used, assumptions, base_hash, rationale,
                        proposer, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(uid) DO UPDATE SET
                        subject_node_id = excluded.subject_node_id,
                        subject_label_snapshot = excluded.subject_label_snapshot,
                        content = excluded.content,
                        description = excluded.description,
                        dependencies = excluded.dependencies,
                        variables_introduced = excluded.variables_introduced,
                        variables_used = excluded.variables_used,
                        assumptions = excluded.assumptions,
                        base_hash = excluded.base_hash,
                        rationale = excluded.rationale,
                        proposer = excluded.proposer,
                        created_at = excluded.created_at
                    """,
                    (
                        uid,
                        self._shared_node_id(
                            index,
                            row.get("subject_node_id"),
                            subject=f"node edit proposal {uid}",
                        ),
                        row.get("subject_label_snapshot"),
                        row.get("content"),
                        row.get("description"),
                        _shared_proposed_list(row.get("dependencies")),
                        _shared_proposed_list(row.get("variables_introduced")),
                        _shared_proposed_list(row.get("variables_used")),
                        _shared_proposed_list(row.get("assumptions")),
                        row.get("base_hash"),
                        row.get("rationale"),
                        row.get("proposer"),
                        row.get("created_at"),
                    ),
                )

    def delete_shared_node_edit_proposals(self, unit_ids: Sequence[str]) -> None:
        """Delete the `node_edit_proposals` rows a sharing install's result drops.

        One row per `node_edit_proposal` unit, by its portable identity (sharing.md
        §"Bulk helpers and their order").
        """
        ids = sorted({str(unit_id) for unit_id in unit_ids})
        if not ids:
            return
        with self._write_transaction() as conn:
            conn.executemany(
                "DELETE FROM node_edit_proposals WHERE uid = ?", [(unit_id,) for unit_id in ids]
            )


def _shared_proposed_list(value: Any) -> str | None:
    """A proposed list-valued field as its column text, or NULL when unproposed."""
    if value is None:
        return None
    return json.dumps(list(value))


__all__ = [
    "PRENODE_PROPOSABLE_FIELDS",
    "PROPOSABLE_FIELDS",
    "_ProposalsMixin",
]
