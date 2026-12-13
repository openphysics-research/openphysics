"""Table owners for `agent_sessions`, `staffing_snapshots`,
`delegation_events`, `turns`, `session_artifact_records`."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from typing import Any, Callable, Mapping, Sequence

from ..common import utc_now, utc_seconds_ago
from ..errors import ValidationError
from ._internal import new_uid
from .communications import abandoned_lineage_exclusion
from ..vocab import ARTIFACT_KIND, PROVIDER


#: The `agent_sessions` columns the `attribution_session` unit family publishes.
_PUBLISHED_SESSION_COLUMNS = (
    "session_id",
    "display_name",
    "session_kind",
    "brief_id",
    "staffing_snapshot_hash",
    "role_attribution",
    "role_attribution_confidence",
    "provider",
    "model",
    "started_at",
    "ended_at",
)

#: The `delegation_events` columns the `attribution_delegation` family publishes:
#: every column but the transcript-drift pair.
_PUBLISHED_DELEGATION_COLUMNS = (
    "delegation_event_id",
    "provider",
    "parent_session_id",
    "child_session_id",
    "spawn_at",
    "observed_at",
    "provider_action",
    "prompt_hash",
    "requested_model",
    "requested_effort",
    "requested_context_policy",
    "inferred_roles",
    "inferred_targets",
    "inferred_deliverables",
    "confidence",
    "evidence_note",
)


class _SessionsMixin:
    """Session/turn/delegation writers and readers."""

    @staticmethod
    def _published_attribution(
        conn: sqlite3.Connection,
        *,
        sessions: Sequence[str] = (),
        delegations: Sequence[str] = (),
    ) -> dict[tuple[str, str], tuple[Any, ...]]:
        """What the two attribution families publish of the named rows.

        Keyed by table and row id. A row that does not exist has no entry, so an
        insert changes the mapping as an edit does.
        """
        published: dict[tuple[str, str], tuple[Any, ...]] = {}
        for table, columns, ids in (
            ("agent_sessions", _PUBLISHED_SESSION_COLUMNS, sessions),
            ("delegation_events", _PUBLISHED_DELEGATION_COLUMNS, delegations),
        ):
            wanted = sorted({str(value) for value in ids if value})
            if not wanted:
                continue
            placeholders = ", ".join("?" for _ in wanted)
            rows = conn.execute(
                f"SELECT {', '.join(columns)} FROM {table} "
                f"WHERE {columns[0]} IN ({placeholders})",
                tuple(wanted),
            ).fetchall()
            published.update({(table, str(row[0])): tuple(row) for row in rows})
        return published

    def _bump_sessions_if_published(
        self,
        conn: sqlite3.Connection,
        before: Mapping[tuple[str, str], tuple[Any, ...]],
        after: Mapping[tuple[str, str], tuple[Any, ...]],
        *,
        actor: str,
    ) -> None:
        """Bump `sessions` when a write changed what the attribution families publish.

        Transcript sync rewrites every session and delegation it reads on each
        pass, so the bump follows the published columns rather than the write:
        a preview signs `sessions` (sharing.md §"Preview validity"), and a pass
        that found nothing new must leave it where it was.
        """
        if before != after:
            self._bump_revision_in_conn(conn, "sessions", actor=actor)

    def _staffing_snapshot_hash(self, conn: sqlite3.Connection, staffing_snapshot: str) -> str:
        """Content-address ``staffing_snapshot`` into `staffing_snapshots`.

        Session rows carry the roster they started under by reference: the
        roster changes only when staffing is edited, so a run of sessions
        under one roster stores one copy of it. A row an imported session left
        as the placeholder for this hash takes the roster now recorded.
        """
        snapshot_hash = hashlib.sha256(staffing_snapshot.encode("utf-8")).hexdigest()
        conn.execute(
            """
            INSERT INTO staffing_snapshots (
                snapshot_hash, snapshot_json, first_recorded_at
            ) VALUES (?, ?, ?)
            ON CONFLICT(snapshot_hash) DO UPDATE SET
                snapshot_json = excluded.snapshot_json
            WHERE staffing_snapshots.snapshot_json = ?
            """,
            (
                snapshot_hash,
                staffing_snapshot,
                utc_now(),
                SHARED_STAFFING_PLACEHOLDER_JSON,
            ),
        )
        return snapshot_hash

    def _ensure_session_placeholder(
        self,
        conn: sqlite3.Connection,
        *,
        session_id: str,
        provider: str,
        staffing_snapshot: str,
        started_at: str,
    ) -> None:
        """Insert a placeholder `agent_sessions` row if none exists."""
        inserted = conn.execute(
            """
            INSERT OR IGNORE INTO agent_sessions (
                session_id, display_name, session_kind, brief_id, staffing_snapshot_hash,
                role_attribution, role_attribution_confidence,
                provider, model, transcript_path, started_at, ended_at
            ) VALUES (?, NULL, 'unknown', NULL, ?, NULL, 'unattributed', ?, NULL, NULL, ?, NULL)
            """,
            (
                session_id,
                self._staffing_snapshot_hash(conn, staffing_snapshot),
                provider,
                started_at,
            ),
        ).rowcount
        self._bump_sessions_on_insert(conn, inserted, actor="system")

    def _bump_sessions_on_insert(
        self, conn: sqlite3.Connection, inserted: int, *, actor: str
    ) -> None:
        """Bump `sessions` when a write inserted an `agent_sessions` row.

        A new row is a new `attribution_session` unit, and `sessions` is the
        revision a Pull or Move Base preview signs for that family
        (`sharing.md` §"Preview validity"). The turn-liveness marker a row
        carries moves `liveness` alone.
        """
        if inserted:
            self._bump_revision_in_conn(conn, "sessions", actor=actor)

    def upsert_session_record(self, session: Mapping[str, Any]) -> None:
        self._require_initialized()
        session_id = str(session["session_id"])
        staffing_snapshot = json.dumps(session.get("staffing_snapshot", {}), sort_keys=True)
        with self._write_transaction() as conn:
            published = self._published_attribution(conn, sessions=[session_id])
            existing = conn.execute(
                "SELECT 1 FROM agent_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO agent_sessions (
                        session_id, display_name, session_kind, brief_id, staffing_snapshot_hash,
                        role_attribution, role_attribution_confidence,
                        provider, model, transcript_path, started_at, ended_at
                    ) VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        session.get("display_name"),
                        session.get("session_kind", "unknown"),
                        self._staffing_snapshot_hash(conn, staffing_snapshot),
                        session.get("role_attribution"),
                        session.get("role_attribution_confidence", "unattributed"),
                        session.get("provider"),
                        session.get("model"),
                        session.get("transcript_path"),
                        session.get("started_at") or session.get("updated_at") or utc_now(),
                        session.get("ended_at"),
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE agent_sessions
                    SET display_name = COALESCE(?, display_name),
                        session_kind = CASE WHEN role_attribution_confidence = 'certain'
                                            THEN session_kind ELSE ? END,
                        role_attribution = CASE WHEN role_attribution_confidence = 'certain'
                                                THEN role_attribution ELSE COALESCE(?, role_attribution) END,
                        role_attribution_confidence = CASE WHEN role_attribution_confidence = 'certain'
                                                           THEN 'certain' ELSE ? END,
                        provider = COALESCE(?, provider), model = COALESCE(?, model),
                        transcript_path = COALESCE(?, transcript_path),
                        started_at = COALESCE(started_at, ?),
                        ended_at = COALESCE(?, ended_at)
                    WHERE session_id = ?
                    """,
                    (
                        session.get("display_name"),
                        session.get("session_kind", "unknown"),
                        session.get("role_attribution"),
                        session.get("role_attribution_confidence", "unattributed"),
                        session.get("provider"),
                        session.get("model"),
                        session.get("transcript_path"),
                        session.get("started_at") or session.get("updated_at") or utc_now(),
                        session.get("ended_at"),
                        session_id,
                    ),
                )
            self._bump_sessions_if_published(
                conn,
                published,
                self._published_attribution(conn, sessions=[session_id]),
                actor="system",
            )

    def bind_active_brief(
        self,
        *,
        session_id: str,
        brief_id: str,
        staffing_snapshot: str,
        started_at: str | None = None,
        supersede_prior: bool = False,
    ) -> None:
        """Boundary-authoritative active-brief binding: record ``session_id →
        brief_id`` on ``agent_sessions``.

        This is the durable, cross-process replacement for the per-process
        ``_active_briefs`` cache. Only ``brief_id`` is owned here — role,
        target, and round derive from the referenced brief — so the transcript
        watcher's heuristic attribution (which never writes ``brief_id``) is left
        as a cross-check, not clobbered.

        ``supersede_prior`` ends any other open binding before this one is
        established. It is set for the id-less serial-dispatch path — the user
        asserts subagents run serially, so a new binding means the previous
        subagent is done — giving a single open binding window for attribution.
        Scoped to ``seq:`` (id-less) bindings: it only supersedes the
        shared id-less slot, never an id-ful binding (which keys its own session
        and ends on subagent-stop). So a knob-true id-less call on a harness that
        is actually injecting ids leaves the id-ful peer's binding intact rather
        than stomping it.
        """
        self._require_initialized()
        started = started_at or utc_now()
        with self._write_transaction() as conn:
            if supersede_prior:
                conn.execute(
                    "UPDATE agent_sessions SET ended_at = ? "
                    "WHERE brief_id IS NOT NULL AND ended_at IS NULL "
                    "AND session_id LIKE 'seq:%' AND session_id != ?",
                    (started, session_id),
                )
            conn.execute(
                """
                INSERT INTO agent_sessions (
                    session_id, display_name, session_kind, brief_id, staffing_snapshot_hash,
                    role_attribution, role_attribution_confidence,
                    provider, model, transcript_path, started_at, ended_at
                ) VALUES (?, NULL, 'subagent', ?, ?, NULL, 'unattributed', NULL, NULL, NULL, ?, NULL)
                ON CONFLICT(session_id) DO UPDATE SET brief_id = excluded.brief_id, ended_at = NULL
                """,
                (
                    session_id,
                    brief_id,
                    self._staffing_snapshot_hash(conn, staffing_snapshot),
                    started,
                ),
            )
            # Bump ``sessions`` so the attention cache re-derives the hook-firing
            # signal when a binding lands (id-ful vs. id-less is what the
            # registered-but-not-firing detection reads).
            self._bump_revision_in_conn(conn, "sessions", actor="agent")

    def bind_idless_if_slot_empty(
        self,
        *,
        session_id: str,
        brief_id: str,
        staffing_snapshot: str,
        started_at: str | None = None,
    ) -> bool:
        """Atomic id-less bind: bind only when no open ``seq:`` binding exists.

        The open-slot check and the insert run in **one** ``BEGIN IMMEDIATE``
        transaction (SQLite serializes writers), so two concurrent id-less
        ``get_brief`` calls cannot both pass the check and both persist — the
        refusal is guaranteed, not best-effort (closes the check-then-bind
        TOCTOU). "Occupied" means any open (``ended_at IS NULL``) ``seq:`` binding
        exists; reportedness is **not** part of the predicate — a reported-but-open
        prior binding still breaks the ≤1-open invariant id-less resolution relies
        on, because the reporting subagent may re-report. Scoped to ``seq:`` so a
        stale id-ful binding (SubagentStop hook down) never false-refuses. Returns
        ``True`` when the binding was written, ``False`` when the slot was occupied
        (the caller raises the user-facing refusal). ``session_id`` must be a
        synthesized ``seq:`` id (the caller owns that).
        """
        self._require_initialized()
        started = started_at or utc_now()
        with self._write_transaction() as conn:
            occupied = conn.execute(
                "SELECT 1 FROM agent_sessions "
                "WHERE brief_id IS NOT NULL AND ended_at IS NULL "
                "AND session_id LIKE 'seq:%' LIMIT 1"
            ).fetchone()
            if occupied is not None:
                return False
            conn.execute(
                """
                INSERT INTO agent_sessions (
                    session_id, display_name, session_kind, brief_id, staffing_snapshot_hash,
                    role_attribution, role_attribution_confidence,
                    provider, model, transcript_path, started_at, ended_at
                ) VALUES (?, NULL, 'subagent', ?, ?, NULL, 'unattributed', NULL, NULL, NULL, ?, NULL)
                ON CONFLICT(session_id) DO UPDATE SET brief_id = excluded.brief_id, ended_at = NULL
                """,
                (
                    session_id,
                    brief_id,
                    self._staffing_snapshot_hash(conn, staffing_snapshot),
                    started,
                ),
            )
            self._bump_revision_in_conn(conn, "sessions", actor="agent")
            return True

    def clear_active_brief(self, *, session_id: str) -> bool:
        """End an active-brief binding (idempotent; leaves the session row for
        the watcher to enrich). Returns whether a row was closed.

        Scoped to rows that actually carry a binding, like :meth:`reap_binding`:
        an unscoped ``ended_at`` write would end whatever session the caller
        named — including a *main* thread, whose ``ended_at`` drops it from the
        live set the presence indicator reads.
        """
        self._require_initialized()
        with self._write_transaction() as conn:
            cur = conn.execute(
                "UPDATE agent_sessions SET ended_at = ? "
                "WHERE session_id = ? AND brief_id IS NOT NULL AND ended_at IS NULL",
                (utc_now(), session_id),
            )
            if cur.rowcount:
                self._bump_revision_in_conn(conn, "sessions", actor="system")
            return bool(cur.rowcount)

    def is_main_session(self, session_id: str) -> bool:
        """True when ``session_id`` names a stored main thread.

        The one discriminator available to a stop envelope whose id may be the
        parent's rather than the subagent's: main threads are stored
        ``session_kind='main'`` by the identity / turn-liveness hooks, subagents
        never are.
        """
        self._require_initialized()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM agent_sessions WHERE session_id = ? AND session_kind = 'main'",
                (session_id,),
            ).fetchone()
        return row is not None

    def resolve_active_brief_binding(
        self, *, subagent_session_id: str | None, conn: sqlite3.Connection | None = None
    ) -> tuple[str, str] | None:
        """Resolve the active binding to ``(brief_id, session_id)`` or ``None``.

        When a ``subagent_session_id`` is present (a harness that injects
        per-subagent ids, hence parallel-capable) the lookup is that session
        only — never a shared-slot fallback that could resolve another
        subagent's brief. When it is absent (a hookless harness, whose
        subagents are strictly sequential) the latest still-open *id-less*
        (``seq:``-keyed) bound session is unambiguous.

        The id-less branch is scoped to ``seq:``-prefixed bindings so it can only
        resolve to a binding from the shared id-less slot — never a stale id-ful
        binding (e.g. one left open because a SubagentStop hook did not fire). This
        scope must match the id-less overlap check in
        :meth:`bind_idless_if_slot_empty`, or an id-less write could resolve to an
        id-ful binding the overlap check ignored.
        """
        self._require_initialized()
        with self._reading(conn) as conn:
            if subagent_session_id is not None:
                row = conn.execute(
                    "SELECT session_id, brief_id FROM agent_sessions "
                    "WHERE session_id = ? AND brief_id IS NOT NULL",
                    (subagent_session_id,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT session_id, brief_id FROM agent_sessions "
                    "WHERE brief_id IS NOT NULL AND ended_at IS NULL "
                    "AND session_id LIKE 'seq:%' "
                    "ORDER BY started_at DESC, rowid DESC LIMIT 1"
                ).fetchone()
            return (row["brief_id"], row["session_id"]) if row is not None else None

    def list_open_bindings(self) -> list[dict[str, Any]]:
        """Enumerate all open active-brief bindings (id-less **and** id-ful), for
        the reap picker and the attention surface.

        Returns one dict per open binding (``ended_at IS NULL``, ``brief_id`` set):
        ``session_id``, ``brief_id``, ``started_at``, ``idless`` (``seq:``-keyed),
        and ``reported`` (a ``communications(kind='report')`` row references the
        brief). The surface lists id-ful open bindings too — a pile of them is a
        real SubagentStop-down signal — even though only the id-less subset gates
        the overlap refusal.
        """
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT s.session_id, s.brief_id, s.started_at,
                       EXISTS (
                           SELECT 1 FROM communications r
                           WHERE r.kind = 'report' AND r.brief_id = s.brief_id
                       ) AS reported
                FROM agent_sessions s
                WHERE s.brief_id IS NOT NULL AND s.ended_at IS NULL
                ORDER BY s.started_at DESC, s.rowid DESC
                """
            ).fetchall()
        return [
            {
                "session_id": row["session_id"],
                "brief_id": row["brief_id"],
                "started_at": row["started_at"],
                "idless": str(row["session_id"]).startswith("seq:"),
                "reported": bool(row["reported"]),
            }
            for row in rows
        ]

    def sessions_with_bound_brief(self, session_ids: Sequence[str]) -> set[str]:
        """Which of ``session_ids`` a brief is bound to: the sessions of a
        dispatch, whether the binding is open or has ended."""
        self._require_initialized()
        wanted = sorted({session for session in session_ids if session})
        if not wanted:
            return set()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT session_id FROM agent_sessions WHERE brief_id IS NOT NULL "
                f"AND session_id IN ({', '.join('?' for _ in wanted)})",
                tuple(wanted),
            ).fetchall()
        return {str(row["session_id"]) for row in rows}

    def reap_binding(self, *, session_id: str) -> bool:
        """User-evidenced close of one specific open binding (reap).

        Sets ``ended_at`` on the named binding when it is open, so the id-less
        overlap check (in :meth:`bind_idless_if_slot_empty`) and id-less resolution
        see a clean slate on the next ``get_brief``. Returns ``True`` when a row was
        closed, ``False`` when the binding was absent or already closed (idempotent).
        Targets one session so it never closes a live peer.
        """
        self._require_initialized()
        with self._write_transaction() as conn:
            cur = conn.execute(
                "UPDATE agent_sessions SET ended_at = ? "
                "WHERE session_id = ? AND brief_id IS NOT NULL AND ended_at IS NULL",
                (utc_now(), session_id),
            )
            if cur.rowcount:
                self._bump_revision_in_conn(conn, "sessions", actor="human")
            return bool(cur.rowcount)

    def brief_binding_firing_window(self, *, seconds: int) -> dict[str, Any]:
        """Behavioral firing signal for the ``pre_call`` attribution hook.

        Counts active-brief bindings created within the last ``seconds``, split by
        whether a per-subagent id was injected. id-less bindings carry the
        ``seq:`` session-id prefix (synthesized when no id arrived — the PreToolUse
        hook did not fire); id-ful bindings carry the harness-injected id. A
        registered hook that produces only id-less bindings over a window with
        brief activity is registered-but-not-firing (silently skipped because
        unapproved/untrusted) — a state a config read alone cannot see. Main-thread
        rows (``brief_id IS NULL``) are excluded, so only real brief dispatch
        counts.
        """
        self._require_initialized()
        cutoff = utc_seconds_ago(seconds)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                  COALESCE(SUM(CASE WHEN session_id LIKE 'seq:%' THEN 1 ELSE 0 END), 0) AS idless,
                  COALESCE(SUM(CASE WHEN session_id NOT LIKE 'seq:%' THEN 1 ELSE 0 END), 0) AS idful,
                  MAX(CASE WHEN session_id LIKE 'seq:%' THEN started_at END) AS latest_idless_at,
                  MAX(CASE WHEN session_id NOT LIKE 'seq:%' THEN started_at END) AS latest_idful_at
                FROM agent_sessions
                WHERE brief_id IS NOT NULL AND started_at >= ?
                """,
                (cutoff,),
            ).fetchone()
        return {
            "idless": int(row["idless"]),
            "idful": int(row["idful"]),
            "latest_idless_at": row["latest_idless_at"],
            "latest_idful_at": row["latest_idful_at"],
        }

    def get_session_bundle_stamp(self, session_id: str) -> dict[str, Any] | None:
        """The bind-time composition stamp for one session, or ``None``.

        The serve-side staleness read (``composition_state``) compares the origin
        ``composed_bundle_hash`` and includes the bound
        role attribution and start time.
        """
        self._require_initialized()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT composed_bundle_hash, role_attribution, started_at "
                "FROM agent_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "composed_bundle_hash": row["composed_bundle_hash"],
            "role_attribution": row["role_attribution"],
            "started_at": row["started_at"],
        }

    def current_bundle_hash(self, role_set: str) -> str | None:
        """The current composed-bundle content hash for a staff-member ``role_set``.

        Reads the latest provider-artifact manifest's per-bundle content hashes
        (``composition.bundle_hashes``, keyed on ``"staff." + role_set``) — the
        same map the stale-skill and subscription machinery reads. ``None`` when no
        manifest exists yet or the role_set has no composed bundle. Stamped onto a
        main session at bind time so the attention layer can later detect that a
        live thread is running a since-recomposed role file.

        Scoped to the **configured** provider: a project that has ever composed
        for a second harness carries that harness's manifests in the same table,
        and the newest row overall would stamp a bundle hash from a map the
        running session's role file was never composed from."""
        provider = self.load_config().get("provider") or PROVIDER.default
        manifests = self.list_provider_artifact_manifests(limit=1, provider=provider)
        if not manifests:
            return None
        composition = (manifests[0].get("manifest", {}) or {}).get("composition", {}) or {}
        bundle_hashes = composition.get("bundle_hashes", {}) or {}
        return bundle_hashes.get(f"staff.{role_set}")

    def bind_main_session_role(
        self, *, session_id: str, role_set: str, started_at: str | None = None
    ) -> None:
        """Born-certain main-thread identity: bind ``session_id`` → ``role_set``
        at ``session_kind='main'`` / ``confidence='certain'`` (the main-thread
        analogue of subagent Layer-1, sourced from the ``workflow.get_status``
        ``role_set`` argument). Latest ``role_set`` wins — an AO split↔joint
        switch on a continuing thread updates the bound key.

        Event-driven supersede: binding role ``R`` ends any *other* main
        session on the same role ``R`` (sets ``ended_at`` and clears its
        turn-liveness marker) — a fresh main thread for ``R`` (a ``/clear`` respawn)
        is taken as proof the prior ``R`` thread is retired. This is deliberate and
        it is the *only* session-end signal available: the harness exposes turn-end
        (``Stop`` → ``mark_turn_idle``) but no main-session-end hook, and a user may
        leave an idle thread open indefinitely — so "a new same-role_set main
        appeared" is the sole retirement evidence, and we assume the prior one is no
        longer used. Ending it drops it from the "live" set both the presence
        indicator and the stale-main-bundle warning read.

        Role-scoped and self-excluded, so it never ends the split-AO peer (Assistant
        vs Orchestrator are distinct role-set keys) nor this session (preserving the
        identity/liveness orthogonality). No clock backstop (the mirror of the
        scoped supersede).

        Accepted limitation of that assumption: if two main threads bind the *same*
        role_set concurrently and the first is genuinely still alive (a crash/
        lost-hook double-bind — a state the AO model treats as not-normally-occurring,
        since split-AO peers have distinct keys), the second's bind ends the first's
        row and the first no longer surfaces its stale-bundle warning even if it is
        running stale instructions, until it too respawns. We do not revive an ended
        row on its own re-bind: doing so would make two such concurrent same-role
        mains end-and-revive each other every turn, churning the ``liveness`` SSE and
        attention recompute — trading this quiet edge for a noisy one in the same
        should-not-occur state. Documented, not fixed.

        ``composed_bundle_hash`` is stamped on insert and re-stamped only when
        ``role_attribution`` changes (an AO split↔joint switch), never on an ordinary
        same-role rebind — so it records the session's *origin* composition, not the
        current one, which is what lets the stale-main-bundle warning survive the
        stale thread's own every-turn ``get_status``."""
        self._require_initialized()
        started = started_at or utc_now()
        staffing_snapshot = json.dumps(self.load_config().get("staff", []), sort_keys=True)
        # Resolve the current composed-bundle hash for this role_set BEFORE the
        # write transaction (it opens its own read connection). This is the
        # session's *origin* bundle — the composition it started under — so the
        # stale-main-bundle warning can later detect that a live thread
        # is running a since-recomposed role file. It is stamped on INSERT and only
        # re-stamped when the role_attribution changes (an AO split↔joint switch
        # re-baselines the thread to its new role's bundle); a same-role rebind (the
        # thread's ordinary every-turn get_status) must NOT re-stamp, or the warning
        # would self-clear on the stale thread's own next turn.
        bundle_hash = self.current_bundle_hash(role_set)
        with self._write_transaction() as conn:
            before = self._bound_identity(conn, session_id)
            conn.execute(
                """
                INSERT INTO agent_sessions (
                    session_id, display_name, session_kind, brief_id, staffing_snapshot_hash,
                    role_attribution, role_attribution_confidence,
                    provider, model, transcript_path, started_at, ended_at, composed_bundle_hash
                ) VALUES (?, NULL, 'main', NULL, ?, ?, 'certain', NULL, NULL, NULL, ?, NULL, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    session_kind = 'main',
                    role_attribution = excluded.role_attribution,
                    role_attribution_confidence = 'certain',
                    composed_bundle_hash = CASE
                        WHEN agent_sessions.role_attribution IS NOT excluded.role_attribution
                        THEN excluded.composed_bundle_hash
                        ELSE agent_sessions.composed_bundle_hash
                    END
                """,
                (
                    session_id,
                    self._staffing_snapshot_hash(conn, staffing_snapshot),
                    role_set,
                    started,
                    bundle_hash,
                ),
            )
            # A fresh main for this role ends the prior same-role main (sets
            # ended_at — the sole session-end signal; see docstring) so it drops from
            # the live set the presence indicator and the stale-bundle warning read.
            # An ended row is never revived on its own re-bind, by design (docstring:
            # the concurrent-same-role limitation).
            superseded = conn.execute(
                "UPDATE agent_sessions SET current_turn_started_at = NULL, ended_at = ? "
                "WHERE session_kind = 'main' AND role_attribution = ? "
                "AND session_id != ? AND ended_at IS NULL",
                (started, role_set, session_id),
            )
            # Re-derive the attention inbox when the bind changed a row (the
            # stale-main-bundle slot): `sessions` is already an
            # attention-contributing revision and the session-write channel, and —
            # unlike `liveness` — drives no heavy `/sessions` refetch SSE. A
            # same-role rebind, the thread's every-turn `get_status`, changes no
            # row, so it moves nothing: `sessions` is also the revision a Pull or
            # Move Base preview signs for the session family (sharing.md
            # §"Preview validity"), and a turn boundary must not refresh one.
            if before != self._bound_identity(conn, session_id) or superseded.rowcount:
                self._bump_revision_in_conn(conn, "sessions", actor="system")
            if superseded.rowcount:
                self._bump_revision_in_conn(conn, "liveness", actor="system")

    @staticmethod
    def _bound_identity(conn: sqlite3.Connection, session_id: str) -> tuple[Any, ...] | None:
        """The columns a main-identity bind writes, as the row holds them now."""
        row = conn.execute(
            "SELECT session_kind, role_attribution, role_attribution_confidence, "
            "composed_bundle_hash FROM agent_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return None if row is None else tuple(row)

    def mark_turn_running(self, *, session_id: str, started_at: str | None = None) -> None:
        """Liveness ON (best-effort): a main thread entered a turn. Sets
        ``current_turn_started_at`` and bumps the ``liveness`` revision. Identity
        may not be known yet (turn-start can precede the first
        ``workflow.get_status``), so a fresh row is seeded ``main`` /
        ``unattributed`` and refined by :meth:`bind_main_session_role` later.

        Same-session self-heal: the upsert overwrites
        ``current_turn_started_at`` with the new turn's timestamp, so a continuing
        session's stale marker (a dropped prior turn-end on the *same* session) is
        corrected here on its next turn-start. The cross-session case (a ``/clear``
        respawn under the same role) is handled by :meth:`bind_main_session_role`."""
        self._require_initialized()
        started = started_at or utc_now()
        staffing_snapshot = json.dumps(self.load_config().get("staff", []), sort_keys=True)
        with self._write_transaction() as conn:
            known = conn.execute(
                "SELECT 1 FROM agent_sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            conn.execute(
                """
                INSERT INTO agent_sessions (
                    session_id, display_name, session_kind, brief_id, staffing_snapshot_hash,
                    role_attribution, role_attribution_confidence,
                    provider, model, transcript_path, started_at, ended_at,
                    current_turn_started_at
                ) VALUES (?, NULL, 'main', NULL, ?, NULL, 'unattributed', NULL, NULL, NULL, ?, NULL, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    current_turn_started_at = excluded.current_turn_started_at
                """,
                (
                    session_id,
                    self._staffing_snapshot_hash(conn, staffing_snapshot),
                    started,
                    started,
                ),
            )
            self._bump_revision_in_conn(conn, "liveness", actor="agent")
            self._bump_sessions_on_insert(conn, known is None, actor="agent")

    def mark_turn_idle(self, *, session_id: str) -> None:
        """Liveness OFF (best-effort): a main thread's turn ended. Idempotent
        — clears ``current_turn_started_at`` and bumps ``liveness`` only when a
        running marker was actually cleared."""
        self._require_initialized()
        with self._write_transaction() as conn:
            cur = conn.execute(
                "UPDATE agent_sessions SET current_turn_started_at = NULL "
                "WHERE session_id = ? AND current_turn_started_at IS NOT NULL",
                (session_id,),
            )
            if cur.rowcount:
                self._bump_revision_in_conn(conn, "liveness", actor="agent")

    def mark_session_served_full_snapshot(self, session_id: str) -> bool:
        """Return ``True`` the first time ``session_id`` is served a full status
        snapshot, ``False`` thereafter. Race-free (single write transaction),
        independent of the identity hook: a ``/clear`` yields a fresh
        ``session_id`` ⇒ unseen ⇒ fresh snapshot. Backs
        ``BackendService._caller_needs_full_snapshot``."""
        self._require_initialized()
        now = utc_now()
        staffing_snapshot = json.dumps(self.load_config().get("staff", []), sort_keys=True)
        with self._write_transaction() as conn:
            inserted = conn.execute(
                """
                INSERT OR IGNORE INTO agent_sessions (
                    session_id, display_name, session_kind, brief_id, staffing_snapshot_hash,
                    role_attribution, role_attribution_confidence,
                    provider, model, transcript_path, started_at, ended_at
                ) VALUES (?, NULL, 'main', NULL, ?, NULL, 'unattributed', NULL, NULL, NULL, ?, NULL)
                """,
                (session_id, self._staffing_snapshot_hash(conn, staffing_snapshot), now),
            ).rowcount
            self._bump_sessions_on_insert(conn, inserted, actor="agent")
            cur = conn.execute(
                "UPDATE agent_sessions SET full_snapshot_served_at = ? "
                "WHERE session_id = ? AND full_snapshot_served_at IS NULL",
                (now, session_id),
            )
            return bool(cur.rowcount)

    def load_serve_cursor(self, session_id: str) -> dict[str, Any] | None:
        """The get_status serve cursor for ``session_id``, or ``None`` before
        the first serve.

        The cursor is daemon-held state the agent never sees: the per-domain
        revision vector and the flattened settings this session was last
        served, the serve time, and the ``status_instruction`` fragment ids
        that were active at that serve (the edge-tracking half: an
        instruction active now but absent from the stored list is *newly*
        active). An unknown session id and a fresh thread both read as
        first-serve (``None``).
        """
        self._require_initialized()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT last_served_revisions, last_served_settings, last_served_at, "
                "last_served_instructions, last_served_digest "
                "FROM agent_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None or row["last_served_revisions"] is None:
            return None
        return {
            "revisions": json.loads(row["last_served_revisions"]),
            "settings": json.loads(row["last_served_settings"] or "{}"),
            "served_at": row["last_served_at"],
            "instructions": json.loads(row["last_served_instructions"] or "[]"),
            # Small serve digest: the bases no revision expresses — the
            # delta-annotation counters, the compact active-targets clause the
            # quiet headline reuses while the dispatch domains are unchanged,
            # the failing readiness checks, the report rows and the guidance
            # entries the session was shown.
            "digest": json.loads(row["last_served_digest"] or "{}"),
        }

    def write_serve_cursor(
        self,
        session_id: str,
        *,
        revisions: Mapping[str, int],
        settings: Mapping[str, Any],
        instructions: Sequence[str] = (),
        digest: Mapping[str, Any] | None = None,
    ) -> None:
        """Persist the just-served cursor for ``session_id``.

        Inserts a minimal main-session row when the id is unknown — the same
        idiom as :meth:`mark_session_served_full_snapshot` — so cursor custody
        never depends on the identity hook having fired first.
        """
        self._require_initialized()
        now = utc_now()
        staffing_snapshot = json.dumps(self.load_config().get("staff", []), sort_keys=True)
        with self._write_transaction() as conn:
            inserted = conn.execute(
                """
                INSERT OR IGNORE INTO agent_sessions (
                    session_id, display_name, session_kind, brief_id, staffing_snapshot_hash,
                    role_attribution, role_attribution_confidence,
                    provider, model, transcript_path, started_at, ended_at
                ) VALUES (?, NULL, 'main', NULL, ?, NULL, 'unattributed', NULL, NULL, NULL, ?, NULL)
                """,
                (session_id, self._staffing_snapshot_hash(conn, staffing_snapshot), now),
            ).rowcount
            self._bump_sessions_on_insert(conn, inserted, actor="agent")
            conn.execute(
                "UPDATE agent_sessions SET last_served_revisions = ?, "
                "last_served_settings = ?, last_served_at = ?, "
                "last_served_instructions = ?, last_served_digest = ? "
                "WHERE session_id = ?",
                (
                    json.dumps(dict(revisions), sort_keys=True),
                    json.dumps(dict(settings), sort_keys=True),
                    now,
                    json.dumps(sorted(instructions)),
                    json.dumps(dict(digest or {}), sort_keys=True),
                    session_id,
                ),
            )

    def upsert_turn_records(self, session_id: str, turns: Sequence[Mapping[str, Any]]) -> None:
        self._require_initialized()
        with self._write_transaction() as conn:
            for turn in turns:
                turn_id = str(turn["turn_id"])
                conn.execute(
                    """
                    INSERT INTO turns (turn_id, session_id, turn_index, started_at, ended_at, tool_calls, openphysics_writes)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(turn_id) DO UPDATE SET
                        turn_index = excluded.turn_index,
                        started_at = COALESCE(turns.started_at, excluded.started_at),
                        ended_at = COALESCE(excluded.ended_at, turns.ended_at),
                        tool_calls = excluded.tool_calls,
                        openphysics_writes = excluded.openphysics_writes
                    """,
                    (
                        turn_id,
                        session_id,
                        int(turn["turn_index"]),
                        turn.get("started_at") or utc_now(),
                        turn.get("ended_at"),
                        int(turn.get("tool_calls", 0)),
                        int(turn.get("openphysics_writes", 0)),
                    ),
                )

    def upsert_delegation_events(self, events: Sequence[Mapping[str, Any]]) -> None:
        self._require_initialized()
        if not events:
            return
        event_ids = [str(event["delegation_event_id"]) for event in events]
        session_ids = [
            str(session_id)
            for event in events
            for session_id in (event["parent_session_id"], event.get("child_session_id"))
            if session_id
        ]
        with self._write_transaction() as conn:
            published = self._published_attribution(
                conn, sessions=session_ids, delegations=event_ids
            )
            for event in events:
                staffing_snapshot = json.dumps(self.load_config().get("staff", []), sort_keys=True)
                self._ensure_session_placeholder(
                    conn,
                    session_id=str(event["parent_session_id"]),
                    provider=str(event["provider"]),
                    staffing_snapshot=staffing_snapshot,
                    started_at=event.get("spawn_at") or event.get("observed_at") or utc_now(),
                )
                child_session_id = event.get("child_session_id")
                if child_session_id:
                    self._ensure_session_placeholder(
                        conn,
                        session_id=str(child_session_id),
                        provider=str(event["provider"]),
                        staffing_snapshot=staffing_snapshot,
                        started_at=event.get("spawn_at") or event.get("observed_at") or utc_now(),
                    )
                conn.execute(
                    """
                    INSERT INTO delegation_events (
                        delegation_event_id, provider, parent_session_id, child_session_id, spawn_at, observed_at,
                        provider_action, prompt_hash, requested_model, requested_effort,
                        requested_context_policy, inferred_roles, inferred_targets, inferred_deliverables,
                        confidence, evidence_note
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(delegation_event_id) DO UPDATE SET
                        child_session_id = COALESCE(excluded.child_session_id, delegation_events.child_session_id),
                        spawn_at = COALESCE(excluded.spawn_at, delegation_events.spawn_at),
                        observed_at = COALESCE(?, delegation_events.observed_at),
                        provider_action = COALESCE(excluded.provider_action, delegation_events.provider_action),
                        prompt_hash = COALESCE(excluded.prompt_hash, delegation_events.prompt_hash),
                        requested_model = COALESCE(excluded.requested_model, delegation_events.requested_model),
                        requested_effort = COALESCE(excluded.requested_effort, delegation_events.requested_effort),
                        requested_context_policy = COALESCE(excluded.requested_context_policy, delegation_events.requested_context_policy),
                        inferred_roles = COALESCE(excluded.inferred_roles, delegation_events.inferred_roles),
                        inferred_targets = COALESCE(excluded.inferred_targets, delegation_events.inferred_targets),
                        inferred_deliverables = COALESCE(excluded.inferred_deliverables, delegation_events.inferred_deliverables),
                        confidence = excluded.confidence,
                        evidence_note = COALESCE(excluded.evidence_note, delegation_events.evidence_note)
                    """,
                    (
                        event["delegation_event_id"],
                        event["provider"],
                        event["parent_session_id"],
                        child_session_id,
                        event.get("spawn_at"),
                        event.get("observed_at") or utc_now(),
                        event.get("provider_action"),
                        event.get("prompt_hash"),
                        event.get("requested_model"),
                        event.get("requested_effort"),
                        event.get("requested_context_policy"),
                        json.dumps(event.get("inferred_roles", [])),
                        json.dumps(event.get("inferred_targets", [])),
                        json.dumps(event.get("inferred_deliverables", [])),
                        event.get("confidence", "probable"),
                        event.get("evidence_note"),
                        # An event the transcript gave no time keeps the one it
                        # was first stamped with, so a rewrite moves nothing.
                        event.get("observed_at"),
                    ),
                )
            self._bump_sessions_if_published(
                conn,
                published,
                self._published_attribution(
                    conn, sessions=session_ids, delegations=event_ids
                ),
                actor="system",
            )

    def list_sessions(self, *, limit: int | None = 20) -> list[dict[str, Any]]:
        self._require_initialized()
        with self._connect() as conn:
            query = """
                SELECT session_id, display_name, session_kind, provider, model, transcript_path, started_at, ended_at,
                       ss.snapshot_json AS staffing_snapshot,
                       brief_id, role_attribution, role_attribution_confidence,
                       current_turn_started_at, composed_bundle_hash,
                       CASE WHEN display_name IS NOT NULL
                                  OR brief_id IS NOT NULL
                                  OR role_attribution_confidence = 'certain'
                                  OR ended_at IS NOT NULL
                                  OR current_turn_started_at IS NOT NULL
                                  OR full_snapshot_served_at IS NOT NULL
                                  OR composed_bundle_hash IS NOT NULL
                                  OR last_served_revisions IS NOT NULL
                                  OR last_served_settings IS NOT NULL
                                  OR last_served_at IS NOT NULL
                                  OR last_served_instructions IS NOT NULL
                                  OR last_served_digest IS NOT NULL
                            THEN 1 ELSE 0 END AS has_boundary_state
                FROM agent_sessions
                JOIN staffing_snapshots ss ON ss.snapshot_hash = staffing_snapshot_hash
                ORDER BY started_at DESC, session_id DESC
            """
            params: tuple[int, ...] = ()
            if limit is not None:
                query += " LIMIT ?"
                params = (limit,)
            rows = conn.execute(query, params).fetchall()
            summaries: list[dict[str, Any]] = []
            for row in rows:
                changes = conn.execute(
                    """
                    SELECT operation, attribution_status, node_label_snapshot,
                           target_kind, target_label_snapshot
                    FROM change_log
                    WHERE session_id = ?
                    """,
                    (row["session_id"],),
                ).fetchall()
                created = len(
                    {
                        item["node_label_snapshot"]
                        for item in changes
                        if item["target_kind"] == "node"
                        and item["operation"] == "create"
                        and item["node_label_snapshot"]
                    }
                )
                target_counts = Counter(item["target_kind"] for item in changes if item["target_kind"])
                attribution_status = self._aggregate_attribution_status(item["attribution_status"] for item in changes)
                summaries.append(
                    {
                        "session_id": row["session_id"],
                        "display_name": row["display_name"],
                        "session_kind": row["session_kind"],
                        "provider": row["provider"],
                        "model": row["model"],
                        "transcript_path": row["transcript_path"],
                        "started_at": row["started_at"],
                        "ended_at": row["ended_at"],
                        "staffing_snapshot": json.loads(row["staffing_snapshot"]),
                        "brief_id": row["brief_id"],
                        "role_attribution": row["role_attribution"],
                        "role_attribution_confidence": row["role_attribution_confidence"],
                        "current_turn_started_at": row["current_turn_started_at"],
                        "composed_bundle_hash": row["composed_bundle_hash"],
                        "_has_boundary_state": bool(row["has_boundary_state"]),
                        "attribution_status": attribution_status,
                        "change_count": len(changes),
                        "created_count": created,
                        "target_counts": dict(sorted(target_counts.items())),
                    }
                )
        return summaries

    def list_session_delegations(self, session_id: str) -> list[dict[str, Any]]:
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT delegation_event_id, provider, parent_session_id, child_session_id, spawn_at, observed_at,
                       provider_action, prompt_hash, requested_model, requested_effort,
                       requested_context_policy, inferred_roles, inferred_targets, inferred_deliverables,
                       confidence, evidence_note
                FROM delegation_events
                WHERE parent_session_id = ?
                ORDER BY observed_at DESC, delegation_event_id DESC
                """,
                (session_id,),
            ).fetchall()
        return [
            {
                "delegation_event_id": row["delegation_event_id"],
                "provider": row["provider"],
                "parent_session_id": row["parent_session_id"],
                "child_session_id": row["child_session_id"],
                "spawn_at": row["spawn_at"],
                "observed_at": row["observed_at"],
                "provider_action": row["provider_action"],
                "prompt_hash": row["prompt_hash"],
                "requested_model": row["requested_model"],
                "requested_effort": row["requested_effort"],
                "requested_context_policy": row["requested_context_policy"],
                "inferred_roles": json.loads(row["inferred_roles"] or "[]"),
                "inferred_targets": json.loads(row["inferred_targets"] or "[]"),
                "inferred_deliverables": json.loads(row["inferred_deliverables"] or "[]"),
                "confidence": row["confidence"],
                "evidence_note": row["evidence_note"],
            }
            for row in rows
        ]

    def list_session_turns(self, session_id: str) -> list[dict[str, Any]]:
        """The session's stored turns in the order they started.

        ``turn_index`` is a turn's position in the parse that last stored it,
        and a harness's undo hands an undone turn's position to the turn that
        replaces it while the undone turn stays stored, so it only breaks
        ties, with ``turn_id`` after it.
        """
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT turn_id, turn_index, started_at, ended_at, tool_calls, openphysics_writes
                FROM turns
                WHERE session_id = ?
                ORDER BY julianday(started_at) ASC, started_at ASC,
                         turn_index ASC, turn_id ASC
                """,
                (session_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def main_session_liveness(self, session_id: str) -> dict[str, Any] | None:
        """The liveness/serve timestamps for one session row, or ``None``."""
        self._require_initialized()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT session_id, current_turn_started_at, started_at, last_served_at
                FROM agent_sessions
                WHERE session_id = ?
                """,
                (session_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def previous_main_session(
        self, *, role_set: str, exclude_session_id: str | None = None
    ) -> dict[str, Any] | None:
        """The latest other main session bound to ``role_set``, or ``None``.

        The lineage predecessor for user-context staleness: superseded rows
        keep their ``turns`` history and serve bookkeeping, so the caller can
        derive when that thread last heard from the user.
        """
        self._require_initialized()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT session_id, started_at, ended_at, last_served_at
                FROM agent_sessions
                WHERE session_kind = 'main'
                  AND role_attribution = ?
                  AND session_id != ?
                ORDER BY started_at DESC
                LIMIT 1
                """,
                (role_set, exclude_session_id or ""),
            ).fetchone()
        return dict(row) if row is not None else None

    def latest_turn_started_at(
        self, session_id: str, *, before: str | None = None
    ) -> str | None:
        """``MAX(turns.started_at)`` for one session, optionally bounded.

        ``before`` excludes the in-progress turn so the caller can reach the
        user interaction preceding it.
        """
        self._require_initialized()
        query = "SELECT MAX(started_at) AS latest FROM turns WHERE session_id = ?"
        params: tuple[Any, ...] = (session_id,)
        if before is not None:
            query += " AND started_at < ?"
            params = (session_id, before)
        with self._connect() as conn:
            row = conn.execute(query, params).fetchone()
        value = row["latest"] if row is not None else None
        return str(value) if value else None

    def backfill_session_role_attribution(
        self,
        derive_fn: Callable[[dict[str, Any]], tuple[str | None, str]],
        *,
        session_ids: Sequence[str] | None = None,
    ) -> int:
        self._require_initialized()
        updated = 0
        ids = sorted({str(value) for value in session_ids or [] if value})
        if session_ids is not None and not ids:
            return 0
        where = "WHERE role_attribution IS NULL"
        params: tuple[Any, ...] = ()
        if session_ids is not None:
            placeholders = ", ".join("?" for _ in ids)
            where += f" AND session_id IN ({placeholders})"
            params = tuple(ids)
        with self._write_transaction() as conn:
            rows = conn.execute(
                f"""
                SELECT session_id, ss.snapshot_json AS staffing_snapshot
                FROM agent_sessions
                JOIN staffing_snapshots ss ON ss.snapshot_hash = staffing_snapshot_hash
                {where}
                """,
                params,
            ).fetchall()
            for row in rows:
                try:
                    staffing = json.loads(row["staffing_snapshot"]) if row["staffing_snapshot"] else {}
                except (json.JSONDecodeError, TypeError):
                    continue
                role, confidence = derive_fn(staffing)
                if role is None:
                    continue
                conn.execute(
                    """
                    UPDATE agent_sessions
                    SET role_attribution = ?, role_attribution_confidence = ?
                    WHERE session_id = ?
                    """,
                    (role, confidence, row["session_id"]),
                )
                updated += 1
            if updated:
                self._bump_revision_in_conn(conn, "sessions", actor="system")
        return updated

    def record_session_transcript_observation(
        self,
        session_id: str,
        *,
        session_id_from_transcript: str | None = None,
        role_attribution_from_transcript: str | None = None,
        attribution_drift_diagnostic: str | None = None,
    ) -> None:
        """Persist transcript-watcher findings on `agent_sessions`.

        Only updates non-NULL arguments (COALESCE-style); the watcher
        appends evidence over time without erasing prior columns. Inserts
        a placeholder row when the session has not been seen yet so the
        watcher can still attach findings to subagent-id stems that have
        not been upserted from session metadata.
        """
        self._require_initialized()
        with self._write_transaction() as conn:
            self._ensure_session_placeholder(
                conn,
                session_id=session_id,
                provider="unknown",
                staffing_snapshot=json.dumps({}, sort_keys=True),
                started_at=utc_now(),
            )
            conn.execute(
                """
                UPDATE agent_sessions
                SET session_id_from_transcript = COALESCE(?, session_id_from_transcript),
                    role_attribution_from_transcript = COALESCE(?, role_attribution_from_transcript),
                    attribution_drift_diagnostic = COALESCE(?, attribution_drift_diagnostic)
                WHERE session_id = ?
                """,
                (
                    session_id_from_transcript,
                    role_attribution_from_transcript,
                    attribution_drift_diagnostic,
                    session_id,
                ),
            )

    def find_delegation_events_by_child(
        self, child_session_id: str
    ) -> list[str]:
        """Return delegation_event_ids whose ``child_session_id`` matches.

        Used by the transcript watcher to back-link drift
        findings (stamped subagent vs transcript-observed firing
        subagent) onto the delegation row that spawned the stamped
        child. Returns [] when no matching delegation has been recorded
        yet — the watcher is best-effort.
        """
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT delegation_event_id FROM delegation_events
                WHERE child_session_id = ?
                """,
                (child_session_id,),
            ).fetchall()
        return [row["delegation_event_id"] for row in rows]

    def record_delegation_transcript_observation(
        self,
        delegation_event_id: str,
        *,
        child_session_id_from_transcript: str | None = None,
        attribution_drift_diagnostic: str | None = None,
    ) -> None:
        """Persist transcript-watcher findings on `delegation_events`.

        Updates an existing row only; the watcher must not invent
        delegation events the adapter never observed.
        """
        self._require_initialized()
        with self._write_transaction() as conn:
            conn.execute(
                """
                UPDATE delegation_events
                SET child_session_id_from_transcript = COALESCE(?, child_session_id_from_transcript),
                    attribution_drift_diagnostic = COALESCE(?, attribution_drift_diagnostic)
                WHERE delegation_event_id = ?
                """,
                (
                    child_session_id_from_transcript,
                    attribution_drift_diagnostic,
                    delegation_event_id,
                ),
            )

    def list_unknown_kind_session_ids(self) -> list[str]:
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT session_id FROM agent_sessions WHERE session_kind = 'unknown'"
            ).fetchall()
        return [row["session_id"] for row in rows]

    def update_session_kind(self, session_id: str, session_kind: str) -> bool:
        self._require_initialized()
        with self._write_transaction() as conn:
            published = self._published_attribution(conn, sessions=[session_id])
            cursor = conn.execute(
                "UPDATE agent_sessions SET session_kind = ? WHERE session_id = ?",
                (session_kind, session_id),
            )
            self._bump_sessions_if_published(
                conn,
                published,
                self._published_attribution(conn, sessions=[session_id]),
                actor="system",
            )
            return cursor.rowcount > 0

    # --------------------------------------------------------------------- #
    # Session artifact-records (MCP tools + PostToolUse hook → report.write  #
    # artifacts list). artifact_kind ∈ {file, prenode, judgment}.            #
    # --------------------------------------------------------------------- #

    _ALLOWED_ARTIFACT_KINDS = frozenset(ARTIFACT_KIND.members)

    def record_session_artifact(
        self,
        *,
        subagent_session_id: str,
        artifact_kind: str,
        artifact_ref: str,
        recorded_at: str | None = None,
    ) -> int:
        self._require_initialized()
        if artifact_kind not in self._ALLOWED_ARTIFACT_KINDS:
            raise ValueError(
                f"artifact_kind must be one of {sorted(self._ALLOWED_ARTIFACT_KINDS)}; "
                f"got {artifact_kind!r}."
            )
        when = recorded_at or utc_now()
        with self._write_transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO session_artifact_records (
                    uid, subagent_session_id, artifact_kind, artifact_ref, recorded_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (new_uid("sar"), subagent_session_id, artifact_kind, artifact_ref, when),
            )
            return int(cursor.lastrowid)

    def list_session_artifacts(
        self, subagent_session_id: str
    ) -> list[dict[str, Any]]:
        """The recorded artifacts for this subagent, read-only.

        Each entry is ``{"record_id": <int>, "kind": <artifact_kind>,
        "ref": <artifact_ref>}``, in insertion order so reports preserve the
        temporal sequence the subagent produced them in. Deletion is a separate
        step (:meth:`delete_session_artifact_records`, keyed on the returned
        ``record_id``s) that ``comm.write_report`` runs only after the report row
        and its artifact back-links are durable — so a validation raise (or any
        pre-durability failure) leaves the records intact and a retry carries
        them.
        """
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT record_id, artifact_kind, artifact_ref
                FROM session_artifact_records
                WHERE subagent_session_id = ?
                ORDER BY record_id ASC
                """,
                (subagent_session_id,),
            ).fetchall()
        return [
            {
                "record_id": int(row["record_id"]),
                "kind": row["artifact_kind"],
                "ref": row["artifact_ref"],
            }
            for row in rows
        ]

    def file_records_at_work_on_other_briefs(
        self, *, brief_id: str | None
    ) -> list[dict[str, str]]:
        """The ``file`` records held under the sessions of the dispatches at
        work on a brief other than ``brief_id``, in the order they were made.

        A dispatch at work is a session bound to a brief (``brief_id`` set,
        ``ended_at`` unset) whose brief is not abandoned and no report answers:
        the failed-dispatch revert abandons the brief of a dispatch it declares
        dead, whose binding stays open where its end never arrived. Each entry
        is ``{"session_id": <the dispatch's session>, "ref": <the recorded
        ref>}``, the ref as the hook recorded it. Read-only: the records stay
        for their own dispatch's report. A main thread's session holds no
        brief, and the id-less slot's binding is keyed by a ``seq:`` id the
        hook records nothing under, so neither contributes an entry.
        """
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT a.subagent_session_id, a.artifact_ref
                FROM session_artifact_records a
                JOIN agent_sessions s ON s.session_id = a.subagent_session_id
                JOIN communications b ON b.id = s.brief_id
                WHERE a.artifact_kind = 'file'
                  AND s.ended_at IS NULL
                  AND s.brief_id IS NOT ?
                  AND {abandoned_lineage_exclusion('b')}
                  AND NOT EXISTS (
                      SELECT 1 FROM communications AS answer
                      WHERE answer.kind = 'report' AND answer.brief_id = s.brief_id
                  )
                ORDER BY a.record_id ASC
                """,
                (brief_id,),
            ).fetchall()
        return [
            {"session_id": row["subagent_session_id"], "ref": row["artifact_ref"]}
            for row in rows
        ]

    def delete_session_artifact_records(self, record_ids: Sequence[int]) -> int:
        """Delete exactly the artifact records named by ``record_ids``.

        The consuming half of the read/delete split: ``comm.write_report`` deletes the
        rows it read (and folded into the durable report) by id, never by
        session, so a record inserted between the read and this delete — never
        validated, never attached — survives for the next report. Returns the
        number of rows deleted.
        """
        self._require_initialized()
        ids = [int(record_id) for record_id in record_ids]
        if not ids:
            return 0
        placeholders = ",".join("?" * len(ids))
        with self._write_transaction() as conn:
            cursor = conn.execute(
                f"DELETE FROM session_artifact_records WHERE record_id IN ({placeholders})",
                ids,
            )
            return cursor.rowcount

    # --- shared-material install ------------------------------------------

    def apply_shared_attribution_sessions(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Write one `agent_sessions` row per `attribution_session` unit.

        `session_id` is a portable identity, so the write is an upsert and only
        published columns move — the transcript path, the serving cursors and the
        liveness columns are this machine's own.

        A session's roster does not travel: `staffing_snapshot_hash` is a snapshot
        value, so the row is written with its published hash, and where this
        workspace holds no `staffing_snapshots` row for that hash the write
        inserts the placeholder under it. A roster this workspace records later
        under that hash replaces the placeholder (sharing.md §"Bulk helpers and
        their order").

        The brief the session was serving is a nullable reference: one this
        workspace does not hold leaves the column empty rather than reaching
        SQLite as a constraint failure.
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            for row in rows:
                brief_id = row.get("brief_id")
                if not self._shared_communication_exists(conn, brief_id):
                    brief_id = None
                conn.execute(
                    """
                    INSERT INTO agent_sessions (
                        session_id, display_name, session_kind, brief_id,
                        staffing_snapshot_hash, role_attribution,
                        role_attribution_confidence, provider, model, started_at,
                        ended_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(session_id) DO UPDATE SET
                        display_name = excluded.display_name,
                        session_kind = excluded.session_kind,
                        brief_id = excluded.brief_id,
                        staffing_snapshot_hash = excluded.staffing_snapshot_hash,
                        role_attribution = excluded.role_attribution,
                        role_attribution_confidence = excluded.role_attribution_confidence,
                        provider = excluded.provider,
                        model = excluded.model,
                        started_at = excluded.started_at,
                        ended_at = excluded.ended_at
                    """,
                    (
                        str(row["session_id"]),
                        row.get("display_name"),
                        row.get("session_kind"),
                        brief_id,
                        self._shared_staffing_snapshot_hash(
                            conn, row.get("staffing_snapshot_hash")
                        ),
                        row.get("role_attribution"),
                        row.get("role_attribution_confidence"),
                        row.get("provider"),
                        row.get("model"),
                        row.get("started_at"),
                        row.get("ended_at"),
                    ),
                )
            self._bump_revision_in_conn(conn, "sessions", actor="system")

    def delete_shared_attribution_sessions(self, session_ids: Sequence[str]) -> None:
        """Delete the `agent_sessions` rows a sharing install's result drops.

        The change-log rows naming a session keep their history with the
        reference cleared. A session this machine still holds turns or
        delegations for is local runtime state the plan does not decide, so its
        deletion is refused naming it (sharing.md §"Bulk helpers and their
        order").
        """
        ids = sorted({str(session_id) for session_id in session_ids})
        if not ids:
            return
        with self._write_transaction() as conn:
            for session_id in ids:
                try:
                    conn.execute(
                        "DELETE FROM agent_sessions WHERE session_id = ?", (session_id,)
                    )
                except sqlite3.IntegrityError as exc:
                    raise ValidationError(
                        f"attribution_session {session_id} still has local turns or "
                        "delegations, so a sharing install cannot delete it."
                    ) from exc
            self._bump_revision_in_conn(conn, "sessions", actor="system")

    def delete_shared_attribution_delegations(
        self, delegation_event_ids: Sequence[str]
    ) -> None:
        """Delete the `delegation_events` rows a sharing install's result drops."""
        ids = sorted({str(event_id) for event_id in delegation_event_ids})
        if not ids:
            return
        with self._write_transaction() as conn:
            conn.executemany(
                "DELETE FROM delegation_events WHERE delegation_event_id = ?",
                [(event_id,) for event_id in ids],
            )
            self._bump_revision_in_conn(conn, "sessions", actor="system")

    def main_sessions_in_turn(self) -> list[str]:
        """The main sessions whose turn is running, by `session_id`.

        A Pull or Move Base preview names them among the agents running while
        the operation is performed (sharing.md §"Running agents").
        """
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT session_id FROM agent_sessions "
                "WHERE session_kind = 'main' AND current_turn_started_at IS NOT NULL "
                "ORDER BY session_id"
            ).fetchall()
        return [str(row["session_id"]) for row in rows]

    def apply_shared_attribution_delegations(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Write one `delegation_events` row per `attribution_delegation` unit.

        `delegation_event_id` is a portable identity, so the write is an upsert.
        Both session references are portable identities already, and the sessions
        they name land a step earlier; both are nullable, so an endpoint this
        workspace does not hold leaves its column empty and the event keeps what
        it inferred. The transcript-drift pair is local and no field carries it
        (sharing.md §"Bulk helpers and their order").
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            for row in rows:
                parent_session_id = row.get("parent_session_id")
                if not self._shared_session_exists(conn, parent_session_id):
                    parent_session_id = None
                child_session_id = row.get("child_session_id")
                if not self._shared_session_exists(conn, child_session_id):
                    child_session_id = None
                conn.execute(
                    """
                    INSERT INTO delegation_events (
                        delegation_event_id, provider, parent_session_id,
                        child_session_id, spawn_at, observed_at, provider_action,
                        prompt_hash, requested_model, requested_effort,
                        requested_context_policy, inferred_roles, inferred_targets,
                        inferred_deliverables, confidence, evidence_note
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(delegation_event_id) DO UPDATE SET
                        provider = excluded.provider,
                        parent_session_id = excluded.parent_session_id,
                        child_session_id = excluded.child_session_id,
                        spawn_at = excluded.spawn_at,
                        observed_at = excluded.observed_at,
                        provider_action = excluded.provider_action,
                        prompt_hash = excluded.prompt_hash,
                        requested_model = excluded.requested_model,
                        requested_effort = excluded.requested_effort,
                        requested_context_policy = excluded.requested_context_policy,
                        inferred_roles = excluded.inferred_roles,
                        inferred_targets = excluded.inferred_targets,
                        inferred_deliverables = excluded.inferred_deliverables,
                        confidence = excluded.confidence,
                        evidence_note = excluded.evidence_note
                    """,
                    (
                        str(row["delegation_event_id"]),
                        row.get("provider"),
                        parent_session_id,
                        child_session_id,
                        row.get("spawn_at"),
                        row.get("observed_at"),
                        row.get("provider_action"),
                        row.get("prompt_hash"),
                        row.get("requested_model"),
                        row.get("requested_effort"),
                        row.get("requested_context_policy"),
                        _shared_inferred_list(row.get("inferred_roles")),
                        _shared_inferred_list(row.get("inferred_targets")),
                        _shared_inferred_list(row.get("inferred_deliverables")),
                        row.get("confidence"),
                        row.get("evidence_note"),
                    ),
                )

    def _shared_staffing_snapshot_hash(
        self, conn: sqlite3.Connection, published: Any
    ) -> str:
        """The published hash an imported session carries, with a row behind it.

        The roster row for that hash where this workspace holds one, and
        otherwise the placeholder under it — inserted here if it is not yet
        present.
        """
        snapshot_hash = str(published)
        conn.execute(
            "INSERT OR IGNORE INTO staffing_snapshots ("
            "snapshot_hash, snapshot_json, first_recorded_at) VALUES (?, ?, ?)",
            (snapshot_hash, SHARED_STAFFING_PLACEHOLDER_JSON, utc_now()),
        )
        return snapshot_hash


    @staticmethod
    def _shared_session_exists(conn: sqlite3.Connection, session_id: Any) -> bool:
        """Whether a published session reference names a row that is here."""
        if session_id is None:
            return False
        return (
            conn.execute(
                "SELECT 1 FROM agent_sessions WHERE session_id = ? LIMIT 1",
                (str(session_id),),
            ).fetchone()
            is not None
        )


#: The `snapshot_json` of a `staffing_snapshots` row an imported session's
#: published hash names when this workspace does not hold that roster.
SHARED_STAFFING_PLACEHOLDER_JSON = '{"unavailable": true}'


def _shared_inferred_list(value: Any) -> str | None:
    """An inferred-attribution field as its column text; a null stays null."""
    if value is None:
        return None
    return json.dumps(list(value))
