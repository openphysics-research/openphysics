"""Table owner for `provider_artifact_manifests`.

Every read here ranks newest-first on ``rowid``, which is commit order: SQLite
assigns it during the ``INSERT``, while the writer holds the ``BEGIN IMMEDIATE``
lock, so a row that commits later always ranks higher. ``generated_at`` is read
before that lock and has second granularity, so it cannot say which row
committed last — a writer that stamps just before a second boundary and then
waits on the lock commits last carrying the earlier stamp. It stays on the row
as the wall-clock reading of when the composition was produced, which is what
its readers render.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping
from uuid import uuid4

from ..common import utc_now

# Superseded manifests stay only as the keying spine: role-set keys must
# resolve against any staffing that ever composed (``_roles_for_role_set_key``,
# ``comm.write_brief`` validation, and the stale-composition status-instruction
# fallback all scan history), and those readers consume exactly
# ``composition.bundle_subscriptions``. Everything else on an old row —
# render targets, bundle metrics, the diagnostic report — is read from the
# newest rows only, so it is dropped once a row falls out of the retained-full
# window. The window is >1 because ``get_skill_artifact_preview`` accepts an
# explicit ``manifest_id`` over recent history.
_KEEP_FULL_MANIFESTS = 3

# The `project_state_values` key the derived keying-spine record lives under,
# written by the manifest insert below. ``BackendService`` reads it under the
# same name and rebuilds it from these rows on any mismatch.
_ROLE_SET_SPINE_STATE_KEY = "composition.role_set_key_spine"


def _role_set_entries(payload: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """One manifest's ``bundle_subscriptions`` as ``{role-set key: entry}``.

    First entry carrying a key wins, which is the order the manifest composed
    them in.
    """
    composition = payload.get("composition") or {}
    if not isinstance(composition, Mapping):
        return {}
    entries: dict[str, dict[str, Any]] = {}
    for entry in composition.get("bundle_subscriptions") or []:
        if isinstance(entry, Mapping):
            entries.setdefault(str(entry.get("key") or ""), dict(entry))
    return entries


def _slim_manifest_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    composition = payload.get("composition") or {}
    if not isinstance(composition, Mapping):
        composition = {}
    return {
        "manifest_version": payload.get("manifest_version", 1),
        "composition": {
            "bundle_subscriptions": list(
                composition.get("bundle_subscriptions") or []
            ),
        },
        "slimmed": True,
    }


class _ProviderManifestsMixin:
    """Provider-artifact manifest writes/reads + skill-bundle revision bumps."""

    def record_provider_artifact_manifest(
        self,
        *,
        provider: str,
        provider_adapter_version: str,
        staffing_snapshot: Any,
        settings_snapshot: Mapping[str, Any],
        capability_snapshot: Mapping[str, Any],
        source_inputs_hash: str,
        provider_inputs_hash: str,
        stale_check_hash: str,
        diagnostics: list[dict[str, Any]],
        manifest: Mapping[str, Any],
        project_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        self._require_initialized()
        generated_at = utc_now()
        manifest_id = f"manifest-{uuid4().hex[:16]}"
        with self._write_transaction() as conn:
            previous = conn.execute(
                """
                SELECT stale_check_hash
                FROM provider_artifact_manifests
                WHERE provider = ?
                ORDER BY rowid DESC
                LIMIT 1
                """,
                (provider,),
            ).fetchone()
            changed = previous is None or previous["stale_check_hash"] != stale_check_hash
            # The epoch the keying-spine record is expected to stamp, read
            # before this row exists: the fold below merges onto that record
            # and rebuilds from the rows when anything else stamps it.
            superseded = conn.execute(
                """
                SELECT manifest_id
                FROM provider_artifact_manifests
                ORDER BY rowid DESC
                LIMIT 1
                """
            ).fetchone()
            conn.execute(
                """
                INSERT INTO provider_artifact_manifests (
                    manifest_id, manifest_version, provider, provider_adapter_version,
                    project_fingerprint, staffing_snapshot, settings_snapshot,
                    capability_snapshot, source_inputs_hash, provider_inputs_hash,
                    stale_check_hash, diagnostics_json, manifest_json, generated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    manifest_id,
                    int(manifest.get("manifest_version", 1)),
                    provider,
                    provider_adapter_version,
                    project_fingerprint,
                    json.dumps(staffing_snapshot, sort_keys=True),
                    json.dumps(dict(settings_snapshot), sort_keys=True),
                    json.dumps(dict(capability_snapshot), sort_keys=True),
                    source_inputs_hash,
                    provider_inputs_hash,
                    stale_check_hash,
                    json.dumps(diagnostics, sort_keys=True),
                    json.dumps(dict(manifest), sort_keys=True),
                    generated_at,
                ),
            )
            self._fold_role_set_spine_in_conn(
                conn,
                manifest_id=manifest_id,
                superseded_id=None if superseded is None else str(superseded["manifest_id"]),
                manifest=manifest,
            )
            if changed:
                self._bump_revision_in_conn(conn, "adapter_bundle", actor="system")
            self._slim_superseded_manifests_in_conn(conn, provider=provider)
        return {
            "manifest_id": manifest_id,
            "provider": provider,
            "stale_check_hash": stale_check_hash,
            "generated_at": generated_at,
            "changed": changed,
        }

    def _fold_role_set_spine_in_conn(
        self,
        conn: Any,
        *,
        manifest_id: str,
        superseded_id: str | None,
        manifest: Mapping[str, Any],
    ) -> None:
        """Fold the landing manifest's ``bundle_subscriptions`` into the derived
        keying-spine record, and re-stamp it with this manifest's id.

        The record is the accumulation :meth:`list_manifest_role_set_entries`
        would produce, newest manifest winning per key, so that a reader
        resolves a role-set key without decoding every retained manifest. It
        folds here, in the insert's own transaction: the write lock orders the
        inserts, so the folds inherit that order, and no manifest row can land
        outside one.

        The base is the record ``superseded_id`` — the manifest that was newest
        until this row — stamps. Every other state (no record yet, a stamp from
        some other manifest, an undecodable or misshapen value) rebuilds the
        whole accumulation from the rows themselves, which now include this one.
        """
        entries = self._stored_role_set_spine_in_conn(conn, superseded_id)
        if entries is None:
            entries = self._rebuild_role_set_spine_in_conn(conn)
        else:
            entries.update(_role_set_entries(manifest))
        self._write_state_value_in_conn(
            conn,
            _ROLE_SET_SPINE_STATE_KEY,
            {"manifest_id": manifest_id, "entries": entries},
            source="system",
        )

    @staticmethod
    def _stored_role_set_spine_in_conn(
        conn: Any, superseded_id: str | None
    ) -> dict[str, dict[str, Any]] | None:
        """The stored spine when ``superseded_id`` stamps it, else ``None`` for
        "rebuild"."""
        if superseded_id is None:
            return None
        row = conn.execute(
            "SELECT value_json FROM project_state_values WHERE key = ?",
            (_ROLE_SET_SPINE_STATE_KEY,),
        ).fetchone()
        if row is None:
            return None
        try:
            record = json.loads(row["value_json"])
        except (TypeError, ValueError):
            return None
        if not isinstance(record, Mapping) or record.get("manifest_id") != superseded_id:
            return None
        stored = record.get("entries")
        if not isinstance(stored, Mapping):
            return None
        entries: dict[str, dict[str, Any]] = {}
        for key, entry in stored.items():
            if not isinstance(key, str) or not isinstance(entry, Mapping):
                return None
            entries[key] = dict(entry)
        return entries

    @staticmethod
    def _rebuild_role_set_spine_in_conn(conn: Any) -> dict[str, dict[str, Any]]:
        """The whole accumulation off the rows, newest manifest first — the same
        walk :meth:`list_manifest_role_set_entries` feeds its readers."""
        entries: dict[str, dict[str, Any]] = {}
        rows = conn.execute(
            """
            SELECT manifest_json
            FROM provider_artifact_manifests
            ORDER BY rowid DESC
            """
        ).fetchall()
        for row in rows:
            try:
                payload = json.loads(row["manifest_json"])
            except (TypeError, ValueError):
                continue
            if isinstance(payload, Mapping):
                for key, entry in _role_set_entries(payload).items():
                    entries.setdefault(key, entry)
        return entries

    @staticmethod
    def _slim_superseded_manifests_in_conn(conn: Any, *, provider: str) -> None:
        rows = conn.execute(
            """
            SELECT rowid, manifest_json
            FROM provider_artifact_manifests
            WHERE provider = ?
            ORDER BY rowid DESC
            LIMIT -1 OFFSET ?
            """,
            (provider, _KEEP_FULL_MANIFESTS),
        ).fetchall()
        for row in rows:
            try:
                payload = json.loads(row["manifest_json"])
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict) or payload.get("slimmed") is True:
                continue
            conn.execute(
                """
                UPDATE provider_artifact_manifests
                SET manifest_json = ?
                WHERE rowid = ?
                """,
                (
                    json.dumps(_slim_manifest_payload(payload), sort_keys=True),
                    row["rowid"],
                ),
            )

    def newest_provider_artifact_manifest_id(self, *, conn: sqlite3.Connection | None = None) -> str | None:
        """The newest manifest's ``manifest_id`` — the composition epoch.

        Rows are append-only and slimming preserves ``bundle_subscriptions``
        verbatim, so this id moves whenever the keying spine
        (:meth:`list_manifest_role_set_entries`) can have changed. Unscoped, like
        the spine read itself. ``None`` before the first composition.
        """
        self._require_initialized()
        with self._reading(conn) as conn:
            row = conn.execute(
                """
                SELECT manifest_id
                FROM provider_artifact_manifests
                ORDER BY rowid DESC
                LIMIT 1
                """
            ).fetchone()
        return None if row is None else str(row["manifest_id"])

    def list_manifest_role_set_entries(self, *, conn: sqlite3.Connection | None = None) -> list[dict[str, Any]]:
        """Every retained manifest's ``composition.bundle_subscriptions`` entries,
        newest manifest first and in composition order within each.

        The read behind the keying-spine scans: resolving a role-set key against
        any staffing that ever composed consumes these entries and nothing else,
        so this decodes the one JSON column carrying them rather than
        :meth:`list_provider_artifact_manifests`' five. Newest-first order is the
        resolution order — the first entry matching a key is the one it resolves
        to.
        """
        self._require_initialized()
        with self._reading(conn) as conn:
            rows = conn.execute(
                """
                SELECT manifest_json
                FROM provider_artifact_manifests
                ORDER BY rowid DESC
                """
            ).fetchall()
        entries: list[dict[str, Any]] = []
        for row in rows:
            composition = (json.loads(row["manifest_json"]) or {}).get(
                "composition", {}
            ) or {}
            entries.extend(composition.get("bundle_subscriptions") or [])
        return entries

    def list_provider_artifact_manifest_summaries(
        self, *, limit: int = 20, provider: str | None = None
    ) -> list[dict[str, Any]]:
        """Newest-first manifest metadata, carrying no recorded payload beyond
        the newest manifest's ``render_targets``.

        The read behind the manifest listing. That listing renders identity,
        provenance and staleness per row plus the newest manifest's render
        targets — the Workshop's target picker, which only ever offers the
        current manifest's — so this selects the columns holding those and
        decodes ``manifest_json`` for one row rather than five JSON columns for
        twenty (``manifest_json`` alone runs ~116 KB per row). Readers of a
        recorded payload — artifact preview and diff, the readiness compose
        signals, the diagnostics endpoint's ``latest_manifest`` — take full rows
        from :meth:`list_provider_artifact_manifests`.

        ``provider`` scoping reads as it does there: unscoped spans every
        provider the project has ever composed for.
        """
        self._require_initialized()
        clauses = ""
        params: list[Any] = []
        if provider is not None:
            clauses = "WHERE provider = ?"
            params.append(str(provider))
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT manifest_id, manifest_version, provider, provider_adapter_version,
                       project_fingerprint, source_inputs_hash, provider_inputs_hash,
                       stale_check_hash, generated_at
                FROM provider_artifact_manifests
                {clauses}
                ORDER BY rowid DESC
                LIMIT ?
                """,
                (*params, int(limit)),
            ).fetchall()
            summaries = [
                {
                    "manifest_id": row["manifest_id"],
                    "manifest_version": row["manifest_version"],
                    "provider": row["provider"],
                    "provider_adapter_version": row["provider_adapter_version"],
                    "project_fingerprint": row["project_fingerprint"],
                    "source_inputs_hash": row["source_inputs_hash"],
                    "provider_inputs_hash": row["provider_inputs_hash"],
                    "stale_check_hash": row["stale_check_hash"],
                    "generated_at": row["generated_at"],
                }
                for row in rows
            ]
            if summaries:
                newest = conn.execute(
                    """
                    SELECT manifest_json
                    FROM provider_artifact_manifests
                    WHERE manifest_id = ?
                    """,
                    (summaries[0]["manifest_id"],),
                ).fetchone()
                payload = json.loads(newest["manifest_json"]) if newest else {}
                targets = payload.get("render_targets") if isinstance(payload, dict) else None
                summaries[0]["manifest"] = {
                    "render_targets": targets if isinstance(targets, list) else []
                }
        return summaries

    def list_provider_artifact_manifests(
        self, *, limit: int = 20, provider: str | None = None, conn: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        """Newest-first manifests, optionally scoped to one ``provider``.

        Unscoped the read spans every provider a project has ever composed for,
        so a reader that means "the running composition" must pass the
        configured provider — the newest row overall may belong to a different
        harness's bundle map.
        """
        self._require_initialized()
        clauses = ""
        params: list[Any] = []
        if provider is not None:
            clauses = "WHERE provider = ?"
            params.append(str(provider))
        with self._reading(conn) as conn:
            rows = conn.execute(
                f"""
                SELECT *
                FROM provider_artifact_manifests
                {clauses}
                ORDER BY rowid DESC
                LIMIT ?
                """,
                (*params, int(limit)),
            ).fetchall()
        return [
            {
                "manifest_id": row["manifest_id"],
                "manifest_version": row["manifest_version"],
                "provider": row["provider"],
                "provider_adapter_version": row["provider_adapter_version"],
                "project_fingerprint": row["project_fingerprint"],
                "staffing_snapshot": json.loads(row["staffing_snapshot"]),
                "settings_snapshot": json.loads(row["settings_snapshot"]),
                "capability_snapshot": json.loads(row["capability_snapshot"]),
                "source_inputs_hash": row["source_inputs_hash"],
                "provider_inputs_hash": row["provider_inputs_hash"],
                "stale_check_hash": row["stale_check_hash"],
                "diagnostics": json.loads(row["diagnostics_json"] or "[]"),
                "manifest": json.loads(row["manifest_json"]),
                "generated_at": row["generated_at"],
            }
            for row in rows
        ]
