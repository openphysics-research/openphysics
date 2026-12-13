"""The library's view of an origin's draft, over `store/sharing.py`.

One mutable workspace, one draft per attached origin: its base, the scope its
next Push selects, and the sources considered since, each with the boundary of
material it affected and the disposition decided for every unit inside that
boundary. This module is the surface the four operations write that draft
through, in the contract's dataclasses.

The operation dataclasses define the draft values passed through this surface;
`restore_drafts` reads the persisted fields from `workspace_bookkeeping`.

Each function writes through the table owner's own methods, which join an
`atomic_write_batch` the caller has open. An operation whose draft write must
land with the rest of its transition — a Pull's install, a Push's recording —
opens that batch around the call.

A confirmed Push fences its origin's draft until it is recorded or abandoned:
the manifest it publishes was built from that draft, and its recording adopts
the manifest as the base and consumes the pending work it carries. The draft
writers here write inside `store.fenced_sharing_write`, which checks the fence in
the same write transaction as the writes, joining the caller's batch where one is
open; the Push's own recording is `consume_publication`.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args

from ..errors import NotFoundError, OriginUnavailableError, ValidationError
from ..store.sharing import stored_scope_keys
from .families import CONTRIBUTION_UNIT_FAMILIES, SCOPE_KEY_BY_FAMILY
from .types import (
    Audience,
    IdentityEvent,
    OriginDraft,
    OriginIdentity,
    PendingSource,
    ProvenanceEntry,
    ProvenanceKind,
    ScopeKey,
    UnitDisposition,
    UnitRef,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..store import OpenPhysicsStore as Store
    from .origin import OriginStore


#: The closed set of optional-inclusion scope keys, from the `ScopeKey` alias.
SCOPE_KEYS: tuple[ScopeKey, ...] = get_args(ScopeKey)

#: The process's one handle per origin, bound folder and workspace, keyed in
#: that order. A handle carries the objects it has verified and its last
#: classification of each checkpoint, so everything in a process that reads a
#: workspace's origin through `open_origin` shares them; its verified-object
#: record lives under that workspace's cache.
_HANDLES: dict[tuple[str, str, str], OriginStore] = {}
_HANDLES_LOCK = threading.Lock()

#: The file under the workspace's cache for an origin that persists the objects
#: its handle has verified (sharing.md § Materialization cache and staging).
VERIFIED_RECORD_NAME = "verified-objects.jsonl"


def scope_ceiling(audience: Audience) -> tuple[ScopeKey, ...]:
    """The scope keys an origin of this audience may ever carry, which a newly
    attached origin's draft selects whole.

    A `personal` origin may carry every key; a `collaborators` origin carries
    no optional material.
    """
    if audience == "personal":
        return tuple(sorted(SCOPE_KEYS))
    return ()


def attach_origin(
    store: Store, identity: OriginIdentity, folder: Path
) -> OriginDraft:
    """Attach an origin, binding its folder, and return its draft.

    An origin this workspace already holds a row for keeps its base, its scope
    and its pending sources: attaching again binds the folder and leaves the
    draft as it stands, so an origin restored from a personal checkpoint
    resumes where it left off when its folder comes back. Never fenced: a
    rebind is how a Push stuck because its folder moved is resumed, and a new
    origin has no attempt to wait for.
    """
    store.attach_sharing_origin(
        identity.origin_id,
        label=identity.label,
        audience=identity.audience,
        format_version=identity.format_version,
        folder_path=str(folder),
    )
    store.ensure_sharing_draft(
        identity.origin_id, scope=scope_ceiling(identity.audience)
    )
    return read_draft(store, identity.origin_id)


def detach_origin(store: Store, origin_id: str) -> tuple[str, ...]:
    """Drop an origin with its draft, pending sources and every publish attempt.

    Never fenced: detaching is the way out for an origin whose folder is gone
    for good, where an `objects_written` attempt can be neither finished nor
    abandoned. Returns the checkpoint ids of the attempts dropped in
    `published`: each checkpoint stays in the origin, and the local record of
    having published it goes with the draft.
    """
    dropped = tuple(
        str(row["checkpoint_id"]) for row in store.detach_sharing_origin(origin_id)
    )
    workspace = str(store.paths.openphysics_dir)
    with _HANDLES_LOCK:
        for key in [
            key for key in _HANDLES if key[0] == origin_id and key[2] == workspace
        ]:
            del _HANDLES[key]
    return dropped


def read_draft(
    store: Store, origin_id: str, *, conn: sqlite3.Connection | None = None
) -> OriginDraft:
    """One origin's draft, with its pending sources and their dispositions.

    ``conn`` is the connection to read through — a write transaction's, to
    read that transaction's own writes.
    """
    row = store.get_sharing_draft(origin_id, conn=conn)
    if row is None:
        raise NotFoundError(f"Sharing origin has no draft: {origin_id}")
    return _draft_from_row(store, row, conn=conn)


def read_drafts(store: Store) -> tuple[OriginDraft, ...]:
    """Every attached origin's draft."""
    return tuple(
        _draft_from_row(store, row) for row in store.list_sharing_drafts()
    )


def select_scope(
    store: Store, origin_id: str, scope: Sequence[ScopeKey]
) -> OriginDraft:
    """Select the scope keys the next Push to this origin carries.

    A key outside the origin's audience ceiling is refused: the ceiling is what
    the origin was created under, and a Push selects a subset of it.
    """
    origin = store.get_sharing_origin(origin_id)
    if origin is None:
        raise NotFoundError(f"Sharing origin not found: {origin_id}")
    ceiling = scope_ceiling(origin["audience"])
    keys = _scope(scope, ceiling=ceiling)
    with store.fenced_sharing_write(origin_id) as conn:
        store.set_sharing_draft_scope(origin_id, keys)
        return read_draft(store, origin_id, conn=conn)


def record_consideration(
    store: Store,
    origin_id: str,
    *,
    source_checkpoint: str,
    kind: ProvenanceKind,
    scope: Sequence[ScopeKey],
    revisit: bool,
    units: Sequence[UnitDisposition],
) -> PendingSource:
    """Record that a source was considered, or merge into its existing row.

    A second consideration of one source is an upsert: `units` promotes to
    `full`, the considered scopes union, `revisit` sticks once either
    consideration set the earlier dispositions aside, `considered_at` becomes
    the later timestamp, and the row takes the origin's next consideration
    sequence, as a first consideration does. The boundary rows merge on
    `(family, unit_id)` with the newer disposition winning, and the identity
    events merge per member (rulings R11, R41): a member this consideration
    names takes its new event, and one it does not name keeps its earlier
    event.
    """
    if kind not in ("full", "units"):
        raise ValidationError("a pending source's kind is 'full' or 'units'.")
    with store.fenced_sharing_write(origin_id) as conn:
        row = store.upsert_sharing_pending_source(
            origin_id,
            source_checkpoint=source_checkpoint,
            kind=kind,
            scope=_scope(scope),
            revisit=revisit,
        )
        _write_dispositions(store, row["pending_source_id"], units, replace_events=False)
        return _pending_from_row(store, row, conn=conn)


def adopt_base(
    store: Store,
    origin_id: str,
    checkpoint_id: str,
    *,
    base_scope: Sequence[ScopeKey],
    carried: Sequence[UnitDisposition] = (),
    from_old_base: Sequence[UnitDisposition] = (),
    old_base: str | None = None,
) -> OriginDraft:
    """The Move Base write: adopt a target, keeping the work it carried.

    The pending full sources stay — they are still parents of the next Push,
    the target's own row among them where one exists, which the next Push
    merges into the target's base entry.

    The two lists do two jobs. `carried` is the whole carried contribution, and
    it rewrites every pending boundary that already names one of its units to
    that unit's current local result; the rewrite keeps the identity events
    those boundaries already carry, replacing only an event the new disposition
    names for the same member. `from_old_base` is the subset of `carried` the
    old base's manifest supplied, and it is what the old base's `units`-kind
    row names, under the scope the old base was adopted under; the material of
    the pending full sources has their own `full` entries and is not
    re-attributed to the old base. `old_base` defaults to the base the draft
    currently holds.

    The draft is read, and the answer built, through the fenced transaction's
    connection, so inside a caller's batch the rewrite reaches a pending row the
    batch wrote before it.
    """
    with store.fenced_sharing_write(origin_id) as conn:
        draft = read_draft(store, origin_id, conn=conn)
        previous = old_base if old_base is not None else draft.base_checkpoint
        previous_scope = draft.base_scope
        store.set_sharing_draft_base(
            origin_id, checkpoint_id, base_scope=_scope(base_scope)
        )
        if carried:
            _rewrite_carried_boundaries(store, draft, carried)
        if from_old_base and previous and previous != checkpoint_id:
            record_consideration(
                store,
                origin_id,
                source_checkpoint=previous,
                kind="units",
                scope=previous_scope,
                revisit=False,
                units=from_old_base,
            )
        return read_draft(store, origin_id, conn=conn)


def provenance_for_push(
    store: Store, origin_id: str, *, scope: Sequence[ScopeKey] | None = None
) -> tuple[ProvenanceEntry, ...]:
    """Build the provenance the next Push publishes, from the draft.

    The base's `full` entry comes first, then each pending source as the kind
    its row records. A source appears once, so a pending source whose
    `source_checkpoint` is the base merges into the base entry: one `full`
    entry whose considered scope is the union of the adopted scope and the
    pending row's, carrying the pending row's dispositions. Every entry's
    scope is its considered scope intersected with the scope being published,
    and every entry carries only the dispositions of units whose families that
    scope carries: the rest are the pending bookkeeping `consume_publication`
    keeps for a Push that publishes them. A `units` source none of whose units
    that scope carries has no entry, and neither has a source whose research
    state an earlier Push published unless this scope meets one of the keys
    the row still stands for.

    This is the construction order, not the published one: the manifest sorts
    by `source`.
    """
    draft = read_draft(store, origin_id)
    published = draft.scope if scope is None else _scope(scope)
    carried = set(published)
    orders = {sequence: index + 1 for index, sequence in enumerate(sorted({
        row.consideration_seq for row in draft.pending_sources
    }))}

    def _published_units(
        units: Sequence[UnitDisposition],
    ) -> tuple[UnitDisposition, ...]:
        return tuple(
            unit for unit in units if _published_family(unit.unit.family, carried)
        )

    base = draft.base_checkpoint
    merged = next(
        (
            pending
            for pending in draft.pending_sources
            if base and pending.source_checkpoint == base
        ),
        None,
    )
    entries: list[ProvenanceEntry] = []
    if base:
        considered = set(draft.base_scope)
        units: tuple[UnitDisposition, ...] = ()
        if merged is not None:
            considered |= set(merged.scope)
            units = _published_units(merged.units)
        entries.append(
            ProvenanceEntry(
                source=base,
                kind="full",
                scope=_intersection(considered, published),
                units=units,
                order=orders[merged.consideration_seq] if merged is not None else 0,
                adopted_scope=_intersection(draft.base_scope, published) if merged is not None else None,
                considered_scope=_intersection(merged.scope, published) if merged is not None else None,
                considered_kind=merged.kind if merged is not None else None,
            )
        )
    for pending in draft.pending_sources:
        if merged is not None and pending is merged:
            continue
        scope_published = _intersection(pending.scope, published)
        if pending.research_published and not scope_published:
            # Its research state is already published; what the row still
            # stands for is its remaining keys, none of which this Push carries.
            continue
        units = _published_units(pending.units)
        if pending.kind == "units" and pending.units and not units:
            # A `units` entry covers exactly the units it lists; with none of
            # them published it would name a source that contributed nothing
            # here, and its row stays pending whole for a Push that carries it.
            continue
        entries.append(
            ProvenanceEntry(
                source=pending.source_checkpoint,
                kind=pending.kind,
                scope=scope_published,
                units=units,
                order=orders[pending.consideration_seq],
            )
        )
    emitted = {order: index + 1 for index, order in enumerate(sorted({
        entry.order for entry in entries if entry.order
    }))}
    return tuple(replace(entry, order=emitted[entry.order]) if entry.order else entry for entry in entries)


def consume_publication(
    store: Store,
    origin_id: str,
    checkpoint_id: str,
    *,
    provenance: Sequence[ProvenanceEntry],
    scope: Sequence[ScopeKey] | None = None,
) -> OriginDraft:
    """Adopt the published checkpoint and clear the work it published.

    A Push consumes a pending source only where it published it. A source
    whose considered scope the published scope covers is deleted whole, and so
    is a `units` source once every unit it lists is published, since such a row
    covers exactly its units. Any other published source considered under a
    wider scope keeps the boundary rows whose families the published scope does
    not carry, its considered scope becomes the keys that remain unpublished,
    and it is marked `research_published`, since its research state is now
    published.
    """
    draft = read_draft(store, origin_id)
    published = set(draft.scope if scope is None else _scope(scope))
    sources = {entry.source for entry in provenance}
    consumed: list[str] = []
    for pending in draft.pending_sources:
        if pending.source_checkpoint not in sources:
            continue
        remaining = tuple(sorted(set(pending.scope) - published))
        unpublished = [
            unit
            for unit in pending.units
            if not _published_family(unit.unit.family, published)
        ]
        if not remaining or (pending.kind == "units" and not unpublished):
            consumed.append(pending.pending_source_id)
            continue
        store.set_sharing_pending_source_scope(
            pending.pending_source_id, remaining, research_published=True
        )
        store.delete_sharing_source_units(
            pending.pending_source_id,
            [
                {"family": unit.unit.family, "unit_id": unit.unit.unit_id}
                for unit in pending.units
                if _published_family(unit.unit.family, published)
            ],
        )
    store.delete_sharing_pending_sources(origin_id, consumed)
    store.set_sharing_draft_base(
        origin_id, checkpoint_id, base_scope=tuple(sorted(published))
    )
    return read_draft(store, origin_id)


def restore_drafts(
    store: Store, units: Sequence[Mapping[str, Any]]
) -> tuple[OriginDraft, ...]:
    """Recreate the other origins' drafts from `workspace_bookkeeping` units.

    The one operation that reads the family: restoring a workspace from a
    personal checkpoint. Each origin is recreated by identity with no folder
    bound, so the user reattaches its folder, and its base, selected scope and
    pending sources come back as the snapshot recorded them — including each
    consideration's `considered_at` and each disposition's `decided_at`, so the
    restored history orders a source's decisions against its consideration —
    with the considerations numbered after the rows the draft already holds, in
    the snapshot's order.
    Re-running over the same units is idempotent, so a recovery replay
    converges.
    """
    origin_ids: list[str] = []
    for payload in units:
        origin_id = str(payload["origin_id"]).strip()
        if not origin_id:
            raise ValidationError(
                "a workspace_bookkeeping unit carries its origin_id."
            )
        origin_ids.append(origin_id)
    with store.fenced_sharing_write(*origin_ids) as conn:
        for origin_id, payload in zip(origin_ids, units):
            _restore_draft(store, origin_id, payload, conn=conn)
        return tuple(
            read_draft(store, origin_id, conn=conn) for origin_id in origin_ids
        )


def write_bookkeeping_units(
    store: Store, units: Sequence[Mapping[str, Any]]
) -> None:
    """Write `workspace_bookkeeping` units' portable columns into ``store``'s
    sharing tables, as the units hold them.

    The sender's build of a checkpoint's database writes the family this way
    (sharing.md § `capture.py`), into a database whose sharing tables are empty:
    each origin with no folder bound, and each consideration's
    `consideration_seq` as the unit carries it, so the family's reader over the
    database reads back the units written. The machine-local columns take what
    their writers write, as a restore's do.
    """
    origin_ids = [str(payload["origin_id"]) for payload in units]
    with store.fenced_sharing_write(*origin_ids) as conn:
        for origin_id, payload in zip(origin_ids, units):
            _restore_draft(store, origin_id, payload, conn=conn, renumber=False)


def _restore_draft(
    store: Store,
    origin_id: str,
    payload: Mapping[str, Any],
    *,
    conn: sqlite3.Connection,
    renumber: bool = True,
) -> None:
    """Recreate one origin's draft from its `workspace_bookkeeping` unit.

    The unit's considerations are numbered after the rows the draft already
    holds for sources the unit does not carry, in the unit's order, so none
    ties with one of them and a replay numbers them the same way; without
    ``renumber`` each keeps the number the unit carries.
    """
    store.attach_sharing_origin(
        origin_id,
        label=str(payload.get("label") or origin_id),
        audience=str(payload["audience"]),
        format_version=int(payload["format_version"]),
        folder_path=None,
    )
    scope = _scope(payload.get("scope") or ())
    store.ensure_sharing_draft(origin_id, scope=scope)
    store.set_sharing_draft_scope(origin_id, scope)
    base = payload.get("base_checkpoint") or None
    store.set_sharing_draft_base(
        origin_id, base, base_scope=_scope(payload.get("base_scope") or ())
    )
    sources = payload.get("pending_sources") or ()
    carried = {str(source["source_checkpoint"]) for source in sources}
    after = max(
        (
            int(row["consideration_seq"])
            for row in store.list_sharing_pending_sources(origin_id, conn=conn)
            if str(row["source_checkpoint"]) not in carried
        ),
        default=0,
    )
    sequence = {
        str(source["source_checkpoint"]): after + place
        for place, source in enumerate(
            sorted(
                sources,
                key=lambda source: (
                    int(source["consideration_seq"]),
                    str(source["source_checkpoint"]),
                ),
            ),
            start=1,
        )
    }
    for source in sources:
        row = store.upsert_sharing_pending_source(
            origin_id,
            source_checkpoint=str(source["source_checkpoint"]),
            kind=str(source["kind"]),
            scope=_scope(source.get("scope") or ()),
            revisit=bool(source.get("revisit")),
            considered_at=source.get("considered_at") or None,
            consideration_seq=(
                sequence[str(source["source_checkpoint"])]
                if renumber
                else int(source["consideration_seq"])
            ),
            research_published=bool(source.get("research_published")),
        )
        source_units = source.get("units") or ()
        _write_dispositions(
            store,
            row["pending_source_id"],
            _dispositions_from_payload(source_units),
            decided_at={
                (str(unit["family"]), str(unit["unit_id"])): str(
                    unit["decided_at"]
                )
                for unit in source_units
                if unit.get("decided_at")
            },
        )


def refuse_while_publishing(store: Store, origin_id: str) -> None:
    """Refuse, now, what the fence would refuse at a write to this origin's draft.

    An attempt in `prepared`, `objects_written` or `published` has been
    confirmed against the draft as it stands and has not yet recorded its
    checkpoint as the base. Publishing the attempt finishes it; one not yet
    published can be abandoned. For a caller that refuses before work it will
    write later; the write itself meets the fence again in its own transaction.
    """
    with store.fenced_sharing_write(origin_id):
        pass


def open_origin(store: Store, origin_id: str) -> OriginStore:
    """The workspace's handle on an attached origin's bound folder.

    One handle per origin, bound folder and workspace in a process: the
    discovery watcher, the read routes and every operation in the process read
    the workspace's origin through it, and so share its verified objects and its
    settled arrival states. The handle persists what it verifies under the
    workspace's cache for the origin, so a later process starts from it. An attached origin with no folder bound on this machine is
    unavailable: its identity and history references are portable, its folder
    binding is not.
    """
    row = store.get_sharing_origin(origin_id)
    if row is None:
        raise NotFoundError(f"Sharing origin not found: {origin_id}")
    folder = row.get("folder_path")
    if not folder:
        raise OriginUnavailableError(
            f"Sharing origin {origin_id} has no folder bound on this machine."
        )
    # Imported here so the bookkeeping surface loads without the origin store,
    # which reads the folder and needs none of this module.
    from .origin import OriginStore

    root = Path(str(folder))
    workspace = store.paths.openphysics_dir
    key = (origin_id, str(root), str(workspace))
    with _HANDLES_LOCK:
        handle = _HANDLES.get(key)
        if handle is None:
            handle = OriginStore(
                root,
                verified=workspace
                / "sharing"
                / "cache"
                / origin_id
                / VERIFIED_RECORD_NAME,
            )
            _HANDLES[key] = handle
        return handle


# --- internals ------------------------------------------------------------


def _scope(
    scope: Sequence[str] | None, *, ceiling: Sequence[str] | None = None
) -> tuple[ScopeKey, ...]:
    """Validate and normalize a scope selection: sorted, deduplicated keys."""
    if not scope:
        return ()
    if isinstance(scope, str):
        scope = [scope]
    keys = sorted({str(key).strip() for key in scope if str(key).strip()})
    unknown = [key for key in keys if key not in SCOPE_KEYS]
    if unknown:
        raise ValidationError(f"unknown scope key(s): {unknown}")
    if ceiling is not None:
        refused = [key for key in keys if key not in set(ceiling)]
        if refused:
            raise ValidationError(
                f"scope key(s) outside this origin's ceiling: {refused}"
            )
    return tuple(keys)  # type: ignore[return-value]


def _intersection(
    considered: Sequence[str] | set[str], published: Sequence[str]
) -> tuple[ScopeKey, ...]:
    return tuple(sorted(set(considered) & set(published)))  # type: ignore[return-value]


def _published_family(family: str, published: set[str]) -> bool:
    """Whether a checkpoint published under `published` carries this family.

    A research-state family travels for every origin and has no scope key; an
    optional one travels only while its key is in the effective scope.
    """
    key = SCOPE_KEY_BY_FAMILY.get(family)
    return key is None or key in published


def _write_dispositions(
    store: Store,
    pending_source_id: str,
    units: Sequence[UnitDisposition],
    *,
    replace_events: bool = True,
    decided_at: Mapping[tuple[str, str], str] | None = None,
) -> None:
    """Write boundary rows and their identity events for one pending source.

    The boundary rows always merge on `(family, unit_id)` with the newer
    disposition winning. `replace_events` says what happens to the events
    inside those units: a restored draft's write replaces them, recreating what
    the checkpoint recorded; a consideration of the source and a Move Base's
    rewrite of a carried boundary merge them per member (rulings R11, R41).
    """
    if not units:
        return
    unknown = sorted(
        {
            unit.unit.family
            for unit in units
            if unit.unit.family not in CONTRIBUTION_UNIT_FAMILIES
        }
    )
    if unknown:
        raise ValidationError(
            f"not contribution-unit families: {unknown}"
        )
    stamps = decided_at or {}

    def _stamp(unit: UnitDisposition) -> str | None:
        return stamps.get((unit.unit.family, unit.unit.unit_id))

    store.merge_sharing_source_units(
        pending_source_id,
        [
            {
                "family": unit.unit.family,
                "unit_id": unit.unit.unit_id,
                "disposition": unit.disposition,
                "decided_at": _stamp(unit),
            }
            for unit in units
        ],
    )
    events = [
        {
            "unit_family": unit.unit.family,
            "unit_id": unit.unit.unit_id,
            "kind": event.kind,
            "member_family": event.member_family,
            "source_ref": event.source_ref,
            "local_ref": event.local_ref,
            "decision": event.decision,
            "decided_at": _stamp(unit),
        }
        for unit in units
        for event in unit.events
    ]
    if replace_events:
        store.replace_sharing_identity_events(
            pending_source_id,
            [
                {"unit_family": unit.unit.family, "unit_id": unit.unit.unit_id}
                for unit in units
            ],
            events,
        )
    else:
        store.merge_sharing_identity_events(pending_source_id, events)


def _rewrite_carried_boundaries(
    store: Store, draft: OriginDraft, carried: Sequence[UnitDisposition]
) -> None:
    """Rewrite each pending boundary that names a carried unit.

    A Move Base does not widen a source's boundary: only the units a pending
    source already named are rewritten, to the result the workspace now holds.
    Their identity events merge per member: the substitutions and removals a
    Pull recorded are the two facts a later comparison cannot recover.
    """
    by_ref = {(unit.unit.family, unit.unit.unit_id): unit for unit in carried}
    for pending in draft.pending_sources:
        named = [
            by_ref[(unit.unit.family, unit.unit.unit_id)]
            for unit in pending.units
            if (unit.unit.family, unit.unit.unit_id) in by_ref
        ]
        if named:
            _write_dispositions(
                store,
                pending.pending_source_id,
                named,
                replace_events=False,
            )


def _draft_from_row(
    store: Store, row: Mapping[str, Any], *, conn: sqlite3.Connection | None = None
) -> OriginDraft:
    origin_id = str(row["origin_id"])
    return OriginDraft(
        origin_id=origin_id,
        base_checkpoint=row["base_checkpoint"],
        scope=_scope_from_json(row["scope_json"]),
        base_scope=_scope_from_json(row["base_scope_json"]),
        pending_sources=tuple(
            _pending_from_row(store, pending, conn=conn)
            for pending in store.list_sharing_pending_sources(origin_id, conn=conn)
        ),
    )


def _pending_from_row(
    store: Store, row: Mapping[str, Any], *, conn: sqlite3.Connection | None = None
) -> PendingSource:
    pending_source_id = str(row["pending_source_id"])
    events: dict[tuple[str, str], list[IdentityEvent]] = {}
    for event in store.list_sharing_identity_events(pending_source_id, conn=conn):
        key = (str(event["unit_family"]), str(event["unit_id"]))
        events.setdefault(key, []).append(
            IdentityEvent(
                kind=event["kind"],
                member_family=str(event["member_family"]),
                source_ref=str(event["source_ref"]),
                local_ref=event["local_ref"],
                decision=event["decision"],
            )
        )
    units = tuple(
        UnitDisposition(
            unit=UnitRef(family=str(unit["family"]), unit_id=str(unit["unit_id"])),
            disposition=unit["disposition"],
            events=tuple(
                events.get((str(unit["family"]), str(unit["unit_id"])), ())
            ),
        )
        for unit in store.list_sharing_source_units(pending_source_id, conn=conn)
    )
    return PendingSource(
        pending_source_id=pending_source_id,
        source_checkpoint=str(row["source_checkpoint"]),
        kind=row["kind"],
        scope=_scope_from_json(row["scope_json"]),
        revisit=bool(row["revisit"]),
        considered_at=str(row["considered_at"]),
        units=units,
        research_published=bool(row["research_published"]),
        consideration_seq=int(row["consideration_seq"]),
    )


def _dispositions_from_payload(
    units: Sequence[Mapping[str, Any]],
) -> tuple[UnitDisposition, ...]:
    """Read a `workspace_bookkeeping` unit's dispositions back out."""
    return tuple(
        UnitDisposition(
            unit=UnitRef(
                family=str(unit["family"]), unit_id=str(unit["unit_id"])
            ),
            disposition=unit["disposition"],
            events=tuple(
                IdentityEvent(
                    kind=event["kind"],
                    member_family=str(event["member_family"]),
                    source_ref=str(event["source_ref"]),
                    local_ref=event.get("local_ref"),
                    decision=event.get("decision"),
                )
                for event in unit.get("events") or ()
            ),
        )
        for unit in units
    )


def _scope_from_json(value: str | None) -> tuple[ScopeKey, ...]:
    return stored_scope_keys(value)  # type: ignore[return-value]
