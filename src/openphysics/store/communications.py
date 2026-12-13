"""Table owner for `communications` (brief/report/relay rows, `kind ∈ {brief, report, relay}`)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable, Literal, Mapping, Sequence

from ..common import utc_now
from ..errors import NotFoundError, ValidationError
from ..vocab import COMMUNICATIONS_KIND


_COMMUNICATION_KINDS = frozenset(COMMUNICATIONS_KIND.members)


def _report_checklist_facts(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The report's checklist verdict: unchecked count, total, first unchecked item.

    A report states its verdict twice. Once in ``summary``, agent-authored prose
    of any length that puts the verdict wherever its author chose; once in the
    ``success_criteria`` / ``failure_modes`` items, positionally — an unchecked
    item is required to carry the ``reason`` it could not be checked, so the
    first one names what is unfinished and why. These are the derived facts a
    blocker/incomplete row renders, so the row is built from the structured
    verdict rather than from a head of the prose. Derived per read from the
    persisted payload, like the ``blocked`` / ``incomplete`` flags themselves.
    """
    total = 0
    unchecked = 0
    first: dict[str, Any] | None = None
    for field in ("success_criteria", "failure_modes"):
        items = payload.get(field)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, Mapping):
                continue
            total += 1
            if item.get("checked") is True:
                continue
            unchecked += 1
            if first is None:
                text = item.get("text")
                reason = item.get("reason")
                first = {
                    "text": text if isinstance(text, str) else None,
                    "reason": reason if isinstance(reason, str) else None,
                }
    return {
        "checklist_total": total,
        "checklist_unchecked": unchecked,
        "first_unchecked": first,
    }


ABANDONED_DISPATCH = "This brief was abandoned. End this dispatch."


def _refuse_payload_past_the_bound(payload: Mapping[str, Any] | None) -> None:
    """Refuse a communication's payload nested deeper than the sharing bound,
    before it is serialised."""
    from ..sharing.canonical import NESTING_BOUND, nesting

    if nesting(dict(payload or {})) > NESTING_BOUND:
        # The bound's refusal at a writer, the sharing
        # library's sentence.
        raise ValidationError(f"{'payload'!r} nests deeper than {NESTING_BOUND} levels")


def _brief_payload_is_pinned(payload_json: str | None) -> bool:
    """Whether a brief carries its resolved report checklist.

    ``comm.get_brief`` resolves ``resolved_success_criteria`` onto the payload on a
    subagent's first read (first-writer-wins), so its presence marks the brief as
    dispatched-and-read. Tested with ``is not None`` (never truthiness): an empty
    resolved list is a valid pinned state (a brief with no criteria and a degraded
    baseline), and ``[] is not None`` is ``True`` while ``bool([])`` is ``False``.
    """
    try:
        payload = json.loads(payload_json or "{}")
    except (TypeError, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("resolved_success_criteria") is not None


def brief_payload_is_abandoned(payload: str | Mapping[str, Any] | None) -> bool:
    """Whether the brief's dispatch was abandoned.

    The ``inflight → ready`` revert uses this marker when the revision produced
    no work. A replacement Critic brief also uses it to retire a brief whose
    round can no longer close. The brief and its lineage remain in the audit
    record and are left out of loop derivations.

    The Python half of the pair; :data:`_ABANDONED_LINEAGE_SQL` is the SQL half.
    Takes a stored ``payload_json`` string or an already-parsed payload mapping.
    Every consumer routes through one of the two: a hand-rolled check drifts.
    """
    if payload is None:
        return False
    if not isinstance(payload, Mapping):
        try:
            payload = json.loads(payload or "{}")
        except (TypeError, ValueError):
            return False
    return isinstance(payload, Mapping) and payload.get("abandoned_at") is not None


# The SQL half of the abandoned-lineage filter, formatted with the row alias it
# applies to. A brief is abandoned when its own payload carries the marker; a
# report is abandoned-lineage when the brief it answers is (its ``brief_id``).
# A row with no ``brief_id`` resolves the CASE to NULL and so never matches.
# Read the top-level, non-null marker exactly as the Python reader does.
_ABANDONED_LINEAGE_SQL = """
NOT EXISTS (
    SELECT 1 FROM communications _abandoned
    WHERE _abandoned.kind = 'brief'
      AND _abandoned.id = CASE WHEN {alias}.kind = 'brief'
                               THEN {alias}.id ELSE {alias}.brief_id END
      AND CASE WHEN json_valid(_abandoned.payload_json)
               THEN json_extract(_abandoned.payload_json, '$.abandoned_at') END IS NOT NULL
)
"""


def abandoned_lineage_exclusion(alias: str) -> str:
    """The abandoned-lineage exclusion clause for rows under ``alias``.

    The one named device raw SQL uses; ``current_revision_communications``
    (``include_abandoned=False``) is the one enumerating read. Consumers take
    one of the two rather than writing their own marker check."""
    return _ABANDONED_LINEAGE_SQL.format(alias=alias)


def report_payload_is_dismissed(payload: str | Mapping[str, Any] | None) -> bool:
    """Whether a targetless blocked/incomplete report has been dismissed.

    Every retirement clause in the two Act-now slices is target-keyed, so a
    **targetless** report — a Scout survey, an Analyst dispatch, a Curator run
    that closed blocked or incomplete — has no lifecycle to retire through.
    ``comm.dismiss_report`` is its retirement: the Assistant records the user's
    decision that the row needs no further action, as ``dismissed_at`` /
    ``dismissed_by`` / ``dismiss_reason`` on the report payload (no schema
    change), and both slices read it.

    The Python half of the pair; :data:`_DISMISSED_REPORT_SQL` is the SQL half.
    Takes a stored ``payload_json`` string or an already-parsed payload mapping.
    Every consumer routes through one of the two: a hand-rolled marker check
    drifts, which is what the abandoned-lineage devices beside it are for.
    """
    if payload is None:
        return False
    if not isinstance(payload, Mapping):
        try:
            payload = json.loads(payload or "{}")
        except (TypeError, ValueError):
            return False
    return isinstance(payload, Mapping) and payload.get("dismissed_at") is not None


# The SQL half of the dismissal filter, formatted with the row alias it applies
# to. The substring guard mirrors ``report_payload_is_dismissed`` over the
# canonical ``json.dumps(..., sort_keys=True)`` encoding every payload is
# written with; the Python-side predicate re-checks each surviving row, so a
# payload that merely mentions the key in a nested item cannot slip through.
_DISMISSED_REPORT_SQL = """
{alias}.payload_json NOT LIKE '%"dismissed_at":%'
"""


def dismissed_report_exclusion(alias: str) -> str:
    """The dismissal exclusion clause for report rows under ``alias``.

    The one named device raw SQL uses (paired with
    :func:`report_payload_is_dismissed` on the Python side)."""
    return _DISMISSED_REPORT_SQL.format(alias=alias)


def _carry_forward_report_git_commit(stored_payload_json: str | None, incoming_payload_json: str) -> str:
    """``incoming_payload_json`` with the stored row's ``git_commit`` preserved.

    Returns the incoming JSON unchanged when the stored row carries no
    ``git_commit`` or the incoming payload already sets one, and on either side
    being unparseable or non-object JSON.
    """
    try:
        stored = json.loads(stored_payload_json or "{}")
        incoming = json.loads(incoming_payload_json)
    except (TypeError, ValueError):
        return incoming_payload_json
    if not isinstance(stored, dict) or not isinstance(incoming, dict):
        return incoming_payload_json
    if stored.get("git_commit") is None or incoming.get("git_commit") is not None:
        return incoming_payload_json
    incoming["git_commit"] = stored["git_commit"]
    return json.dumps(incoming, sort_keys=True)


class _CommunicationsMixin:
    """Communications-table writes/reads (``kind ∈ {brief, report, relay}``).

    Rows are addressed by ``id``. Briefs are authored via ``comm.write_brief``
    (``upsert_communication``) under the pin-gate — a targeted brief overwrites its
    open row while unpinned, is frozen once a subagent has read it, and a targetless
    brief always inserts — and read via ``get_communication``. Reports correlate to
    their brief by the ``brief_id`` FK. Relays are authored via ``comm.write_relay``
    (``insert_relay``) — append-only — and read via ``get_latest_relay``."""

    def upsert_communication(
        self,
        *,
        kind: str,
        role_set: str,
        target_id: str | None = None,
        revision: int | None = None,
        round: int | None = None,
        payload: Mapping[str, Any] | None = None,
        provenance_ids: Sequence[str] | None = None,
        communication_id: str | None = None,
        brief_id: str | None = None,
    ) -> dict[str, Any]:
        """Write a `communications` row.

        Row identity is the `id`. A **report** correlates to its brief by the
        `brief_id` FK (one report per brief) and replaces that row in place. A
        **brief** is written per the pin-gate: a *targetless* brief always INSERTs
        (each dispatch is distinct); a *targeted* brief looks up the open brief at
        `(target_id, revision, round, role_set)` and, if found, overwrites it while
        **unpinned** (no subagent has read it — the report checklist is not yet
        resolved onto its payload) or raises while **pinned** (frozen once a
        subagent has consumed it). An **abandoned** brief is skipped by the slot
        lookup, so a corrected brief lands as a fresh row in the same slot while
        the abandoned one survives as the record of the failed dispatch.
        `revision`/`round` are immutable snapshots the brief was dispatched under.
        """
        self._require_initialized()
        if kind not in _COMMUNICATION_KINDS:
            raise ValidationError(
                f"kind must be one of {sorted(_COMMUNICATION_KINDS)}."
            )
        role_text = self._require_text("role_set", role_set)
        _refuse_payload_past_the_bound(payload)
        payload_json = json.dumps(dict(payload or {}), sort_keys=True)
        provenance_ids_json = json.dumps(
            [str(item) for item in (provenance_ids or [])],
        )
        round_value: int | None = int(round) if round is not None else None
        revision_value: int | None = int(revision) if revision is not None else None
        ident = self._normalize_optional_identifier(communication_id, prefix=kind)
        now = utc_now()
        with self._write_transaction() as conn:
            existing = None
            if kind == "report" and brief_id is not None:
                # A report is identified by the brief it answers: an idempotent
                # re-report replaces the row for the same brief_id (target_id/
                # revision/round are denormalized snapshots, not the key), so a
                # bumped target's fresh-loop report never collides with a prior
                # loop's.
                existing = conn.execute(
                    """
                    SELECT id, created_at, payload_json FROM communications
                    WHERE kind = 'report' AND brief_id = ?
                    ORDER BY round DESC, created_at DESC, id DESC LIMIT 1
                    """,
                    (brief_id,),
                ).fetchone()
            elif kind == "brief" and target_id is not None:
                # Targeted brief: locate the brief for this loop slot
                # (target_id, revision, round, role_set) and apply the pin-gate. A
                # targetless brief skips this — each targetless dispatch is a
                # distinct row (append-only), so two Scout surveys never collide.
                # `reported` (a report references the row) and `ORDER BY reported
                # ASC` make the lookup prefer the *open* row: a duplicate state
                # (one closed + one open at the tuple) resolves to the open one, so
                # an unpinned overwrite still lands there rather than tripping on
                # the closed row.
                existing = conn.execute(
                    f"""
                    SELECT c.id, c.created_at, c.payload_json,
                      EXISTS(
                        SELECT 1 FROM communications r
                        WHERE r.kind = 'report' AND r.brief_id = c.id
                      ) AS reported
                    FROM communications c
                    WHERE c.kind = 'brief' AND c.target_id IS ? AND c.revision IS ?
                      AND c.round IS ? AND c.role_set = ?
                      AND {abandoned_lineage_exclusion('c')}
                    ORDER BY reported ASC, c.rowid ASC
                    LIMIT 1
                    """,
                    (target_id, revision_value, round_value, role_text),
                ).fetchone()
                if existing is not None:
                    # A report closes a brief; the subagent had to read it (and so
                    # pin it) to report, so `reported` is checked before `pinned` —
                    # a reported brief is also pinned but its recovery differs.
                    if existing["reported"]:
                        raise ValidationError(
                            f"brief {existing['id']!r} for target {target_id!r} "
                            f"(round {round_value}) already produced a report; this "
                            f"loop slot cannot be re-authored. Dispatch the next "
                            f"round if the adversarial loop continues; a plan "
                            f"change goes through a target edit (a bumping edit "
                            f"starts a fresh loop)."
                        )
                    if _brief_payload_is_pinned(existing["payload_json"]):
                        raise ValidationError(
                            f"brief {existing['id']!r} for target {target_id!r} "
                            f"(round {round_value}) has already been dispatched and "
                            f"read by a subagent; its task is frozen and cannot be "
                            f"rewritten. A failed dispatch re-uses it — point the "
                            f"fresh subagent at this same brief — or is declared "
                            f"failed (inflight -> ready), which abandons this brief "
                            f"when nothing was produced so a corrected one can be "
                            f"written. A plan change goes through a target edit (a "
                            f"bumping edit starts a fresh loop)."
                        )
            if existing is not None:
                ident = existing["id"]
                created_at = existing["created_at"]
                if kind == "report":
                    # `git_commit` is stamped onto the row *after* it is written
                    # (`set_report_git_commit`, once the Critic closes the round
                    # and the auto-commit lands), so it exists only on the stored
                    # payload — never on an incoming one, which the caller builds
                    # from the agent's report plus derived fields. An idempotent
                    # re-report would replace the payload wholesale and drop it,
                    # leaving the target-completion tagger with no SHA to tag.
                    payload_json = _carry_forward_report_git_commit(
                        existing["payload_json"], payload_json
                    )
                conn.execute(
                    """
                    UPDATE communications
                    SET payload_json = ?, provenance_ids_json = ?, brief_id = ?
                    WHERE id = ?
                    """,
                    (payload_json, provenance_ids_json, brief_id, ident),
                )
            else:
                created_at = now
                conn.execute(
                    """
                    INSERT INTO communications (
                        id, kind, target_id, revision, round, role_set,
                        payload_json, provenance_ids_json, brief_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ident,
                        kind,
                        target_id,
                        revision_value,
                        round_value,
                        role_text,
                        payload_json,
                        provenance_ids_json,
                        brief_id,
                        created_at,
                    ),
                )
            self._bump_revision_in_conn(conn, "briefs", actor="agent")
        return self._attach_target_labels(
            [
                {
                    "id": ident,
                    "kind": kind,
                    "target_id": target_id,
                    "revision": revision_value,
                    "round": round_value,
                    "role_set": role_text,
                    "payload": json.loads(payload_json),
                    "provenance_ids": json.loads(provenance_ids_json),
                    "brief_id": brief_id,
                    "created_at": created_at,
                }
            ]
        )[0]

    def insert_relay(
        self,
        *,
        role_set: str,
        payload: Mapping[str, Any],
        provenance_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Append a ``kind='relay'`` row for the main-agent session handoff.

        Unlike ``upsert_communication``, relay rows are append-only: each call
        inserts a fresh row with a new id, so successive relays accumulate and
        ``get_latest_relay`` resolves the most recent one. ``role_set`` is the
        writing main agent's role-set key (split-AO ``orchestrator``, joint-AO
        ``orchestrator--assistant``); the caller validates it. ``target_id`` and
        ``round`` are null (a relay spans the session, not one target-round).
        """
        self._require_initialized()
        role_text = self._require_text("role_set", role_set)
        _refuse_payload_past_the_bound(payload)
        payload_json = json.dumps(dict(payload or {}), sort_keys=True)
        provenance_ids_json = json.dumps([str(item) for item in (provenance_ids or [])])
        ident = self._normalize_optional_identifier(None, prefix="relay")
        created_at = utc_now()
        with self._write_transaction() as conn:
            conn.execute(
                """
                INSERT INTO communications (
                    id, kind, target_id, round, role_set,
                    payload_json, provenance_ids_json, created_at
                ) VALUES (?, 'relay', NULL, NULL, ?, ?, ?, ?)
                """,
                (ident, role_text, payload_json, provenance_ids_json, created_at),
            )
            self._bump_revision_in_conn(conn, "briefs", actor="agent")
        return {
            "id": ident,
            "kind": "relay",
            "target_id": None,
            "revision": None,
            "round": None,
            "role_set": role_text,
            "payload": json.loads(payload_json),
            "provenance_ids": json.loads(provenance_ids_json),
            "brief_id": None,
            "created_at": created_at,
        }

    def get_latest_relay(self, role_set: str | None = None) -> dict[str, Any] | None:
        """The most recent ``kind='relay'`` row, or ``None`` if none exist.

        ``role_set`` is the reading main agent's role-set key and narrows the
        read to that agent's lineage: the newest relay whose own ``role_set``
        shares at least one role with the key. Roles are the ``--``-separated
        tokens of each key, matched whole — both sides are bracketed in ``--``
        and compared with ``instr``, so ``orchestrator`` matches
        ``orchestrator--assistant`` and ``calculator`` does not match
        ``calculator-critic``. Without a key the newest relay of any lineage is
        returned.

        Both mains write relays, so the newest relay overall belongs to one
        lineage only; a successor asking without its key would be served the
        other main's handoff. The filter is SQL rather than a Python scan
        because relays are append-only and accumulate: ``idx_communications_kind``
        walks the relay rows newest-first and the ``LIMIT 1`` stops at the first
        lineage match, so the common case reads one row.
        """
        self._require_initialized()
        clauses = ["kind = 'relay'"]
        params: list[Any] = []
        if role_set is not None:
            tokens = [token for token in str(role_set).split("--") if token]
            if not tokens:
                return None
            clauses.append(
                "("
                + " OR ".join(
                    "instr('--' || role_set || '--', ?) > 0" for _ in tokens
                )
                + ")"
            )
            params.extend(f"--{token}--" for token in tokens)
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT id, kind, target_id, revision, round, role_set,
                       payload_json, provenance_ids_json, brief_id, created_at
                FROM communications
                WHERE {' AND '.join(clauses)}
                ORDER BY rowid DESC
                LIMIT 1
                """,
                params,
            ).fetchone()
        if row is None:
            return None
        return self._attach_target_labels([self._communication_row_to_dict(row)])[0]

    def get_communication(self, communication_id: str) -> dict[str, Any]:
        self._require_initialized()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT id, kind, target_id, revision, round, role_set,
                       payload_json, provenance_ids_json, brief_id, created_at
                FROM communications
                WHERE id = ?
                """,
                (communication_id,),
            ).fetchone()
        if row is None:
            raise NotFoundError(f"Communication not found: {communication_id}")
        entry = self._communication_row_to_dict(row)
        entry["abandoned_lineage"] = self.brief_is_abandoned(communication_id)
        return self._attach_target_labels([entry])[0]

    def superseded_revision_report_id(
        self, *, brief_id: str, target_id: str, revision: int
    ) -> str | None:
        """The closing report of ``revision - 1``, for the first brief of ``revision``.

        A bumping content edit starts a fresh revision and supersedes the prior
        loop's briefs, reports, and judgments. The reports survive the bump and
        carry the critic's findings, so the first dispatch of the new revision
        has one artifact to pick the thread up from — and nothing on the brief
        row points at it. This read derives that pointer rather than storing it:
        no schema change, and a brief written before the bump machinery existed
        answers the same way as one written after.

        ``None`` unless ``brief_id`` is the earliest brief of ``(target_id,
        revision)`` — a later round's brief has the current revision's own
        reports to work from — and the prior revision produced a report at all.
        Abandoned lineage is skipped on both sides: an abandoned round-0 brief
        must not take the "first brief" slot from the corrected re-dispatch that
        replaced it, and an abandoned dispatch's report is not the prior
        revision's closing word.
        """
        self._require_initialized()
        with self._connect() as conn:
            first = conn.execute(
                f"""
                SELECT c.id FROM communications c
                WHERE c.target_id = ? AND c.kind = 'brief' AND c.revision IS ?
                  AND {abandoned_lineage_exclusion('c')}
                ORDER BY c.rowid ASC
                LIMIT 1
                """,
                (target_id, int(revision)),
            ).fetchone()
            if first is None or first["id"] != brief_id:
                return None
            prior = conn.execute(
                f"""
                SELECT c.id FROM communications c
                WHERE c.target_id = ? AND c.kind = 'report' AND c.revision IS ?
                  AND {abandoned_lineage_exclusion('c')}
                ORDER BY c.rowid DESC
                LIMIT 1
                """,
                (target_id, int(revision) - 1),
            ).fetchone()
        return prior["id"] if prior is not None else None

    def abandon_open_briefs_in_conn(
        self,
        conn: sqlite3.Connection,
        target_id: str,
        *,
        actor: str,
        reason: str,
        now: str,
        eligible: Callable[[str, str, int | None], bool] | None = None,
    ) -> list[str]:
        """Mark the current revision's open briefs abandoned; return their ids.

        Called from the ``inflight → ready`` revert's own transaction when the
        revision produced no work, so the produced-work check and the marker
        write cannot straddle a concurrent report. Each row keeps its payload
        and gains ``abandoned_at`` / ``abandoned_by`` / ``abandon_reason``: the
        record of what the failed dispatch was told survives verbatim, while
        every loop derivation reads it — and anything later attached to it — as
        absent.

        An *open* brief is one no report references. A reported brief is the
        record of a round that happened and is never abandoned. A replacement
        Critic brief supplies ``eligible`` to limit which open briefs it retires.
        """
        rows = conn.execute(
            f"""
            SELECT c.id, c.role_set, c.round, c.payload_json FROM communications c
            WHERE c.kind = 'brief' AND c.target_id = ?
              AND c.revision IS (SELECT revision FROM targets WHERE id = ?)
              AND NOT EXISTS (
                  SELECT 1 FROM communications r
                  WHERE r.kind = 'report' AND r.brief_id = c.id
              )
              AND {abandoned_lineage_exclusion('c')}
            """,
            (target_id, target_id),
        ).fetchall()
        abandoned: list[str] = []
        for row in rows:
            if eligible is not None and not eligible(row["id"], row["role_set"], row["round"]):
                continue
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError):
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            if payload.get("resolved_success_criteria") is not None:
                payload["read_before_abandonment"] = True
            payload["abandoned_at"] = now
            payload["abandoned_by"] = actor
            payload["abandon_reason"] = reason
            conn.execute(
                "UPDATE communications SET payload_json = ? WHERE id = ?",
                (json.dumps(payload, sort_keys=True), row["id"]),
            )
            abandoned.append(row["id"])
        if abandoned:
            self._bump_revision_in_conn(conn, "briefs", actor="system")
        return abandoned

    def dismiss_targetless_report(
        self, report_id: str, *, reason: str, actor: str
    ) -> dict[str, Any]:
        """Mark a targetless blocked/incomplete report dismissed.

        The retirement path for a row no target lifecycle can retire: the
        Assistant records the user's decision that the report needs no further
        action, and both Act-now slices exclude it from then on
        (:func:`report_payload_is_dismissed`). The row keeps its payload and
        gains ``dismissed_at`` / ``dismissed_by`` / ``dismiss_reason`` — the
        durable record of the decision, and no schema change (unknown payload
        keys persist by the communication-files contract's report rules).

        Refuses unless the row exists, is a ``report``, carries no target (a
        targeted row retires through its target's own lifecycle), reads blocked
        or incomplete, and is not already dismissed.
        """
        self._require_initialized()
        with self._write_transaction() as conn:
            row = conn.execute(
                """
                SELECT id, kind, target_id, role_set, payload_json
                FROM communications WHERE id = ?
                """,
                (report_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Communication not found: {report_id}")
            if row["kind"] != "report":
                raise ValidationError(
                    f"{report_id} is a {row['kind']!r} row, not a report; "
                    f"comm.dismiss_report retires a blocked or incomplete report."
                )
            if row["target_id"] is not None:
                raise ValidationError(
                    f"report {report_id} belongs to a target; a targeted report "
                    f"retires through the target's own lifecycle "
                    f"(accept_incomplete, resume, accept-blocked, completion), "
                    f"not by dismissal."
                )
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError):
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            if payload.get("blocked") is not True and payload.get("incomplete") is not True:
                raise ValidationError(
                    f"report {report_id} is neither blocked nor incomplete, so "
                    f"it is on no Act-now surface to retire."
                )
            if report_payload_is_dismissed(payload):
                raise ValidationError(
                    f"report {report_id} was already dismissed at "
                    f"{payload.get('dismissed_at')}."
                )
            now = utc_now()
            payload["dismissed_at"] = now
            payload["dismissed_by"] = actor
            payload["dismiss_reason"] = reason
            conn.execute(
                "UPDATE communications SET payload_json = ? WHERE id = ?",
                (json.dumps(payload, sort_keys=True), report_id),
            )
            self._bump_revision_in_conn(conn, "briefs", actor=actor)
        return {
            "id": report_id,
            "role_set": row["role_set"],
            "dismissed_at": now,
            "dismissed_by": actor,
            "dismiss_reason": reason,
        }

    def brief_is_abandoned(self, communication_id: str) -> bool:
        """Whether the brief (or the brief a report answers) is abandoned lineage.

        The read-side device for a caller holding one row id rather than an
        enumeration — the FK-correlating readers and the agent-facing renders."""
        self._require_initialized()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT payload_json FROM communications
                WHERE kind = 'brief' AND id = (
                    SELECT CASE WHEN kind = 'brief' THEN id ELSE brief_id END
                    FROM communications WHERE id = ?
                )
                """,
                (communication_id,),
            ).fetchone()
        return row is not None and brief_payload_is_abandoned(row["payload_json"])

    def require_live_brief(self, brief_id: str, *, conn: sqlite3.Connection) -> None:
        row = conn.execute(
            "SELECT payload_json FROM communications WHERE id = ? AND kind = 'brief'",
            (brief_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Communication not found: {brief_id}")
        if brief_payload_is_abandoned(row["payload_json"]):
            raise ValidationError(ABANDONED_DISPATCH)

    def bless_pinned_brief(self, conn, brief_id, mark):
        self._merge_payload_in_conn(conn, brief_id, lambda p: p.update(loop_blessing=mark), actor="system")

    def set_report_git_commit(self, communication_id: str, git_commit: str) -> None:
        """Stamp ``payload_json.git_commit`` on a report row (the auto-commit
        SHA the daemon reads back to tag the target-completion commit). A targeted
        payload merge — reads the row, sets the one key, writes it back — in a short
        transaction with no subprocess, so it is safe to call after the git commit
        (which runs outside any transaction). Silently no-ops on a missing row (the
        auto-commit surface is best-effort)."""
        self._require_initialized()
        with self._write_transaction() as conn:
            self._merge_payload_in_conn(
                conn,
                communication_id,
                lambda payload: payload.update(git_commit=git_commit),
                actor="system",
            )

    def set_brief_working_directories(
        self, communication_id: str, directories: Mapping[str, str]
    ) -> None:
        """Merge resolved shared-working-dir path(s) onto a brief row's payload.

        The shared dir is label-named and stamp-identified, so its final path
        (including any collision suffix) is known only after it is atomically
        created — post the durable brief write. This targeted merge stamps the
        resolved ``shared_directory`` (or the family-prefixed
        ``calc_shared_directory`` / ``code_shared_directory``) keys. Also carries the constant
        ``write_up_directory`` for a write-up role-set, which needs no resolution
        but is merged post-write for the same write-first discipline. Short
        transaction, no subprocess; silently no-ops on a missing row."""
        self._require_initialized()
        with self._write_transaction() as conn:
            self._merge_payload_in_conn(
                conn,
                communication_id,
                lambda payload: payload.update(directories),
                actor="system",
            )

    def set_brief_resolved_checklists(
        self,
        communication_id: str,
        *,
        success_criteria: Sequence[str],
        failure_modes: Sequence[str],
    ) -> None:
        """Stamp the resolved report checklist onto a brief row's payload.

        The FIRST ``get_brief`` merges the brief's own criteria with the dispatched
        role-set's baseline (read from the composed bundle the agent runs as) and
        writes the result here; later ``get_brief`` calls on the same brief read it
        back rather than re-resolving. So ``comm.write_report``'s coverage rule
        enforces the exact set the agent was seeded, pinned once and immune to a
        staffing/config recompose mid-run. A targeted payload merge — reads the
        row, sets the two keys, writes back — in a short transaction with no
        subprocess. Does not touch the uniqueness tuple (``payload_json`` is not
        keyed). Silently no-ops on a missing row."""
        self._require_initialized()

        def pin(payload: dict[str, Any]) -> None:
            payload["resolved_success_criteria"] = [str(item) for item in success_criteria]
            payload["resolved_failure_modes"] = [str(item) for item in failure_modes]

        with self._write_transaction() as conn:
            self._merge_payload_in_conn(conn, communication_id, pin, actor="agent")

    def _communications_name_target_in_conn(
        self, conn: sqlite3.Connection, target_id: str
    ) -> bool:
        """Whether any row names the Goal, an abandoned lineage's rows included.

        A Goal's delete clears `target_id` on every row that holds it, whatever
        its lineage, and that is the field the `communication` family publishes.
        """
        return (
            conn.execute(
                "SELECT 1 FROM communications WHERE target_id = ? LIMIT 1",
                (target_id,),
            ).fetchone()
            is not None
        )

    def _merge_payload_in_conn(
        self,
        conn: sqlite3.Connection,
        communication_id: str,
        merge: Callable[[dict[str, Any]], None],
        *,
        actor: str,
    ) -> None:
        """Merge keys into one row's payload; a merge that changes it bumps `briefs`.

        The payload is what the `communication` unit family publishes, so a
        change moves the revision a sharing preview signs (sharing.md §"Preview
        validity"); a merge that leaves it as it was writes nothing.
        """
        row = conn.execute(
            "SELECT payload_json FROM communications WHERE id = ?",
            (communication_id,),
        ).fetchone()
        if row is None:
            return
        payload = json.loads(row["payload_json"]) if row["payload_json"] else {}
        before = json.dumps(payload, sort_keys=True)
        merge(payload)
        after = json.dumps(payload, sort_keys=True)
        if after == before:
            return
        conn.execute(
            "UPDATE communications SET payload_json = ? WHERE id = ?",
            (after, communication_id),
        )
        self._bump_revision_in_conn(conn, "briefs", actor=actor)

    def list_communications(
        self,
        *,
        kind: str | None = None,
        target_id: str | None = None,
        role_set: str | None = None,
        limit: int = 100,
        order: Literal["asc", "desc"] = "asc",
        after_rowid: int | None = None,
        include_rowid: bool = False,
        ids: Sequence[str] | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> list[dict[str, Any]]:
        """List communication rows.

        ``after_rowid`` + ``include_rowid`` give callers a monotonic
        watermark for incremental scans — ``created_at`` is per-second
        and ``id`` is uuid-based, so rapid writes in the same second
        would otherwise be skipped by any timestamp-keyed watermark.
        ``ids`` limits the read to named rows. ``conn`` runs the read on a
        caller's snapshot, as a sharing capture's plans read it.
        """
        self._require_initialized()
        clauses: list[str] = []
        params: list[Any] = []
        if ids is not None:
            if not ids:
                return []
            clauses.append(f"id IN ({', '.join('?' for _ in ids)})")
            params.extend(ids)
        if kind is not None:
            if kind not in _COMMUNICATION_KINDS:
                raise ValidationError(
                    f"kind must be one of {sorted(_COMMUNICATION_KINDS)}."
                )
            clauses.append("kind = ?")
            params.append(kind)
        if target_id is not None:
            clauses.append("target_id = ?")
            params.append(target_id)
        if role_set is not None:
            clauses.append("role_set = ?")
            params.append(role_set)
        if after_rowid is not None:
            clauses.append("rowid > ?")
            params.append(int(after_rowid))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        if order not in ("asc", "desc"):
            raise ValidationError("order must be 'asc' or 'desc'.")
        order_sql = "ASC" if order == "asc" else "DESC"
        with self._reading(conn) as reading:
            rows = reading.execute(
                f"""
                SELECT rowid AS _rowid, id, kind, target_id, revision, round,
                       role_set, payload_json, provenance_ids_json,
                       brief_id, created_at
                FROM communications
                {where}
                ORDER BY rowid {order_sql}
                LIMIT ?
                """,
                (*params, int(limit)),
            ).fetchall()
        return self._attach_target_labels(
            [
                self._communication_row_to_dict(row, include_rowid=include_rowid)
                for row in rows
            ],
            conn=conn,
        )

    def open_revision_briefs(
        self, *, target_id: str, conn: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        """The briefs of the target's current revision that no report names.

        Asked in one statement rather than read off an enumeration, so a
        revision with any number of briefs answers whole. Each brief comes as
        ``{"id", "role_set"}`` in the order it was written; an abandoned brief
        is left out, as :meth:`current_revision_communications` leaves it out.
        A brief is answered by a report of the same target naming it by
        ``brief_id``, on whichever revision. The caller drops the briefs whose
        role set opens no loop (the Analyst's) or the one brief it singles out.
        ``conn`` runs the read on the caller's transaction.
        """
        self._require_initialized()
        sql = f"""
            SELECT c.id, c.role_set
            FROM communications c
            WHERE c.target_id = ? AND c.kind = 'brief'
              AND c.revision IS (SELECT revision FROM targets WHERE id = ?)
              AND {abandoned_lineage_exclusion('c')}
              AND NOT EXISTS (
                  SELECT 1 FROM communications answer
                  WHERE answer.kind = 'report'
                    AND answer.brief_id = c.id
                    AND answer.target_id = c.target_id
              )
            ORDER BY c.rowid ASC
            """
        with self._reading(conn) as reading:
            rows = reading.execute(sql, (target_id, target_id)).fetchall()
        return [{"id": row["id"], "role_set": row["role_set"]} for row in rows]

    def revision_has_answered_brief(
        self, *, target_id: str, conn: sqlite3.Connection | None = None
    ) -> bool:
        """Whether a brief of the target's current revision is named by a report.

        The counterpart of :meth:`open_revision_briefs`, over the same briefs
        (an abandoned one left out) and the same answer.
        """
        self._require_initialized()
        sql = f"""
            SELECT 1
            FROM communications c
            WHERE c.target_id = ? AND c.kind = 'brief'
              AND c.revision IS (SELECT revision FROM targets WHERE id = ?)
              AND {abandoned_lineage_exclusion('c')}
              AND EXISTS (
                  SELECT 1 FROM communications answer
                  WHERE answer.kind = 'report'
                    AND answer.brief_id = c.id
                    AND answer.target_id = c.target_id
              )
            LIMIT 1
            """
        with self._reading(conn) as reading:
            return reading.execute(sql, (target_id, target_id)).fetchone() is not None

    def report_for_brief(
        self, brief_id: str, *, conn: sqlite3.Connection | None = None
    ) -> dict[str, Any] | None:
        """The latest report of the brief's target that names ``brief_id``, in
        the row form :meth:`list_communications` answers, or ``None``.

        Matched on the ``brief_id`` column, which is unique to one brief, so the
        answer is the same on whichever revision the brief was written, and on
        the brief's target, as :meth:`open_revision_briefs` and
        :meth:`revision_has_answered_brief` match it, so the three agree.
        Whether the brief's lineage was abandoned is the caller's question.
        """
        self._require_initialized()
        with self._reading(conn) as reading:
            row = reading.execute(
                """
                SELECT answer.rowid AS _rowid, answer.id, answer.kind,
                       answer.target_id, answer.revision, answer.round,
                       answer.role_set, answer.payload_json,
                       answer.provenance_ids_json, answer.brief_id,
                       answer.created_at
                FROM communications answer
                JOIN communications brief ON brief.id = answer.brief_id
                WHERE answer.kind = 'report' AND answer.brief_id = ?
                  AND answer.target_id = brief.target_id
                ORDER BY answer.round DESC, answer.created_at DESC, answer.id DESC
                LIMIT 1
                """,
                (str(brief_id),),
            ).fetchone()
        if row is None:
            return None
        return self._attach_target_labels(
            [self._communication_row_to_dict(row)], conn=conn
        )[0]

    def current_revision_communications(
        self,
        *,
        target_id: str,
        kind: str,
        limit: int | None = None,
        order: Literal["asc", "desc"] = "asc",
        conn: sqlite3.Connection | None = None,
        include_abandoned: bool = False,
    ) -> list[dict[str, Any]]:
        """Briefs/reports of the target's **current** target-revision only.

        The single revision-scoped enumeration: it resolves the current revision
        and filters by it in one NULL-safe SQL statement
        (``revision IS (SELECT revision FROM targets WHERE id = ?)``). Use this, not
        a raw ``list_communications(kind=..., target_id=...)`` — that read is
        revision-blind and would enumerate every revision's rows. (The boundary is
        a convention, not a constraint: ``list_communications`` stays the unscoped
        read, so a target-scoped brief/report enumeration is still one bypassing
        call away.) An edited target bumps its revision while a
        prior-revision brief may still sit open and unreported; that stale row must
        not leak into the current revision's dispatch/completion decisions.

        The filter is NULL-safe in SQL (``IS``), matching the judgment layer
        (``product_judgments`` ``revision IS ?``) and ``dispatch_state`` — not the
        Python ``==`` it replaces, which silently dropped a row on any
        ``None``/``int`` mismatch. The revision filter runs before ``LIMIT``, so
        prior-revision rows never consume the budget: the window holds the
        current revision's rows only and cannot truncate past it into a prior one.
        The read is the whole revision unless the caller gives a ``limit``.

        To correlate one known brief to its report, match on the globally-unique
        ``brief_id`` FK instead (target-revision-agnostic by construction); this
        method is the *enumerating* read that carries the scope.

        It carries the **abandonment** scope for the same reason: a dispatch
        declared dead leaves its brief (and anything later attached to it) in
        the table as the audit record, and no loop derivation may see it.
        ``include_abandoned=True`` is the deliberate opt-out — the history
        surfaces (``comm.search`` / ``comm.get_report``) that serve the record
        itself. ``conn`` runs the read on the caller's open transaction, so a
        store-layer guard inside a write can share this one filtered read
        instead of hand-rolling the marker check.
        """
        self._require_initialized()
        if kind not in _COMMUNICATION_KINDS:
            raise ValidationError(
                f"kind must be one of {sorted(_COMMUNICATION_KINDS)}."
            )
        if order not in ("asc", "desc"):
            raise ValidationError("order must be 'asc' or 'desc'.")
        order_sql = "ASC" if order == "asc" else "DESC"
        abandoned_clause = (
            "" if include_abandoned else f"AND {abandoned_lineage_exclusion('c')}"
        )
        limit_clause = "" if limit is None else "LIMIT ?"
        sql = f"""
            SELECT c.rowid AS _rowid, c.id, c.kind, c.target_id, c.revision,
                   c.round, c.role_set, c.payload_json, c.provenance_ids_json,
                   c.brief_id, c.created_at
            FROM communications c
            WHERE c.target_id = ? AND c.kind = ?
              AND c.revision IS (SELECT revision FROM targets WHERE id = ?)
              {abandoned_clause}
            ORDER BY c.rowid {order_sql}
            {limit_clause}
            """
        params: tuple[Any, ...] = (target_id, kind, target_id)
        if limit is not None:
            params = (*params, int(limit))
        if conn is not None:
            rows = conn.execute(sql, params).fetchall()
        else:
            with self._connect() as own_conn:
                rows = own_conn.execute(sql, params).fetchall()
        return self._attach_target_labels(
            [self._communication_row_to_dict(row) for row in rows], conn=conn
        )

    def reported_rounds(
        self,
        *,
        target_id: str,
        revision: int | None,
        conn: sqlite3.Connection,
        after_brief_id: str | None = None,
    ) -> list[tuple[str, int, bool]]:
        """Report keys, rounds, and whether each report closed a product judgment."""
        rows = conn.execute(
            f"""
            SELECT c.role_set, c.round, EXISTS (
                SELECT 1 FROM product_judgments j
                WHERE j.report_id = c.id AND j.critic_role_set = c.role_set
                  AND j.target_id = c.target_id AND j.revision IS c.revision
                  AND j.round = c.round
            ) AS judged
            FROM communications c
            WHERE c.target_id = ? AND c.revision IS ?
              AND c.kind = 'report' AND c.round IS NOT NULL
              AND {abandoned_lineage_exclusion('c')}
              AND (? IS NULL OR c.rowid > (
                  SELECT rowid FROM communications WHERE id = ? AND kind = 'brief'
              ))
            """,
            (target_id, revision, after_brief_id, after_brief_id),
        ).fetchall()
        return [(row["role_set"], int(row["round"]), bool(row["judged"])) for row in rows]

    def _communication_row_to_dict(
        self, row: sqlite3.Row, *, include_rowid: bool = False
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": row["id"],
            "kind": row["kind"],
            "target_id": row["target_id"],
            "revision": row["revision"],
            "round": row["round"],
            "role_set": row["role_set"],
            "payload": json.loads(row["payload_json"] or "{}"),
            "provenance_ids": json.loads(row["provenance_ids_json"] or "[]"),
            "brief_id": row["brief_id"],
            "created_at": row["created_at"],
        }
        if include_rowid:
            try:
                out["_rowid"] = int(row["_rowid"])
            except (KeyError, IndexError):
                # Older callers selected without ``rowid AS _rowid``;
                # leave the field absent so the caller can detect it.
                pass
        return out

    def _attach_target_labels(
        self, dicts: list[dict[str, Any]], *, conn: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        """Add the agent-facing ``target_label`` to communication rows.

        A single batched lookup keyed by the rows' ``target_id`` — targets are
        referenced by label, never the internal id. Relay rows (``target_id``
        NULL) and rows whose target was deleted get ``target_label=None``.
        ``conn`` runs the lookup on a caller's open transaction rather than
        opening a second connection under it."""
        ids = sorted({d["target_id"] for d in dicts if d.get("target_id")})
        labels: dict[str, str] = {}
        if ids:
            placeholders = ",".join("?" * len(ids))
            sql = f"SELECT id, label FROM targets WHERE id IN ({placeholders})"
            if conn is not None:
                labels = {row["id"]: row["label"] for row in conn.execute(sql, ids)}
            else:
                with self._connect() as own_conn:
                    labels = {
                        row["id"]: row["label"]
                        for row in own_conn.execute(sql, ids)
                    }
        for entry in dicts:
            entry["target_label"] = labels.get(entry.get("target_id"))
        return dicts

    # ---- Search + recent_blockers ---------------------------------------

    def search_communications(
        self,
        *,
        target_id: str | None = None,
        role_set: str | None = None,
        kind: str | None = None,
        since: str | None = None,
        until: str | None = None,
        substring: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return brief/report headers matching the filter set.

        Returns header-only rows (id, kind, target_id, round, role_set,
        summary, created_at) — bodies stay behind ``comm.get_brief`` /
        ``comm.get_report``. ``substring`` matches against ``payload_json``
        with SQLite ``LIKE``; literal ``%`` and ``_`` in the query are
        escaped so they match themselves rather than acting as wildcards.
        ``since`` and ``until`` are ISO-8601 timestamps compared
        lexically against ``created_at`` (UTC throughout per
        :func:`utc_now`).
        """
        self._require_initialized()
        where, params = self._search_filters(
            kind=kind, target_id=target_id, role_set=role_set,
            since=since, until=until, substring=substring,
        )
        bounded_limit = max(1, min(int(limit), 500))
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT c.id, c.kind, c.target_id, c.revision, c.round, c.role_set,
                       c.payload_json, c.brief_id, c.created_at,
                       NOT ({abandoned_lineage_exclusion('c')}) AS abandoned_lineage
                FROM communications c
                {where}
                ORDER BY c.created_at DESC, c.rowid DESC
                LIMIT ?
                """,
                (*params, bounded_limit),
            ).fetchall()
        # Search is a history surface: abandoned lineage is served, annotated —
        # the record of a failed dispatch is exactly what a reader searching the
        # trail wants to find.
        headers = []
        for row in rows:
            header = self._communication_header(row)
            header["abandoned_lineage"] = bool(row["abandoned_lineage"])
            headers.append(header)
        return self._attach_target_labels(headers)

    def _search_filters(
        self,
        *,
        kind: str | None,
        target_id: str | None,
        role_set: str | None,
        since: str | None,
        until: str | None,
        substring: str | None,
    ) -> tuple[str, list[Any]]:
        """The shared WHERE clause + params for search and its count."""
        if kind is not None and kind not in _COMMUNICATION_KINDS:
            raise ValidationError(
                f"kind must be one of {sorted(_COMMUNICATION_KINDS)}."
            )
        clauses: list[str] = []
        params: list[Any] = []
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)
        if target_id is not None:
            clauses.append("target_id = ?")
            params.append(target_id)
        if role_set is not None:
            clauses.append("role_set = ?")
            params.append(role_set)
        if since is not None:
            clauses.append("created_at >= ?")
            params.append(since)
        if until is not None:
            clauses.append("created_at <= ?")
            params.append(until)
        if substring is not None:
            sanitized = self._escape_like(substring)
            clauses.append("payload_json LIKE ? ESCAPE '\\'")
            params.append(f"%{sanitized}%")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def count_communications(
        self,
        *,
        target_id: str | None = None,
        role_set: str | None = None,
        kind: str | None = None,
        since: str | None = None,
        until: str | None = None,
        substring: str | None = None,
    ) -> int:
        """The pre-limit total the same search filters match — lets the search
        surface distinguish a complete result from a truncated one."""
        self._require_initialized()
        where, params = self._search_filters(
            kind=kind, target_id=target_id, role_set=role_set,
            since=since, until=until, substring=substring,
        )
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT COUNT(*) AS n FROM communications {where}",
                tuple(params),
            ).fetchone()
        return int(row["n"])

    def list_recent_blockers(
        self,
        *,
        limit: int = 10,
        keep: Callable[[dict[str, Any]], bool] | None = None,
    ) -> list[dict[str, Any]]:
        """Recent report rows marked ``blocked``.

        Returns header rows ordered by ``created_at`` descending (newest
        first), insertion order breaking a tie. ``keep`` is the caller's test
        of a candidate: it is handed each candidate's header as this read
        returns it, newest first, and the read returns the candidates it keeps,
        the limit counting kept rows, in one scan. The service hands it the
        test of the loop's closing report, which the loop's reports decide and
        the store does not read. With no ``keep`` every candidate is returned.
        Each entry carries ``blocked_on``, the report ``summary``, and
        the derived checklist facts (:func:`_report_checklist_facts`) so the
        smart stat tool can surface blockers — including loop-exhaustion
        blockers the backend marks at the round cap — without a separate body
        fetch. Keyed on ``blocked``, not ``open_questions`` (which is for
        non-blocking unresolved questions on any report). Scoped to each
        target's *current* revision inside the query — a bumping edit bumps the
        revision and the earlier loop's blockers become history — so the limit
        counts live rows and a standing blocker is never starved out of the
        window by newer superseded ones; a row with no revision stamp or no
        resolvable target is a candidate. A blocker a later human **resume**
        answered is scoped out the same way, inside the query: the resume
        continues the revision, so the report stays current-revision, but the
        user has already routed it — it stops being an open blocker until the
        loop reports again. Matched on the report id the resume recorded, not
        on a timestamp: both stamps are per-second and sit in different tables.

        A **settled** target's rows leave too: once the target reads
        ``completed`` the decision this row asks for has been made, whichever
        path made it (accept-incomplete, accept-blocked, hand-complete). A
        ``blocked`` target's blocked report stays — that decision is still open
        — and a targetless row stays, retiring only by dismissal
        (:meth:`dismiss_targetless_report`).
        """
        self._require_initialized()
        bounded_limit = max(1, min(int(limit), 100))
        blockers: list[dict[str, Any]] = []
        with self._connect() as conn:
            # One query, read row by row until the limit is met: the scan
            # never starts again, however many candidates ``keep`` passes over.
            rows = conn.execute(
                f"""
                SELECT c.id, c.kind, c.target_id, c.revision, c.round,
                       c.role_set, c.payload_json, c.brief_id, c.created_at
                FROM communications c
                LEFT JOIN targets t ON t.id = c.target_id
                WHERE c.kind = 'report'
                  AND c.payload_json LIKE '%"blocked": true%'
                  AND (c.revision IS NULL OR t.id IS NULL
                       OR t.revision IS NULL OR c.revision = t.revision)
                  AND (t.id IS NULL OR t.state != 'completed')
                  AND NOT EXISTS (
                      SELECT 1 FROM change_log resume
                      WHERE resume.target_kind = 'target'
                        AND resume.target_id = c.target_id
                        AND resume.operation = 'resume'
                        AND resume.field = 'answered_report'
                        AND resume.new_value = c.id
                  )
                  AND {abandoned_lineage_exclusion('c')}
                  AND {dismissed_report_exclusion('c')}
                ORDER BY c.created_at DESC, c.rowid DESC
                """
            )
            for row in rows:
                payload = json.loads(row["payload_json"] or "{}")
                if payload.get("blocked") is not True:
                    continue
                if report_payload_is_dismissed(payload):
                    continue
                header = self._communication_header(row)
                blocked_on = payload.get("blocked_on")
                header["blocked_on"] = (
                    str(blocked_on) if isinstance(blocked_on, str) else None
                )
                header.update(_report_checklist_facts(payload))
                if keep is not None and not keep(header):
                    continue
                blockers.append(header)
                if len(blockers) >= bounded_limit:
                    break
        return blockers

    def list_recent_incomplete_warnings(
        self,
        *,
        limit: int = 10,
        active_targets: bool | None = None,
        offset: int = 0,
        keep: Callable[[dict[str, Any]], bool] | None = None,
    ) -> list[dict[str, Any]]:
        """Report rows marked ``incomplete`` and *not* ``blocked``.

        Returns header rows ordered by ``created_at`` descending (newest first).
        The durable carrier for the user-facing incomplete-warning: a report
        with unchecked items the agent judged non-blocking. ``keep`` is the
        caller's test of a candidate, as :meth:`list_recent_blockers` takes
        it: it is handed each candidate's header as this read returns it,
        newest first, and the read returns the candidates it keeps. The
        service hands it the test of the loop's closing report, which the
        loop's reports decide and the store does not read, and on an active
        target the loop's own test beside it. With no ``keep`` every candidate
        is returned. Each entry carries the report ``summary`` and the derived
        checklist facts
        (:func:`_report_checklist_facts`). Precedence mirrors the contract — a
        report that is both ``incomplete`` and ``blocked`` surfaces as a
        blocker, not a warning, so it is excluded here.

        ``active_targets`` splits the slice by whether the target's loop
        machinery is live (state ``queued``/``inflight``): ``False`` serves
        rows on idle or unresolvable targets only, ``True`` rows on active
        targets only, ``None`` both. Every filter runs inside the query or
        within its one scan, so the limit counts kept rows within the
        requested slice and an old standing warning is never starved out of
        the window by newer rows. ``offset`` skips that many kept rows first.
        Each header carries the
        row's ``_rowid``: ``created_at`` is per-second, so insertion order is
        the only recency tie-break a caller merging two slices can trust.

        A warning a later human **resume** answered is scoped out inside the
        query, exactly as ``list_recent_blockers`` scopes an answered blocker:
        the resume continues the revision, so the report stays
        current-revision, but the user has already routed it. Both match on the
        report id the resume recorded rather than on per-second stamps. A
        zombie's late report on an abandoned dispatch never surfaces here.

        A **settled** target's rows leave too, on the same clause
        ``list_recent_blockers`` applies: a ``completed`` target's warning has
        had its decision made. A targetless row stays, retiring only by
        dismissal (:meth:`dismiss_targetless_report`).
        """
        self._require_initialized()
        bounded_limit = max(1, min(int(limit), 100))
        skip = max(0, int(offset))
        if active_targets is None:
            activity_clause = ""
        elif active_targets:
            activity_clause = (
                "AND t.id IS NOT NULL AND t.state IN ('queued', 'inflight')"
            )
        else:
            activity_clause = (
                "AND (t.id IS NULL OR t.state NOT IN ('queued', 'inflight'))"
            )
        # A zombie's late report on an abandoned dispatch is a truthful record
        # and never an Act-now row.
        abandoned_clause = abandoned_lineage_exclusion("c")
        # A dismissed row is retired, so it stops being served here.
        dismissed_clause = dismissed_report_exclusion("c")
        warnings: list[dict[str, Any]] = []
        with self._connect() as conn:
            # One query, read row by row until the limit is met, as
            # ``list_recent_blockers`` reads its own.
            rows = conn.execute(
                f"""
                SELECT c.rowid AS _rowid, c.id, c.kind, c.target_id,
                       c.revision, c.round, c.role_set, c.payload_json,
                       c.brief_id, c.created_at
                FROM communications c
                LEFT JOIN targets t ON t.id = c.target_id
                WHERE c.kind = 'report'
                  AND c.payload_json LIKE '%"incomplete": true%'
                  AND (c.revision IS NULL OR t.id IS NULL
                       OR t.revision IS NULL OR c.revision = t.revision)
                  AND (t.id IS NULL OR t.state != 'completed')
                  AND NOT EXISTS (
                      SELECT 1 FROM change_log resume
                      WHERE resume.target_kind = 'target'
                        AND resume.target_id = c.target_id
                        AND resume.operation = 'resume'
                        AND resume.field = 'answered_report'
                        AND resume.new_value = c.id
                  )
                  AND {abandoned_clause}
                  AND {dismissed_clause}
                  {activity_clause}
                ORDER BY c.created_at DESC, c.rowid DESC
                """
            )
            for row in rows:
                payload = json.loads(row["payload_json"] or "{}")
                if payload.get("incomplete") is not True:
                    continue
                if payload.get("blocked") is True:
                    continue
                if report_payload_is_dismissed(payload):
                    continue
                header = self._communication_header(row)
                header["_rowid"] = int(row["_rowid"])
                header.update(_report_checklist_facts(payload))
                if keep is not None and not keep(header):
                    continue
                if skip:
                    skip -= 1
                    continue
                warnings.append(header)
                if len(warnings) >= bounded_limit:
                    break
        return warnings

    def _communication_header(self, row: sqlite3.Row) -> dict[str, Any]:
        payload = json.loads(row["payload_json"] or "{}")
        summary = payload.get("summary")
        if not isinstance(summary, str):
            summary = None
        return {
            "id": row["id"],
            "kind": row["kind"],
            "target_id": row["target_id"],
            "revision": row["revision"],
            "round": row["round"],
            "role_set": row["role_set"],
            "summary": summary,
            "brief_id": row["brief_id"],
            "created_at": row["created_at"],
        }

    @staticmethod
    def _escape_like(text: str) -> str:
        """Escape backslash, ``%`` and ``_`` for safe LIKE matching."""
        return (
            text.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )

    # --- shared-material install ------------------------------------------

    def apply_shared_communications(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Write one `communications` row per `communication` unit.

        `id` is a portable identity, so the write is an upsert, and the family is
        written briefs first, then reports, then relays, so a report's
        `brief_id` self-reference always has its brief (sharing.md §"Bulk helpers
        and their order").

        `provenance_ids_json` arrives as `provenance` unit identities. The
        `provenance` rows land two steps later, so a uid that names no local row
        yet is stored as the identity it is — which is what a later capture
        publishes and what the next install resolves.

        Both foreign keys are nullable, so a Goal or a brief this workspace does
        not hold leaves its column empty: the row still carries the round, the
        revision and the role set it names them by.
        """
        if not rows:
            return
        ordered = sorted(
            rows, key=lambda row: _SHARED_KIND_ORDER.get(row.get("kind"), len(_SHARED_KIND_ORDER))
        )
        with self._write_transaction() as conn:
            for row in ordered:
                target_id = row.get("target_id")
                if not self._shared_target_exists(conn, target_id):
                    target_id = None
                brief_id = row.get("brief_id")
                if not self._shared_communication_exists(conn, brief_id):
                    brief_id = None
                conn.execute(
                    """
                    INSERT INTO communications (
                        id, kind, target_id, revision, round, role_set,
                        author_user, payload_json, provenance_ids_json, brief_id,
                        created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        kind = excluded.kind,
                        target_id = excluded.target_id,
                        revision = excluded.revision,
                        round = excluded.round,
                        role_set = excluded.role_set,
                        author_user = excluded.author_user,
                        payload_json = excluded.payload_json,
                        provenance_ids_json = excluded.provenance_ids_json,
                        brief_id = excluded.brief_id,
                        created_at = excluded.created_at
                    """,
                    (
                        str(row["id"]),
                        row.get("kind"),
                        target_id,
                        row.get("revision"),
                        row.get("round"),
                        row.get("role_set"),
                        row.get("author_user"),
                        json.dumps(dict(row.get("payload_json") or {}), sort_keys=True),
                        json.dumps(
                            _shared_local_provenance_ids(
                                conn, row.get("provenance_ids_json") or ()
                            )
                        ),
                        brief_id,
                        row.get("created_at"),
                    ),
                )

    def delete_shared_communications(self, unit_ids: Sequence[str]) -> None:
        """Delete the `communications` rows a sharing install's result drops.

        One row per `communication` unit, by its portable identity (sharing.md
        §"Bulk helpers and their order").

        A row naming a deleted communication keeps its own history with the
        reference cleared.
        """
        ids = sorted({str(unit_id) for unit_id in unit_ids})
        if not ids:
            return
        placeholders = ", ".join("?" for _ in ids)
        with self._write_transaction() as conn:
            bound = conn.execute(
                f"SELECT 1 FROM agent_sessions WHERE brief_id IN ({placeholders}) LIMIT 1",
                ids,
            ).fetchone()
            cited = conn.execute(
                f"SELECT 1 FROM nodes WHERE provenance_report_id IN ({placeholders}) "
                f"OR origin_report_id IN ({placeholders}) LIMIT 1",
                ids + ids,
            ).fetchone()
            conn.executemany(
                "DELETE FROM communications WHERE id = ?", [(unit_id,) for unit_id in ids]
            )
            if bound is not None:
                self._bump_revision_in_conn(conn, "sessions", actor="system")
            if cited is not None:
                self._bump_revision_in_conn(conn, "graph", actor="system")

    @staticmethod
    def _shared_communication_exists(conn: sqlite3.Connection, ident: Any) -> bool:
        """Whether a published communication reference names a row that is here.

        A point lookup by primary key, for the install's reference resolution:
        the brief a report answers, the brief a session was serving, the brief
        and report a judgment was cast under. Not an enumeration, and the
        abandoned-lineage filter would answer the wrong question here — an
        abandoned dispatch's rows are still the history the reference names.
        """
        if ident is None:
            return False
        return (
            conn.execute(
                "SELECT 1 FROM communications WHERE id = ? LIMIT 1", (str(ident),)
            ).fetchone()
            is not None
        )


#: The order the install writes the kinds in, so a report's brief precedes it.
_SHARED_KIND_ORDER: Mapping[str, int] = {"brief": 0, "report": 1, "relay": 2}


def _shared_local_provenance_ids(
    conn: sqlite3.Connection, identities: Sequence[Any]
) -> list[str]:
    """Each published `provenance` identity as the local row id that holds it."""
    local: list[str] = []
    for identity in identities:
        row = conn.execute(
            "SELECT provenance_id FROM provenance WHERE uid = ?", (str(identity),)
        ).fetchone()
        local.append(str(row["provenance_id"]) if row is not None else str(identity))
    return local

