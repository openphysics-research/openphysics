"""The `workspace_bookkeeping` family: the other origins' drafts, carried.

One unit per attached origin other than the one being published to, under the
`bookkeeping` scope key. A fresh workspace restored from a personal checkpoint
uses these units to continue an unfinished collaborator integration: the origin
identities and their history references travel, and the machine-local folder
bindings do not.

The published fields carry the other origins' draft history while omitting
machine-local folder bindings.

`APPLY` is None: an incoming unit of this family is never applied into a
workspace. A Pull or a Move Base leaves the other attached origins' drafts
alone, and the one operation that reads the family restores a workspace rather
than integrating into one — `sharing/bookkeeping.py`'s `restore_drafts`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any

from ...errors import ValidationError
from ...store.sharing import stored_scope_keys
from . import _rows
from ..types import CaptureContext, FamilyCategory, FamilyShape, ReferenceKind


#: The store method that takes this family's rows. None: the install never
#: applies an incoming `workspace_bookkeeping` unit.
APPLY: str | None = None


class _WorkspaceBookkeepingFamily:
    """Serializer for the portable half of one attached origin's draft."""

    name: str = "workspace_bookkeeping"
    category: FamilyCategory = "optional"
    shape: FamilyShape = "unit"
    APPLY: str | None = None
    references: Mapping[str, ReferenceKind] = {
        "origin_id": "live",
        "label": "snapshot",
        "base_checkpoint": "live",
        "pending_sources[].source_checkpoint": "live",
        "pending_sources[].units[].unit_id": "live",
        "pending_sources[].units[].events[].source_ref": "snapshot",
        "pending_sources[].units[].events[].local_ref": "live",
    }

    def unit_ids(self, context: CaptureContext) -> tuple[str, ...]:
        """Every attached origin but the one this capture is for.

        A context with no origin bound is refused rather than read as "exclude
        nothing": this family is one unit per attached origin *other than the
        one being published to*, so publishing it without knowing which origin
        that is would carry the target origin's own draft into its own
        checkpoint.
        """
        if not context.origin_id:
            raise ValidationError(
                "capturing workspace_bookkeeping needs the origin being "
                "published to; the capture context carries none."
            )
        with _rows.read_connection(context) as conn:
            origins = context.store.list_sharing_origins(conn=conn)
        return tuple(
            sorted(
                str(row["origin_id"])
                for row in origins
                if str(row["origin_id"]) != context.origin_id
            )
        )

    def serialize(
        self, context: CaptureContext, unit_id: str
    ) -> Mapping[str, Any]:
        """One origin's portable draft, in the published field order.

        Every array is sorted, so an unchanged draft serializes to the same
        object hash in the next checkpoint: pending sources by source
        checkpoint, their units by `(family, unit_id)`, and each unit's events
        by `(kind, member_family, source_ref)`. The rows come from the table
        owner in those orders, read on the capture's snapshot.
        """
        with _rows.read_connection(context) as conn:
            return self._serialize(context.store, conn, unit_id)

    def _serialize(
        self, store: Any, conn: sqlite3.Connection, unit_id: str
    ) -> Mapping[str, Any]:
        origin = store.get_sharing_origin(unit_id, conn=conn)
        draft = store.get_sharing_draft(unit_id, conn=conn)
        if origin is None or draft is None:
            raise ValidationError(f"Sharing origin has no draft: {unit_id}")
        return {
            "origin_id": unit_id,
            "label": origin["label"],
            "audience": origin["audience"],
            "format_version": int(origin["format_version"]),
            "base_checkpoint": draft["base_checkpoint"],
            "base_scope": list(stored_scope_keys(draft["base_scope_json"])),
            "scope": list(stored_scope_keys(draft["scope_json"])),
            "pending_sources": [
                self._pending_source(store, conn, pending)
                for pending in store.list_sharing_pending_sources(unit_id, conn=conn)
            ],
        }

    def _pending_source(
        self, store: Any, conn: sqlite3.Connection, pending: Mapping[str, Any]
    ) -> dict[str, Any]:
        pending_source_id = str(pending["pending_source_id"])
        events: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for event in store.list_sharing_identity_events(pending_source_id, conn=conn):
            key = (str(event["unit_family"]), str(event["unit_id"]))
            events.setdefault(key, []).append(
                {
                    "kind": event["kind"],
                    "member_family": event["member_family"],
                    "source_ref": event["source_ref"],
                    "local_ref": event["local_ref"],
                    "decision": event["decision"],
                }
            )
        return {
            "source_checkpoint": pending["source_checkpoint"],
            "kind": pending["kind"],
            "scope": list(stored_scope_keys(pending["scope_json"])),
            "revisit": bool(pending["revisit"]),
            "considered_at": pending["considered_at"],
            "consideration_seq": int(pending["consideration_seq"]),
            "research_published": bool(pending["research_published"]),
            "units": [
                {
                    "family": unit["family"],
                    "unit_id": unit["unit_id"],
                    "disposition": unit["disposition"],
                    "decided_at": unit["decided_at"],
                    "events": sorted(
                        events.get(
                            (str(unit["family"]), str(unit["unit_id"])), []
                        ),
                        key=lambda event: (
                            event["kind"],
                            event["member_family"],
                            event["source_ref"],
                        ),
                    ),
                }
                for unit in store.list_sharing_source_units(
                    pending_source_id, conn=conn
                )
            ],
        }

    def deserialize(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        """Validate an incoming unit into the shape `restore_drafts` reads.

        A field absent or of the wrong type is refused with `ValidationError`,
        as every family's `deserialize` refuses, so a reader of the published
        object takes the checkpoint as invalid.
        """
        what = "a workspace_bookkeeping unit"
        unit = _mapping(payload, what)
        origin_id = _text(unit, "origin_id", what)
        if unit.get("audience") not in ("personal", "collaborators"):
            raise ValidationError(
                f"{what}'s audience is 'personal' or 'collaborators'."
            )
        return {
            "origin_id": origin_id,
            "label": _optional_text(unit, "label", what) or origin_id,
            "audience": unit["audience"],
            "format_version": _integer(unit, "format_version", what),
            "base_checkpoint": _optional_text(unit, "base_checkpoint", what),
            "base_scope": _keys(unit, "base_scope", what),
            "scope": _keys(unit, "scope", what),
            "pending_sources": [
                _pending(source) for source in _list(unit, "pending_sources", what)
            ],
        }


def _mapping(value: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValidationError(f"{what} is an object.")
    return value


def _text(value: Mapping[str, Any], field: str, what: str) -> str:
    text = value.get(field)
    if not isinstance(text, str) or not text:
        raise ValidationError(f"{what} carries {field} as a non-empty string.")
    return text


def _optional_text(value: Mapping[str, Any], field: str, what: str) -> str | None:
    text = value.get(field)
    if text is None or text == "":
        return None
    if not isinstance(text, str):
        raise ValidationError(f"{what}'s {field} is a string.")
    return text


def _integer(value: Mapping[str, Any], field: str, what: str) -> int:
    number = value.get(field)
    if not isinstance(number, int) or isinstance(number, bool):
        raise ValidationError(f"{what} carries {field} as an integer.")
    return number


def _list(value: Mapping[str, Any], field: str, what: str) -> list[Any]:
    items = value.get(field)
    if items is None:
        return []
    if not isinstance(items, list):
        raise ValidationError(f"{what}'s {field} is an array.")
    return items


def _keys(value: Mapping[str, Any], field: str, what: str) -> list[str]:
    keys = _list(value, field, what)
    if not all(isinstance(key, str) for key in keys):
        raise ValidationError(f"{what}'s {field} holds scope keys.")
    return sorted({key for key in keys if key.strip()})


def _pending(source: Any) -> dict[str, Any]:
    what = "a pending source"
    pending = _mapping(source, what)
    if pending.get("kind") not in ("full", "units"):
        raise ValidationError(
            "a pending source's kind is 'full' or 'units'."
        )
    return {
        "source_checkpoint": _text(pending, "source_checkpoint", what),
        "kind": pending["kind"],
        "scope": _keys(pending, "scope", what),
        "revisit": bool(pending.get("revisit")),
        "considered_at": _optional_text(pending, "considered_at", what),
        "consideration_seq": _integer(pending, "consideration_seq", what),
        "research_published": bool(pending.get("research_published")),
        "units": [_unit(unit) for unit in _list(pending, "units", what)],
    }


def _unit(value: Any) -> dict[str, Any]:
    what = "a pending source's unit"
    unit = _mapping(value, what)
    if unit.get("disposition") not in ("retained", "rejected"):
        raise ValidationError(
            "a unit's disposition is 'retained' or 'rejected'."
        )
    return {
        "family": _text(unit, "family", what),
        "unit_id": _text(unit, "unit_id", what),
        "disposition": unit["disposition"],
        "decided_at": _optional_text(unit, "decided_at", what),
        "events": [_event(event) for event in _list(unit, "events", what)],
    }


def _event(value: Any) -> dict[str, Any]:
    what = "an identity event"
    event = _mapping(value, what)
    if event.get("kind") not in ("substitution", "removal"):
        raise ValidationError(
            "an identity event's kind is 'substitution' or 'removal'."
        )
    return {
        "kind": event["kind"],
        "member_family": _text(event, "member_family", what),
        "source_ref": _text(event, "source_ref", what),
        "local_ref": _optional_text(event, "local_ref", what),
        "decision": _optional_text(event, "decision", what),
    }


#: The module-level family the registry assembles from.
FAMILY = _WorkspaceBookkeepingFamily()
