"""Table owner for the per-origin sharing bookkeeping and the install marker.

Owns `sharing_origins`, `sharing_drafts`, `sharing_pending_sources`,
`sharing_source_units`, `sharing_identity_events`,
`sharing_publish_attempts`, and `sharing_install_state`, and the two tables a
checkpoint's database holds its files and directory members in,
`checkpoint_files` and `checkpoint_directory_members`, empty in a project
database (§"The database"). Every method takes and
returns plain row mappings; `sharing/bookkeeping.py` is the library surface that
turns them into the contract's dataclasses, and it owns the scope vocabulary and
the audience ceiling. This module stores the keys it is given, sorted and
deduplicated, and enforces only what the tables themselves mean.

Every origin writer bumps the `sharing_origins` revision and every write to a
draft, its pending sources, their boundary rows or their identity events bumps
`sharing_draft`, in the write's own transaction, so the daemon's SSE events
follow whichever process or operation wrote them.

The `sharing_install_state` methods open outside the connection guard in
`_internal.py` and enforce `holder_token` themselves, so recovery can take over
a marker an earlier process left behind. The read-boundary sampler also opens
outside that guard: it reports the marker together with the draft revision so
sharing reads can detect installs crossing their rows and files.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from ..common import utc_now
from ..errors import (
    ConflictError,
    NotFoundError,
    PublicationInProgressError,
    ValidationError,
)
from ._internal import INSTALL_MARKER_ID, new_uid


#: A publish attempt's states, in the order Push moves through them. `previewed`
#: is never resumed and `abandoned` is terminal.
PUBLISH_STATES: tuple[str, ...] = (
    "previewed",
    "prepared",
    "objects_written",
    "published",
    "recorded",
    "abandoned",
)

#: A confirmed Push that is not yet recorded. While an origin has an attempt in
#: one of these states, its draft is fenced.
IN_FLIGHT_PUBLISH_STATES: tuple[str, ...] = (
    "prepared",
    "objects_written",
    "published",
)

#: The `project_state_revisions` keys this owner bumps.
ORIGINS_REVISION = "sharing_origins"
CHECKPOINTS_REVISION = "sharing_checkpoints"
DRAFT_REVISION = "sharing_draft"

#: The install phases, in order. The transaction that moves the marker to
#: `finishing` is the durable decision.
INSTALL_PHASES: tuple[str, ...] = ("staging", "committing", "finishing")

#: Which operation may hold the marker.
INSTALL_OPERATIONS: tuple[str, ...] = ("pull", "move_base", "restore")

_IDENTITY_EVENT_INSERT = """
    INSERT INTO sharing_identity_events (
        event_id, pending_source_id, unit_family, unit_id, kind,
        member_family, source_ref, local_ref, decision, decided_at
    )
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_PENDING_KINDS: tuple[str, ...] = ("full", "units")
_DISPOSITIONS: tuple[str, ...] = ("retained", "rejected")
_IDENTITY_EVENT_KINDS: tuple[str, ...] = ("substitution", "removal")
_REMOVAL_DECISIONS: tuple[str, ...] = ("kept_flagged", "deleted")


def _scope_json(scope: Sequence[str] | None) -> str:
    """Encode a scope selection as the sorted, deduplicated JSON array stored.

    A manifest sorts `scope` by key, so the stored form is sorted too and one
    selection has one encoding wherever it is compared.
    """
    if not scope:
        return "[]"
    if isinstance(scope, str):
        scope = [scope]
    keys = sorted({str(key).strip() for key in scope if str(key).strip()})
    return json.dumps(keys, separators=(",", ":"))


def checkpoint_file_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """A checkpoint database's `checkpoint_files` rows, on ``conn``, in key
    order: each ``{family, anchor, path, object_hash}``."""
    return [
        {"family": family, "anchor": anchor, "path": path, "object_hash": object_hash}
        for family, anchor, path, object_hash in conn.execute(
            "SELECT family, anchor, path, object_hash FROM checkpoint_files "
            "ORDER BY family, anchor, path"
        )
    ]


def checkpoint_member_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """A checkpoint database's `checkpoint_directory_members` rows, on
    ``conn``, in key order: each ``{family, unit_id, path, object_hash}``, the
    root's own row at the empty path first."""
    return [
        {"family": family, "unit_id": unit_id, "path": path, "object_hash": object_hash}
        for family, unit_id, path, object_hash in conn.execute(
            "SELECT family, unit_id, path, object_hash "
            "FROM checkpoint_directory_members ORDER BY family, unit_id, path"
        )
    ]


def stored_scope_keys(value: str | None) -> tuple[str, ...]:
    """Decode a stored scope array, sorted and deduplicated.

    The one decoder of the `scope_json` and `base_scope_json` columns, for this
    owner and for the library reading its rows. A malformed value reads as
    empty.
    """
    if not value:
        return ()
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return ()
    if not isinstance(parsed, list):
        return ()
    return tuple(sorted({str(key) for key in parsed if str(key).strip()}))


class _SharingMixin:
    """Reads and writes for the sharing bookkeeping tables."""

    # --- sharing_origins --------------------------------------------------

    def attach_sharing_origin(
        self,
        origin_id: str,
        *,
        label: str,
        audience: str,
        format_version: int,
        folder_path: str | None = None,
    ) -> dict[str, Any]:
        """Record an attached origin, binding its folder on this machine.

        Attaching an origin this workspace already holds a row for binds the
        folder and refreshes the identity the origin file carries, leaving
        `attached_at` — and the draft — as they stand.
        """
        self._require_initialized()
        origin_id = self._require_text("origin_id", origin_id)
        label = self._require_text("label", label)
        if audience not in ("personal", "collaborators"):
            raise ValidationError(
                "audience must be 'personal' or 'collaborators'."
            )
        now = utc_now()
        with self._write_transaction() as conn:
            conn.execute(
                """
                INSERT INTO sharing_origins (
                    origin_id, label, audience, format_version, folder_path,
                    attached_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(origin_id) DO UPDATE SET
                    label = excluded.label,
                    audience = excluded.audience,
                    format_version = excluded.format_version,
                    folder_path = excluded.folder_path
                """,
                (
                    origin_id,
                    label,
                    audience,
                    int(format_version),
                    folder_path,
                    now,
                ),
            )
            self._bump_revision_in_conn(conn, ORIGINS_REVISION)
            return self._sharing_origin_row(conn, origin_id)

    def detach_sharing_origin(self, origin_id: str) -> list[dict[str, Any]]:
        """Drop an origin, its draft, its pending sources and all its attempts.

        Whatever state an attempt is in, it goes: detaching is the way out for
        an origin whose folder is gone for good, where an `objects_written`
        attempt can be neither finished nor abandoned. The attempts dropped in
        `published` are returned: each one's checkpoint stays in the origin
        while the record of publishing it goes.
        """
        self._require_initialized()
        with self._write_transaction(expected=(NotFoundError,)) as conn:
            self._sharing_origin_row(conn, origin_id)
            published = [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM sharing_publish_attempts "
                    "WHERE origin_id = ? AND state = 'published' "
                    "ORDER BY started_at, attempt_id",
                    (origin_id,),
                ).fetchall()
            ]
            conn.execute(
                "DELETE FROM sharing_origins WHERE origin_id = ?", (origin_id,)
            )
            self._bump_revision_in_conn(conn, ORIGINS_REVISION)
            self._bump_revision_in_conn(conn, DRAFT_REVISION)
        return published

    def list_sharing_origins(
        self, *, conn: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        """Every attached origin, by label then id; on ``conn``'s snapshot when handed one."""
        self._require_initialized()
        with self._reading(conn) as reading:
            return [
                dict(row)
                for row in reading.execute(
                    "SELECT * FROM sharing_origins ORDER BY label, origin_id"
                ).fetchall()
            ]

    def get_sharing_origin(
        self, origin_id: str, *, conn: sqlite3.Connection | None = None
    ) -> dict[str, Any] | None:
        self._require_initialized()
        with self._reading(conn) as reading:
            row = reading.execute(
                "SELECT * FROM sharing_origins WHERE origin_id = ?", (origin_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def bind_sharing_origin_folder(
        self, origin_id: str, folder_path: str | None
    ) -> None:
        """Bind, rebind, or clear an origin's machine-local folder."""
        self._require_initialized()
        with self._write_transaction(expected=(NotFoundError,)) as conn:
            cursor = conn.execute(
                "UPDATE sharing_origins SET folder_path = ? WHERE origin_id = ?",
                (folder_path, origin_id),
            )
            if not cursor.rowcount:
                raise NotFoundError(f"Sharing origin not found: {origin_id}")
            self._bump_revision_in_conn(conn, ORIGINS_REVISION)

    def note_sharing_discovery(
        self,
        origin_id: str,
        *,
        seen_at: str | None = None,
        checkpoints: bool = False,
        availability: bool = False,
    ) -> None:
        """Record what one discovery pass observed of one origin, in one write.

        `seen_at` stamps `last_seen_at`. `checkpoints` is a pass that
        classified the origin's checkpoints differently from its previous one,
        or found a checkpoint's note file changed since it, and bumps
        `sharing_checkpoints`; `availability` is a change in whether the
        origin's bound folder holds it, and bumps `sharing_origins`.
        """
        self._require_initialized()
        if seen_at is None and not (checkpoints or availability):
            return
        with self._write_transaction(expected=(NotFoundError,)) as conn:
            self._sharing_origin_row(conn, origin_id)
            if seen_at is not None:
                conn.execute(
                    "UPDATE sharing_origins SET last_seen_at = ? WHERE origin_id = ?",
                    (seen_at, origin_id),
                )
            if checkpoints:
                self._bump_revision_in_conn(conn, CHECKPOINTS_REVISION)
            if availability:
                self._bump_revision_in_conn(conn, ORIGINS_REVISION)

    def _sharing_origin_row(
        self, conn: sqlite3.Connection, origin_id: str
    ) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM sharing_origins WHERE origin_id = ?", (origin_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Sharing origin not found: {origin_id}")
        return dict(row)

    # --- sharing_drafts ---------------------------------------------------

    def ensure_sharing_draft(
        self, origin_id: str, *, scope: Sequence[str] | None = None
    ) -> dict[str, Any]:
        """Create the origin's draft row if it has none, and return it.

        A newly created draft has a null base and the `scope` seeded from the
        audience's default. An existing draft is returned as it stands, so an
        origin whose folder comes back keeps its base, its scope and its
        pending sources.
        """
        self._require_initialized()
        now = utc_now()
        with self._write_transaction(expected=(NotFoundError,)) as conn:
            existing = conn.execute(
                "SELECT * FROM sharing_drafts WHERE origin_id = ?", (origin_id,)
            ).fetchone()
            if existing is not None:
                return dict(existing)
            if conn.execute(
                "SELECT 1 FROM sharing_origins WHERE origin_id = ?", (origin_id,)
            ).fetchone() is None:
                raise NotFoundError(f"Sharing origin not found: {origin_id}")
            conn.execute(
                """
                INSERT INTO sharing_drafts (
                    origin_id, base_checkpoint, base_adopted_at,
                    base_scope_json, scope_json, updated_at
                )
                VALUES (?, NULL, NULL, '[]', ?, ?)
                """,
                (origin_id, _scope_json(scope), now),
            )
            self._bump_revision_in_conn(conn, DRAFT_REVISION)
            return dict(
                conn.execute(
                    "SELECT * FROM sharing_drafts WHERE origin_id = ?",
                    (origin_id,),
                ).fetchone()
            )

    def get_sharing_draft(
        self, origin_id: str, *, conn: sqlite3.Connection | None = None
    ) -> dict[str, Any] | None:
        self._require_initialized()
        with self._reading(conn) as reading:
            row = reading.execute(
                "SELECT * FROM sharing_drafts WHERE origin_id = ?", (origin_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def list_sharing_drafts(self) -> list[dict[str, Any]]:
        self._require_initialized()
        with self._connect() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM sharing_drafts ORDER BY origin_id"
                ).fetchall()
            ]

    def set_sharing_draft_base(
        self,
        origin_id: str,
        checkpoint_id: str | None,
        *,
        base_scope: Sequence[str] | None = None,
    ) -> None:
        """Adopt a checkpoint as the draft's base, under the scope named.

        The base is the point Move Base adopted or Push created. Its scope is
        what a later provenance entry for it is built from.
        """
        self._require_initialized()
        now = utc_now()
        with self._write_transaction(expected=(NotFoundError,)) as conn:
            cursor = conn.execute(
                """
                UPDATE sharing_drafts
                   SET base_checkpoint = ?,
                       base_adopted_at = ?,
                       base_scope_json = ?,
                       updated_at = ?
                 WHERE origin_id = ?
                """,
                (
                    checkpoint_id,
                    now if checkpoint_id else None,
                    _scope_json(base_scope),
                    now,
                    origin_id,
                ),
            )
            if not cursor.rowcount:
                raise NotFoundError(f"Sharing draft not found: {origin_id}")
            self._bump_revision_in_conn(conn, DRAFT_REVISION)

    def set_sharing_draft_scope(
        self, origin_id: str, scope: Sequence[str] | None
    ) -> None:
        """Select the scope keys the next Push to this origin carries."""
        self._require_initialized()
        with self._write_transaction(expected=(NotFoundError,)) as conn:
            cursor = conn.execute(
                "UPDATE sharing_drafts SET scope_json = ?, updated_at = ? "
                "WHERE origin_id = ?",
                (_scope_json(scope), utc_now(), origin_id),
            )
            if not cursor.rowcount:
                raise NotFoundError(f"Sharing draft not found: {origin_id}")
            self._bump_revision_in_conn(conn, DRAFT_REVISION)

    # --- sharing_pending_sources and their boundaries ---------------------

    def upsert_sharing_pending_source(
        self,
        origin_id: str,
        *,
        source_checkpoint: str,
        kind: str,
        scope: Sequence[str] | None = None,
        revisit: bool = False,
        considered_at: str | None = None,
        consideration_seq: int | None = None,
        research_published: bool = False,
    ) -> dict[str, Any]:
        """Record a considered source, or merge into the row it already has.

        `UNIQUE(origin_id, source_checkpoint)` makes a second consideration of
        one source an upsert: `units` promotes to `full` and `full` stays
        `full`, the scopes union, `revisit` is 1 once either consideration was
        a Revisit, and `considered_at` is the later timestamp.
        `consideration_seq` orders the origin's considerations: a consideration
        or re-consideration takes one more than the largest its origin's rows
        hold, and a restore passes the value `restore_drafts` numbered after
        the draft's own rows, which is written as given.
        `research_published` is written as given: a consideration leaves the
        source's research state unpublished again, and a restore carries the
        value its snapshot recorded.
        """
        self._require_initialized()
        source_checkpoint = self._require_text(
            "source_checkpoint", source_checkpoint
        )
        if kind not in _PENDING_KINDS:
            raise ValidationError("kind must be 'full' or 'units'.")
        when = considered_at or utc_now()
        with self._write_transaction(expected=(NotFoundError,)) as conn:
            if conn.execute(
                "SELECT 1 FROM sharing_origins WHERE origin_id = ?", (origin_id,)
            ).fetchone() is None:
                raise NotFoundError(f"Sharing origin not found: {origin_id}")
            existing = conn.execute(
                "SELECT * FROM sharing_pending_sources "
                "WHERE origin_id = ? AND source_checkpoint = ?",
                (origin_id, source_checkpoint),
            ).fetchone()
            if consideration_seq is None:
                consideration_seq = 1 + int(
                    conn.execute(
                        "SELECT COALESCE(MAX(consideration_seq), 0) "
                        "FROM sharing_pending_sources WHERE origin_id = ?",
                        (origin_id,),
                    ).fetchone()[0]
                )
            if existing is None:
                pending_source_id = new_uid("psrc")
                conn.execute(
                    """
                    INSERT INTO sharing_pending_sources (
                        pending_source_id, origin_id, source_checkpoint, kind,
                        scope_json, revisit, considered_at, consideration_seq,
                        research_published
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pending_source_id,
                        origin_id,
                        source_checkpoint,
                        kind,
                        _scope_json(scope),
                        1 if revisit else 0,
                        when,
                        int(consideration_seq),
                        1 if research_published else 0,
                    ),
                )
            else:
                pending_source_id = existing["pending_source_id"]
                merged_kind = (
                    "full"
                    if "full" in (existing["kind"], kind)
                    else "units"
                )
                merged_scope = set(stored_scope_keys(existing["scope_json"]))
                merged_scope.update(stored_scope_keys(_scope_json(scope)))
                conn.execute(
                    """
                    UPDATE sharing_pending_sources
                       SET kind = ?, scope_json = ?, revisit = ?,
                           considered_at = ?, consideration_seq = ?,
                           research_published = ?
                     WHERE pending_source_id = ?
                    """,
                    (
                        merged_kind,
                        _scope_json(sorted(merged_scope)),
                        1 if (revisit or existing["revisit"]) else 0,
                        max(str(existing["considered_at"]), when),
                        int(consideration_seq),
                        1 if research_published else 0,
                        pending_source_id,
                    ),
                )
            self._bump_revision_in_conn(conn, DRAFT_REVISION)
            return dict(
                conn.execute(
                    "SELECT * FROM sharing_pending_sources "
                    "WHERE pending_source_id = ?",
                    (pending_source_id,),
                ).fetchone()
            )

    def list_sharing_pending_sources(
        self, origin_id: str, *, conn: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        """The origin's pending sources, by source checkpoint."""
        self._require_initialized()
        with self._reading(conn) as reading:
            return [
                dict(row)
                for row in reading.execute(
                    "SELECT * FROM sharing_pending_sources WHERE origin_id = ? "
                    "ORDER BY source_checkpoint",
                    (origin_id,),
                ).fetchall()
            ]

    def delete_sharing_pending_sources(
        self, origin_id: str, pending_source_ids: Sequence[str]
    ) -> None:
        """Delete consumed pending rows with their units and identity events."""
        self._require_initialized()
        ids = [str(value) for value in pending_source_ids if str(value).strip()]
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        with self._write_transaction() as conn:
            conn.execute(
                "DELETE FROM sharing_pending_sources WHERE origin_id = ? "
                f"AND pending_source_id IN ({placeholders})",
                (origin_id, *ids),
            )
            self._bump_revision_in_conn(conn, DRAFT_REVISION)

    def merge_sharing_source_units(
        self, pending_source_id: str, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Merge boundary rows on `(family, unit_id)`, the newer one winning.

        Each row carries `family`, `unit_id`, `disposition`, and optionally
        `decided_at`.
        """
        self._require_initialized()
        prepared: list[tuple[str, str, str, str, str]] = []
        for row in rows:
            family = self._require_text("family", str(row["family"]))
            unit_id = self._require_text("unit_id", str(row["unit_id"]))
            disposition = str(row["disposition"])
            if disposition not in _DISPOSITIONS:
                raise ValidationError(
                    "disposition must be 'retained' or 'rejected'."
                )
            prepared.append(
                (
                    pending_source_id,
                    family,
                    unit_id,
                    disposition,
                    str(row.get("decided_at") or utc_now()),
                )
            )
        if not prepared:
            return
        with self._write_transaction(
            expected=(NotFoundError, ValidationError)
        ) as conn:
            self._require_sharing_pending_source(conn, pending_source_id)
            try:
                conn.executemany(
                    """
                    INSERT INTO sharing_source_units (
                        pending_source_id, family, unit_id, disposition,
                        decided_at
                    )
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(pending_source_id, family, unit_id) DO UPDATE SET
                        disposition = excluded.disposition,
                        decided_at = excluded.decided_at
                    """,
                    prepared,
                )
            except sqlite3.IntegrityError as exc:
                # The column's only CHECK is the contribution-unit family set,
                # and the disposition is validated above.
                raise ValidationError(
                    "a boundary row names a family that is not a contribution "
                    f"unit: {sorted({row[1] for row in prepared})}"
                ) from exc
            self._bump_revision_in_conn(conn, DRAFT_REVISION)

    def list_sharing_source_units(
        self, pending_source_id: str, *, conn: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        """A pending source's boundary rows, by family then unit id."""
        self._require_initialized()
        with self._reading(conn) as reading:
            return [
                dict(row)
                for row in reading.execute(
                    "SELECT * FROM sharing_source_units "
                    "WHERE pending_source_id = ? ORDER BY family, unit_id",
                    (pending_source_id,),
                ).fetchall()
            ]

    def set_sharing_pending_source_scope(
        self,
        pending_source_id: str,
        scope: Sequence[str] | None,
        *,
        research_published: bool,
    ) -> None:
        """Narrow a pending source's considered scope to the keys given.

        Push's consumption uses this: a source considered under a wider scope
        than the one published keeps the keys that remain unpublished, and a
        later Push that includes them publishes that bookkeeping. The Push that
        narrows a row has published the source's research state, which
        `research_published` records.
        """
        self._require_initialized()
        with self._write_transaction(expected=(NotFoundError,)) as conn:
            cursor = conn.execute(
                "UPDATE sharing_pending_sources SET scope_json = ?, "
                "research_published = ? WHERE pending_source_id = ?",
                (
                    _scope_json(scope),
                    1 if research_published else 0,
                    pending_source_id,
                ),
            )
            if not cursor.rowcount:
                raise NotFoundError(
                    f"Sharing pending source not found: {pending_source_id}"
                )
            self._bump_revision_in_conn(conn, DRAFT_REVISION)

    def delete_sharing_source_units(
        self, pending_source_id: str, unit_refs: Sequence[Mapping[str, Any]]
    ) -> None:
        """Drop the named boundary rows, with the identity events inside them.

        Push's scope-bounded consumption uses this: a source considered under a
        wider scope keeps the rows whose families the published scope does not
        carry and loses the rest.
        """
        self._require_initialized()
        pairs = [self._sharing_unit_ref(ref, "family") for ref in unit_refs]
        if not pairs:
            return
        with self._write_transaction() as conn:
            conn.executemany(
                "DELETE FROM sharing_source_units WHERE pending_source_id = ? "
                "AND family = ? AND unit_id = ?",
                [(pending_source_id, family, unit_id) for family, unit_id in pairs],
            )
            conn.executemany(
                "DELETE FROM sharing_identity_events WHERE pending_source_id = ? "
                "AND unit_family = ? AND unit_id = ?",
                [(pending_source_id, family, unit_id) for family, unit_id in pairs],
            )
            self._bump_revision_in_conn(conn, DRAFT_REVISION)

    def replace_sharing_identity_events(
        self,
        pending_source_id: str,
        unit_refs: Sequence[Mapping[str, Any]],
        rows: Sequence[Mapping[str, Any]],
    ) -> None:
        """Replace the identity events of the units named, leaving the rest.

        A restored draft's write: the events of a unit it names are the ones
        the restored checkpoint recorded, replaced wholesale, and a unit it
        does not name keeps the events it had. Each row carries `unit_family`,
        `unit_id`, `kind`, `member_family`, `source_ref`, and — a substitution —
        `local_ref`, or — a removal — `decision`.
        """
        self._require_initialized()
        pairs = [self._sharing_unit_ref(ref, "unit_family") for ref in unit_refs]
        prepared = self._prepared_identity_events(
            pending_source_id, rows, known=set(pairs)
        )
        if not pairs and not prepared:
            return
        with self._write_transaction(expected=(NotFoundError,)) as conn:
            self._require_sharing_pending_source(conn, pending_source_id)
            conn.executemany(
                "DELETE FROM sharing_identity_events "
                "WHERE pending_source_id = ? AND unit_family = ? AND unit_id = ?",
                [(pending_source_id, family, unit_id) for family, unit_id in pairs],
            )
            if prepared:
                conn.executemany(_IDENTITY_EVENT_INSERT, prepared)
            self._bump_revision_in_conn(conn, DRAFT_REVISION)

    def merge_sharing_identity_events(
        self, pending_source_id: str, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Merge identity events per member, keeping the events not named.

        A re-consideration of the source, and the rewrite a Move Base makes over
        a carried unit's boundary: an event already recorded stays unless this
        write names a different one for the same member. Members are
        `(unit_family, unit_id, member_family, source_ref)`.
        """
        self._require_initialized()
        prepared = self._prepared_identity_events(pending_source_id, rows)
        if not prepared:
            return
        with self._write_transaction(expected=(NotFoundError,)) as conn:
            self._require_sharing_pending_source(conn, pending_source_id)
            conn.executemany(
                "DELETE FROM sharing_identity_events WHERE pending_source_id = ? "
                "AND unit_family = ? AND unit_id = ? AND member_family = ? "
                "AND source_ref = ?",
                [
                    (pending_source_id, unit_family, unit_id, member_family,
                     source_ref)
                    for (
                        _event_id, _pending_source_id, unit_family, unit_id,
                        _kind, member_family, source_ref, _local_ref,
                        _decision, _decided_at,
                    ) in prepared
                ],
            )
            conn.executemany(_IDENTITY_EVENT_INSERT, prepared)
            self._bump_revision_in_conn(conn, DRAFT_REVISION)

    def _prepared_identity_events(
        self,
        pending_source_id: str,
        rows: Sequence[Mapping[str, Any]],
        *,
        known: set[tuple[str, str]] | None = None,
    ) -> list[tuple[Any, ...]]:
        """Validate identity-event rows into insert tuples.

        `known`, when given, is the set of units the caller declared it is
        writing for; an event outside it would land without its unit's other
        events being cleared.
        """
        prepared: list[tuple[Any, ...]] = []
        for row in rows:
            unit_family = self._require_text(
                "unit_family", str(row.get("unit_family") or row.get("family", ""))
            )
            unit_id = self._require_text("unit_id", str(row["unit_id"]))
            if known is not None and (unit_family, unit_id) not in known:
                raise ValidationError(
                    "replace_sharing_identity_events was given an event for "
                    f"{unit_family} {unit_id}, which its unit_refs do not name."
                )
            kind = str(row["kind"])
            if kind not in _IDENTITY_EVENT_KINDS:
                raise ValidationError(
                    "identity event kind must be 'substitution' or 'removal'."
                )
            member_family = self._require_text(
                "member_family", str(row["member_family"])
            )
            source_ref = self._require_text("source_ref", str(row["source_ref"]))
            local_ref = row.get("local_ref")
            decision = row.get("decision")
            if kind == "substitution":
                if not local_ref:
                    raise ValidationError(
                        "a substitution carries the local_ref the retained "
                        "alternative received."
                    )
                if decision is not None:
                    raise ValidationError("only a removal carries a decision.")
            else:
                if local_ref is not None:
                    raise ValidationError("a removal carries no local_ref.")
                if decision not in _REMOVAL_DECISIONS:
                    raise ValidationError(
                        "a removal's decision must be 'kept_flagged' or "
                        "'deleted'."
                    )
            prepared.append(
                (
                    new_uid("sev"),
                    pending_source_id,
                    unit_family,
                    unit_id,
                    kind,
                    member_family,
                    source_ref,
                    str(local_ref) if local_ref else None,
                    str(decision) if decision else None,
                    str(row.get("decided_at") or utc_now()),
                )
            )
        return prepared

    def list_sharing_identity_events(
        self, pending_source_id: str, *, conn: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        """A pending source's identity events, in a stable order."""
        self._require_initialized()
        with self._reading(conn) as reading:
            return [
                dict(row)
                for row in reading.execute(
                    "SELECT * FROM sharing_identity_events "
                    "WHERE pending_source_id = ? "
                    "ORDER BY unit_family, unit_id, kind, member_family, "
                    "source_ref",
                    (pending_source_id,),
                ).fetchall()
            ]

    def _require_sharing_pending_source(
        self, conn: sqlite3.Connection, pending_source_id: str
    ) -> None:
        if conn.execute(
            "SELECT 1 FROM sharing_pending_sources WHERE pending_source_id = ?",
            (pending_source_id,),
        ).fetchone() is None:
            raise NotFoundError(
                f"Sharing pending source not found: {pending_source_id}"
            )

    def _sharing_unit_ref(
        self, ref: Mapping[str, Any], family_key: str
    ) -> tuple[str, str]:
        family = str(ref.get(family_key) or ref.get("family") or "").strip()
        unit_id = str(ref.get("unit_id") or "").strip()
        if not family or not unit_id:
            raise ValidationError(
                f"a unit reference carries {family_key} and unit_id."
            )
        return family, unit_id

    # --- a checkpoint database's files and directory members ---------------

    def write_checkpoint_files(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Write a checkpoint database's file rows: ``{family, anchor, path,
        object_hash}`` each, the anchor as its canonical JSON. The sender's build
        of the database writes them, inside its own write transaction."""
        self._require_initialized()
        with self._write_transaction() as conn:
            conn.executemany(
                "INSERT INTO checkpoint_files (family, anchor, path, object_hash) "
                "VALUES (?, ?, ?, ?)",
                [
                    (row["family"], row["anchor"], row["path"], row["object_hash"])
                    for row in rows
                ],
            )

    def write_checkpoint_directory_members(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Write a checkpoint database's directory rows: ``{family, unit_id,
        path, object_hash}`` each, a unit's root at the empty path."""
        self._require_initialized()
        with self._write_transaction() as conn:
            conn.executemany(
                "INSERT INTO checkpoint_directory_members "
                "(family, unit_id, path, object_hash) VALUES (?, ?, ?, ?)",
                [
                    (row["family"], row["unit_id"], row["path"], row["object_hash"])
                    for row in rows
                ],
            )

    def list_checkpoint_files(
        self, *, conn: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        """The database's file rows, as `checkpoint_file_rows` reads them."""
        self._require_initialized()
        with self._reading(conn) as reading:
            return checkpoint_file_rows(reading)

    # --- sharing_publish_attempts -----------------------------------------

    def create_sharing_publish_attempt(
        self,
        origin_id: str,
        *,
        checkpoint_id: str,
        manifest_json: str,
    ) -> dict[str, Any]:
        """Insert a `previewed` attempt holding its manifest.

        The manifest bytes are stored verbatim, so a retried Push republishes
        the same identity rather than capturing a second one.
        """
        self._require_initialized()
        attempt_id = new_uid("push")
        checkpoint_id = self._require_text("checkpoint_id", checkpoint_id)
        now = utc_now()
        with self._write_transaction(expected=(NotFoundError,)) as conn:
            if conn.execute(
                "SELECT 1 FROM sharing_origins WHERE origin_id = ?", (origin_id,)
            ).fetchone() is None:
                raise NotFoundError(f"Sharing origin not found: {origin_id}")
            conn.execute(
                """
                INSERT INTO sharing_publish_attempts (
                    attempt_id, origin_id, checkpoint_id, manifest_json,
                    state, detail, started_at, updated_at
                )
                VALUES (?, ?, ?, ?, 'previewed', NULL, ?, ?)
                """,
                (attempt_id, origin_id, checkpoint_id, manifest_json, now, now),
            )
            return dict(
                conn.execute(
                    "SELECT * FROM sharing_publish_attempts WHERE attempt_id = ?",
                    (attempt_id,),
                ).fetchone()
            )

    def get_sharing_publish_attempt(self, attempt_id: str) -> dict[str, Any] | None:
        self._require_initialized()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM sharing_publish_attempts WHERE attempt_id = ?",
                (attempt_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def locally_published_checkpoints(self, origin_id: str) -> set[str]:
        """IDs published from this workspace, including those awaiting bookkeeping."""
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT checkpoint_id FROM sharing_publish_attempts "
                "WHERE origin_id = ? AND state IN ('published', 'recorded')",
                (origin_id,),
            )
            return {row["checkpoint_id"] for row in rows}

    def list_sharing_publish_attempts(
        self,
        *,
        origin_id: str | None = None,
        states: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Publish attempts, oldest first, optionally by origin and state.

        The recovery read at daemon start is this listing over the `previewed`
        state: every such attempt is abandoned rather than resumed.
        """
        self._require_initialized()
        clauses: list[str] = []
        params: list[Any] = []
        if origin_id:
            clauses.append("origin_id = ?")
            params.append(origin_id)
        wanted = [str(state) for state in states or ()]
        if wanted:
            unknown = sorted(set(wanted) - set(PUBLISH_STATES))
            if unknown:
                raise ValidationError(f"unknown Push attempt state(s): {unknown}")
            clauses.append(f"state IN ({','.join('?' for _ in wanted)})")
            params.extend(wanted)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM sharing_publish_attempts"
                    f"{where} ORDER BY started_at, attempt_id",
                    tuple(params),
                ).fetchall()
            ]

    def set_sharing_publish_attempt_state(
        self, attempt_id: str, state: str, *, detail: str | None = None
    ) -> None:
        """Advance an attempt's state, recording a note when one is given.

        A `detail` left out keeps the note already on the row: it is the last
        failure or verification note, not a per-transition field.
        """
        self._require_initialized()
        if state not in PUBLISH_STATES:
            raise ValidationError(
                f"Push attempt state must be one of {list(PUBLISH_STATES)}."
            )
        with self._write_transaction(expected=(NotFoundError,)) as conn:
            if detail is None:
                cursor = conn.execute(
                    "UPDATE sharing_publish_attempts SET state = ?, "
                    "updated_at = ? WHERE attempt_id = ?",
                    (state, utc_now(), attempt_id),
                )
            else:
                cursor = conn.execute(
                    "UPDATE sharing_publish_attempts SET state = ?, detail = ?, "
                    "updated_at = ? WHERE attempt_id = ?",
                    (state, detail, utc_now(), attempt_id),
                )
            if not cursor.rowcount:
                raise NotFoundError(f"Push attempt not found: {attempt_id}")

    # --- the publication fence --------------------------------------------

    @contextmanager
    def fenced_sharing_write(self, *origin_ids: str) -> Iterator[sqlite3.Connection]:
        """One write transaction over these origins' drafts, under their fence.

        Refuses with `PublicationInProgressError` while any of the origins has a
        publish attempt in `prepared`, `objects_written` or `published`. The
        check reads through the transaction's own connection and the block's
        writes join it, so between the check and the writes no attempt is
        confirmed and no draft is written: the write lock orders a draft write
        and a Push confirmation. Inside a caller's `atomic_write_batch` it joins
        that batch, which is the transaction; otherwise it opens one the way
        `atomic_write_batch` does. The refusals of a draft write — this fence's,
        and a `NotFoundError` or `ValidationError` from an owner write inside
        the block — roll that transaction back as expected outcomes. Yields the
        transaction's connection, so a read inside the block sees the block's
        own writes.
        """
        self._require_initialized()
        batch = getattr(self._write_batch_local, "conn", None)
        if batch is not None:
            self._refuse_while_publishing(batch, origin_ids)
            yield batch
            return
        with self._write_transaction(
            expected=(PublicationInProgressError, NotFoundError, ValidationError)
        ) as conn:
            self._refuse_while_publishing(conn, origin_ids)
            self._write_batch_local.conn = conn
            try:
                yield conn
            finally:
                del self._write_batch_local.conn

    def _refuse_while_publishing(
        self, conn: sqlite3.Connection, origin_ids: Sequence[str]
    ) -> None:
        placeholders = ",".join("?" for _ in IN_FLIGHT_PUBLISH_STATES)
        for origin_id in origin_ids:
            row = conn.execute(
                "SELECT attempt_id, state FROM sharing_publish_attempts "
                f"WHERE origin_id = ? AND state IN ({placeholders}) "
                "ORDER BY started_at, attempt_id LIMIT 1",
                (origin_id, *IN_FLIGHT_PUBLISH_STATES),
            ).fetchone()
            if row is not None:
                raise PublicationInProgressError(
                    f"Push attempt {row['attempt_id']} to origin {origin_id} is "
                    f"{row['state']}: this origin's draft holds until that Push "
                    "is recorded, or abandoned before its checkpoint is pushed."
                )

    # --- sharing_install_state (the marker) -------------------------------

    def begin_sharing_install(
        self,
        *,
        operation: str,
        origin_id: str,
        checkpoint_id: str,
        holder_token: str,
        staging_dir: str,
        journal_path: str,
    ) -> dict[str, Any]:
        """Take the install marker in its `staging` phase.

        Binds `holder_token` to the calling thread, so this store's own
        connections proceed while the marker is held and every other
        connection waits. An install already in progress is refused.
        """
        self._require_initialized()
        if operation not in INSTALL_OPERATIONS:
            raise ValidationError(
                f"install operation must be one of {list(INSTALL_OPERATIONS)}."
            )
        holder_token = self._require_text("holder_token", holder_token)
        now = utc_now()
        with self._write_transaction(
            expected=(ConflictError,), check_install_marker=False
        ) as conn:
            existing = conn.execute(
                "SELECT * FROM sharing_install_state WHERE marker_id = ?",
                (INSTALL_MARKER_ID,),
            ).fetchone()
            if existing is not None:
                raise ConflictError(
                    f"An install is already in progress: {existing['operation']} "
                    f"of {existing['checkpoint_id'][:12]} in its "
                    f"{existing['phase']} phase."
                )
            conn.execute(
                """
                INSERT INTO sharing_install_state (
                    marker_id, operation, origin_id, checkpoint_id, phase,
                    holder_token, staging_dir, journal_path, started_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, 'staging', ?, ?, ?, ?, ?)
                """,
                (
                    INSTALL_MARKER_ID,
                    operation,
                    origin_id,
                    self._require_text("checkpoint_id", checkpoint_id),
                    holder_token,
                    staging_dir,
                    journal_path,
                    now,
                    now,
                ),
            )
            row = dict(
                conn.execute(
                    "SELECT * FROM sharing_install_state WHERE marker_id = ?",
                    (INSTALL_MARKER_ID,),
                ).fetchone()
            )
        self._bind_install_holder(holder_token)
        return row

    def get_sharing_read_boundary(
        self, *, conn: sqlite3.Connection | None = None,
    ) -> tuple[int, bool]:
        """One snapshot's draft revision and whether an outsider is blocked.

        Every committed install advances sharing_draft in its bookkeeping
        transaction, including installs that only replace files. The revision
        is local and monotonic; liveness and other background writes leave it.
        """
        if conn is None:
            with self._connect(check_install_marker=False) as reading:
                reading.execute("BEGIN")
                return self.get_sharing_read_boundary(conn=reading)
        blocked = self._blocking_install_marker(conn) is not None
        row = conn.execute(
            "SELECT revision FROM project_state_revisions WHERE revision_key = ?",
            (DRAFT_REVISION,),
        ).fetchone()
        return (0 if row is None else int(row["revision"]), blocked)

    def get_sharing_install_state(self) -> dict[str, Any] | None:
        """The marker, or None. Readable while the marker is held."""
        self._require_initialized()
        with self._connect(check_install_marker=False) as conn:
            row = conn.execute(
                "SELECT * FROM sharing_install_state WHERE marker_id = ?",
                (INSTALL_MARKER_ID,),
            ).fetchone()
        return dict(row) if row is not None else None

    def set_sharing_install_phase(self, phase: str, *, holder_token: str) -> None:
        """Move the marker to `phase`, which only its holder may do."""
        self._require_initialized()
        if phase not in INSTALL_PHASES:
            raise ValidationError(
                f"install phase must be one of {list(INSTALL_PHASES)}."
            )
        with self._write_transaction(
            expected=(ConflictError, NotFoundError), check_install_marker=False
        ) as conn:
            self._require_install_holder(conn, holder_token)
            conn.execute(
                "UPDATE sharing_install_state SET phase = ?, updated_at = ? "
                "WHERE marker_id = ?",
                (phase, utc_now(), INSTALL_MARKER_ID),
            )

    def clear_sharing_install(self, *, holder_token: str) -> None:
        """Release the marker. A marker already gone is left alone."""
        self._require_initialized()
        with self._write_transaction(
            expected=(ConflictError,), check_install_marker=False
        ) as conn:
            row = conn.execute(
                "SELECT holder_token FROM sharing_install_state "
                "WHERE marker_id = ?",
                (INSTALL_MARKER_ID,),
            ).fetchone()
            if row is None:
                self._bind_install_holder(None)
                return
            if row["holder_token"] != holder_token:
                raise ConflictError(
                    "The install marker is held by another token."
                )
            conn.execute(
                "DELETE FROM sharing_install_state WHERE marker_id = ?",
                (INSTALL_MARKER_ID,),
            )
        self._bind_install_holder(None)

    def resume_sharing_install(self, holder_token: str) -> dict[str, Any] | None:
        """Take over a marker an earlier process left, under a fresh token.

        Recovery at daemon start calls this: the recorded holder is gone, so
        the marker is rebound to this store's token and the calling thread's
        connections proceed while the recovery finishes or discards the
        install. Returns None when there is no marker.
        """
        self._require_initialized()
        holder_token = self._require_text("holder_token", holder_token)
        with self._write_transaction(check_install_marker=False) as conn:
            row = conn.execute(
                "SELECT * FROM sharing_install_state WHERE marker_id = ?",
                (INSTALL_MARKER_ID,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE sharing_install_state SET holder_token = ?, "
                "updated_at = ? WHERE marker_id = ?",
                (holder_token, utc_now(), INSTALL_MARKER_ID),
            )
            resumed = dict(
                conn.execute(
                    "SELECT * FROM sharing_install_state WHERE marker_id = ?",
                    (INSTALL_MARKER_ID,),
                ).fetchone()
            )
        self._bind_install_holder(holder_token)
        return resumed

    def _require_install_holder(
        self, conn: sqlite3.Connection, holder_token: str
    ) -> None:
        row = conn.execute(
            "SELECT holder_token FROM sharing_install_state WHERE marker_id = ?",
            (INSTALL_MARKER_ID,),
        ).fetchone()
        if row is None:
            raise NotFoundError("No install marker is held.")
        if row["holder_token"] != holder_token:
            raise ConflictError("The install marker is held by another token.")
