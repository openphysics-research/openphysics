"""Structured Diff over two comparable states.

A Diff compares two compatible logical states — the workspace, or a checkpoint
materialized into this installation's own schema — family by family, through the
same serializers a capture uses, so both sides are read through one interface
and in the one vocabulary the published families define. The result says, per
family, whether the two effective scopes let the family be compared at all, and
if so which units were added, removed or changed, and in which fields.

Comparison follows the design's section 9: stored text compares exactly, after
the normalization the application already applied when it stored it; an
unordered relationship compares as a set of portable identities; every other
list keeps its order, Stage product order among them; and the reconstructed
caches and machine-local values are absent from the published field lists in the
first place. An omitted category supplies no comparison value, so it yields no
addition and no removal.

`state_payloads` and `changed_fields` are also what `reconcile.py` plans over.

The sharing contract's § Diff and § Library API `diff.py` own these rules.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import ExitStack, nullcontext
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any, get_args

from ..errors import ValidationError
from ..project import ProjectPaths
from ..store import OpenPhysicsStore
from . import database, families
from .canonical import anchor_from_json, anchor_to_json, canonical_json, file_unit_id
from .capture import file_object_hash, root_members
from .families import change_event as _change_event
from .families import literature_entry as _literature
from .materialize import materialization_store, member_reader
from .types import (
    NO_PROGRESS,
    CaptureContext,
    ComparableState,
    DiffCoverage,
    DiffResult,
    FamilyDiff,
    FileDiff,
    Materialization,
    Progress,
    ScopeKey,
    UnitDiff,
    UnitRef,
)


__all__ = [
    "WORKSPACE_LABEL",
    "align_literature",
    "carrying_family",
    "changed_fields",
    "comparable_checkpoint",
    "comparable_workspace",
    "covers",
    "diff_states",
    "logical_family",
    "paper_overlaps",
    "paper_placements",
    "state_payloads",
]


#: The side label the workspace is named by.
WORKSPACE_LABEL = "workspace"

_SCOPE_KEYS: frozenset[str] = frozenset(get_args(ScopeKey))

#: The scope key no comparable state covers: the `workspace_bookkeeping`
#: family's units name the origin a capture is for, which a comparison has no
#: one of, and an incoming unit is never applied into a workspace.
_UNCOMPARED_KEYS: frozenset[str] = frozenset({"bookkeeping"})

#: The two families a paper sits in, by its build policy. A paper is one unit
#: across them (ruling R19), matched by any shared canonical identifier.
_LITERATURE_FAMILIES: tuple[str, ...] = tuple(_literature.FAMILY_BY_POLICY.values())

#: The family a paper's note files sit in, by the family the paper sits in.
_NOTE_FAMILY: Mapping[str, str] = {
    "literature_entry": "research_file",
    "restricted_literature_entry": "restricted_literature_file",
}

#: The families whose units are compared as one logical family's: a paper
#: whichever literature family holds it, and a note file whichever note family.
_LOGICAL: Mapping[str, str] = {
    "restricted_literature_entry": "literature_entry",
    "restricted_literature_file": "research_file",
}

#: A paper, one side: the literature family it sits in, and its identifiers.
Placement = tuple[str, Mapping[str, str]]

#: The marker a field absent from one payload compares as.
_ABSENT = object()

# Published trees contain JSON values; placements also contain tuples.
_IMMUTABLE_VALUES = (str, int, float, bool, type(None))


def _copy_published(value: Any) -> Any:
    """Own the mutable containers without copying immutable JSON leaves.

    Keys are published identities/field names. Unexpected non-JSON objects use
    the general copier, retaining isolation rather than sharing unchecked data.
    """
    kind = type(value)
    if kind in _IMMUTABLE_VALUES:
        return value
    if kind is dict:
        return {key: _copy_published(child) for key, child in value.items()}
    if kind is list:
        return [_copy_published(child) for child in value]
    if kind is tuple:
        return tuple(_copy_published(child) for child in value)
    return deepcopy(value)


def comparable_workspace(
    store: OpenPhysicsStore, paths: ProjectPaths, scope: Sequence[ScopeKey]
) -> ComparableState:
    """The live workspace as one side of a comparison, under ``scope``."""
    return ComparableState(
        label=WORKSPACE_LABEL,
        context=CaptureContext(store=store, paths=paths, scope=_comparable_scope(scope)),
    )


def comparable_checkpoint(
    materialization: Materialization, scope: Sequence[ScopeKey]
) -> ComparableState:
    """A materialized checkpoint as one side of a comparison.

    The store is opened on the materialization's own database, holding its lease
    while it reads, so every unit family's serializer reads it exactly as it
    reads a workspace; its files are read from the origin the materialization
    was copied from, by the hashes its database names. The effective scope is
    ``scope`` within the checkpoint's own: the materialization holds nothing the
    checkpoint did not carry. Each read of the side is done in
    `database.local_read`, in the materialization's directory.
    """
    checkpoint = materialization.checkpoint
    store = materialization_store(Path(materialization.root))
    paths = store.paths
    held = set(checkpoint.manifest.scope)
    effective = tuple(key for key in _comparable_scope(scope) if key in held)
    return ComparableState(
        label=f"{checkpoint.manifest.origin}:{checkpoint.checkpoint_id}",
        context=CaptureContext(store=store, paths=paths, scope=effective),
        checkpoint=checkpoint,
        origin=materialization.origin,
    )


def diff_states(
    left: ComparableState, right: ComparableState, *, progress: Progress = NO_PROGRESS
) -> DiffResult:
    """Compare two states family by family; `added` is what ``right`` has more.

    A unit compares only where both scopes cover every family carrying it on
    either side; a paper and its note files are one unit whichever literature
    family holds them, reported under the family the side it is reported from
    holds it in. Reports `comparing`.
    """
    with ExitStack() as reading:
        for state in (left, right):
            reading.enter_context(_installation_read(state))
        return _diff_states(left, right, progress=progress)


def _diff_states(
    left: ComparableState, right: ComparableState, *, progress: Progress,
) -> DiffResult:
    progress.stage("comparing")
    left_papers = paper_placements(left)
    left_payloads = _state_payloads(left)
    remapped: dict[tuple[str, str], UnitRef] = {}
    right_payloads, right_papers = align_literature(
        left_papers, _state_payloads(right), paper_placements(right), remapped=remapped
    )
    before_all, after_all = _merged(left_payloads), _merged(right_payloads)
    sides = (
        (before_all, left_papers, left.context.scope),
        (after_all, right_papers, right.context.scope),
    )
    found: dict[str, dict[str, list[Any]]] = {}
    side_units: dict[tuple[str, str], tuple[UnitRef | None, UnitRef | None]] = {}
    for name in families.FAMILY_REGISTRY:
        if name in _LOGICAL:
            continue
        before = before_all.get(name, {})
        after = after_all.get(name, {})
        for key in sorted(before.keys() | after.keys()):
            mine, theirs = before.get(key), after.get(key)
            if not _compares(name, key, sides):
                continue
            if mine is None:
                real = _real_family(name, key, theirs, right_papers)
                entry = _entry(real, key, theirs)
                found.setdefault(real, _empty())["added"].append(entry)
            elif theirs is None:
                real = _real_family(name, key, mine, left_papers)
                entry = _entry(real, key, mine)
                found.setdefault(real, _empty())["removed"].append(entry)
            else:
                fields = changed_fields(name, mine, theirs)
                if not fields:
                    continue
                real = _real_family(name, key, theirs, right_papers)
                entry = (
                    _file_diff(real, theirs)
                    if families.SHAPE_BY_FAMILY[real] == "file"
                    else UnitDiff(unit=UnitRef(real, key), fields=fields)
                )
                found.setdefault(real, _empty())["changed"].append(entry)
            displayed = UnitRef(*_entry_ref(entry))
            left_ref = (UnitRef(_real_family(name, key, mine, left_papers), key)
                        if mine is not None else None)
            right_family = _real_family(name, key, theirs, right_papers)
            right_ref = (remapped.get((right_family, key), UnitRef(right_family, key))
                         if theirs is not None else None)
            left_ref = left_ref if left_ref != displayed else None
            right_ref = right_ref if right_ref != displayed else None
            if left_ref is not None or right_ref is not None:
                side_units[(displayed.family, displayed.unit_id)] = (left_ref, right_ref)
    result: dict[str, FamilyDiff] = {}
    for name in families.FAMILY_REGISTRY:
        coverage = _coverage(name, left.context.scope, right.context.scope)
        entries = found.get(name, _empty())
        result[name] = FamilyDiff(
            family=name,
            coverage=coverage,
            added=tuple(entries["added"]),
            removed=tuple(entries["removed"]),
            changed=tuple(entries["changed"]),
        )
    return DiffResult(
        left=left.label,
        right=right.label,
        families=result,
        names=_entry_names(found, before_all, after_all),
        side_units=side_units,
    )


def _entry_names(
    found: Mapping[str, Mapping[str, Sequence[Any]]],
    before: Mapping[str, Mapping[str, Mapping[str, Any]]],
    after: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> dict[tuple[str, str], str]:
    """Each entry's display name: one ``after`` holds as it holds it, a removed
    one as ``before`` does, a unit it names read from the same side first."""

    def reader(first: Mapping[str, Mapping[str, Mapping[str, Any]]],
               then: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> families.NameRead:
        def read(family: str, unit_id: str) -> Mapping[str, Any] | None:
            logical = logical_family(family)
            return (first.get(logical) or {}).get(unit_id) or (then.get(logical) or {}).get(unit_id)
        return read

    names: dict[tuple[str, str], str] = {}
    for family, entries in found.items():
        for kind, listed in entries.items():
            read = reader(before, after) if kind == "removed" else reader(after, before)
            for entry in listed:
                ref = _entry_ref(entry)
                names[ref] = families.display_name(ref[0], ref[1], read)
    return names


def _entry_ref(entry: UnitRef | UnitDiff | FileDiff) -> tuple[str, str]:
    """An entry's family and identity, a file's identity its file unit id."""
    if isinstance(entry, FileDiff):
        return entry.family, file_unit_id(entry.anchor, entry.path)
    if isinstance(entry, UnitDiff):
        return entry.unit.family, entry.unit.unit_id
    return entry.family, entry.unit_id


class _Payloads(dict[str, dict[str, dict[str, Any]]]):
    """Canonical payloads and the workspace member sizes observed while hashing."""

    def __init__(self) -> None:
        super().__init__()
        self.member_sizes: dict[str, int] = {}


class StateReads:
    """Family reads shared by the roles of one comparison attempt.

    Create a new instance for every signed build, including a retry. Workspace
    reads are reusable only within that attempt; checkpoint reads are bound to
    their actual materialization path and containing origin, not just their id.
    Owned results are copied so alignment, overlap extraction, or a caller's
    edits cannot alter another role's raw data. Internal digest and closure
    readers borrow the raw tree without changing it.
    """

    def __init__(self) -> None:
        self._payloads: dict[tuple[Any, ...], _Payloads] = {}
        self._papers: dict[tuple[Any, ...], dict[str, Placement]] = {}
        self._folders: dict[tuple[Any, ...], dict[str, str]] = {}

    @staticmethod
    def _key(state: ComparableState) -> tuple[Any, ...]:
        context = state.context
        checkpoint = state.checkpoint
        return (
            context.store.paths.db_path.resolve(),
            context.paths.root.resolve(),
            None if state.origin is None else state.origin.root.resolve(),
            None if checkpoint is None else checkpoint.manifest.origin,
            None if checkpoint is None else checkpoint.checkpoint_id,
            context.origin_id,
            tuple(sorted(set(context.scope))),
        )

    def _load(self, state: ComparableState) -> tuple[Any, ...]:
        key = self._key(state)
        if key not in self._payloads:
            with _installation_read(state):
                payloads = _state_payloads(state)
                papers = paper_placements(state)
                folders = _paper_folders(state)
            # Publish the complete read only after all its readers succeeded.
            self._payloads[key] = payloads
            self._papers[key] = papers
            self._folders[key] = folders
        return key

    def payloads(self, state: ComparableState) -> dict[str, dict[str, dict[str, Any]]]:
        key = self._load(state)
        return _copy_published(self._payloads[key])

    def borrow_payloads(
        self, state: ComparableState
    ) -> Mapping[str, Mapping[str, Mapping[str, Any]]]:
        """Borrow payloads for internal readers that never mutate their contents.

        Reconciliation uses `payloads` to own its data. This view is only for
        canonical serialization/digests, and is never returned in a plan.
        """
        return self._payloads[self._load(state)]

    def papers(self, state: ComparableState) -> dict[str, Placement]:
        key = self._load(state)
        return _copy_published(self._papers[key])

    def folders(self, state: ComparableState) -> dict[str, str]:
        key = self._load(state)
        return dict(self._folders[key])

    def member_sizes(self, state: ComparableState) -> dict[str, int]:
        return dict(self._payloads[self._load(state)].member_sizes)


def state_payloads(state: ComparableState) -> dict[str, dict[str, dict[str, Any]]]:
    """Every payload one side holds, per family its scope covers.

    Units are read inside one read transaction. A unit family's payloads are its
    serializer's, by identity; a file family's are `{anchor, path, object}` by
    file unit id; a directory family's are its published object by unit id. On
    the workspace side every file and directory family's plans are read in that
    transaction and the files are hashed after it, as a capture reads them; on
    a materialized side they are its database's file and member rows, a member's
    object read from the side's origin where a family's field needs it.
    """
    with _installation_read(state):
        return _state_payloads(state)


def _installation_read(state: ComparableState):
    with _side_read(state):
        state.context.store.ensure_import_ids()
    if state.checkpoint is not None:
        return nullcontext()
    from .capture import stable_install_read

    return stable_install_read(state.context.store)


def _side_read(state: ComparableState) -> Any:
    """The block a read of one side is done in: a materialized side's in its
    own directory (`database.local_read`), so a local failure there refuses
    the read as the checkpoint's copy; none for the workspace, whose failures
    leave as they come."""
    if state.checkpoint is None:
        return nullcontext()
    return database.local_read(state.context.paths.root)


def _state_payloads(state: ComparableState) -> _Payloads:
    with _side_read(state):
        return _read_payloads(state)


def _read_payloads(state: ComparableState) -> _Payloads:
    context = state.context
    payloads = _Payloads()
    file_plans: list[tuple[str, Any]] = []
    directory_plans: list[tuple[str, Any]] = []
    with context.store.read_transaction() as connection:
        reading = replace(context, connection=connection)
        placed: list[str] = []
        for name, family in families.FAMILY_REGISTRY.items():
            if not covers(name, reading.scope):
                continue
            payloads[name] = {}
            if family.shape == "unit":
                for unit_id in family.unit_ids(reading):
                    payloads[name][unit_id] = dict(family.serialize(reading, unit_id))
            elif state.checkpoint is not None:
                placed.append(name)
            elif family.shape == "file":
                file_plans.extend((name, plan) for plan in family.plans(reading))
            else:
                directory_plans.extend((name, plan) for plan in family.plans(reading))
        if state.checkpoint is not None:
            if state.origin is None:
                raise ValidationError(
                    "a materialized side reads its files from its origin; this one names none"
                )
            payloads.update(
                database.published_payloads(reading, member_reader(state.origin), placed)
            )
            return payloads
    root = context.paths.root
    for name, plan in file_plans:
        payloads[name][file_unit_id(plan.anchor, plan.path)] = {
            "anchor": anchor_to_json(plan.anchor),
            "path": plan.path,
            "object": _file_hash(root / plan.source),
        }
    for name, plan in directory_plans:
        payload = dict(plan.fields)
        members = _listing(
            root / plan.source,
            families.FAMILY_REGISTRY[name].root_is_file(plan.fields),
        )
        payload["entries"] = [[path, digest] for path, digest, _ in members]
        payloads.member_sizes.update((digest, size) for _, digest, size in members)
        payloads[name][plan.unit_id] = payload
    return payloads


def paper_placements(state: ComparableState) -> dict[str, Placement]:
    """Every paper the side's store holds, whatever its scope, by citation identity.

    A workspace holds papers its scope omits; knowing where one sits is what
    keeps a side whose scope omits that family from making a claim about it. A
    materialization holds only what its checkpoint carried.
    """
    context = state.context
    placements: dict[str, Placement] = {}
    with _side_read(state), context.store.read_transaction() as connection:
        reading = replace(context, connection=connection)
        for name in _LITERATURE_FAMILIES:
            family = families.FAMILY_REGISTRY.get(name)
            if family is None:
                continue
            for unit_id in family.unit_ids(reading):
                payload = family.serialize(reading, unit_id)
                placements[unit_id] = (name, dict(payload.get("identifiers") or {}))
    return placements


def _paper_folders(state: ComparableState) -> dict[str, str]:
    """Each projection folder the side's store holds, with its paper's identity."""
    context = state.context
    folders: dict[str, str] = {}
    with _side_read(state), context.store.read_transaction() as connection:
        reading = replace(context, connection=connection)
        for policy in ("buildable", "do_not_build"):
            for paper in _literature.papers_with_policy(reading, policy):
                if paper.get("folder"):
                    folders[str(paper["folder"])] = _literature.citation_identity(paper)
    return folders


def changed_fields(
    family: str, left: Mapping[str, Any], right: Mapping[str, Any]
) -> tuple[str, ...]:
    """The fields in which two payloads of ``family`` differ.

    A top-level field the family classifies `live` whose value is a list is a
    relationship and compares as a set; every other value compares exactly.
    """
    relationships = _relationship_fields(family)
    return tuple(
        name
        for name in sorted(set(left) | set(right))
        if _comparable(name, left.get(name, _ABSENT), relationships)
        != _comparable(name, right.get(name, _ABSENT), relationships)
    )


def align_literature(
    reference_papers: Mapping[str, Placement],
    payloads: Mapping[str, Mapping[str, Mapping[str, Any]]],
    papers: Mapping[str, Placement],
    *, remapped: dict[tuple[str, str], UnitRef] | None = None,
) -> tuple[dict[str, dict[str, dict[str, Any]]], dict[str, Placement]]:
    """One side's payloads and placements, its papers under the reference's identities.

    A paper sharing any canonical identifier with exactly one reference paper
    is that paper, whichever literature family holds it on either side, if no
    other paper of the side shares identifiers with that reference paper: the
    match is one to one
    The files under its `paper_dir` anchor and the change events about it follow
    its identity. When supplied, `remapped` records the native paper and file
    references for moves that actually happened, keyed by aligned family and
    identity; callers can use those references to read each side's original.
    """
    renamed = {
        identity: match
        for identity, match in _one_to_one(reference_papers, papers)[1].items()
        if identity != match
    }
    aligned: dict[str, dict[str, dict[str, Any]]] = {
        name: dict(units) for name, units in payloads.items()
    }
    placed = {renamed.get(identity, identity): value for identity, value in papers.items()}
    if not renamed:
        return aligned, placed
    for name in _LITERATURE_FAMILIES:
        units = aligned.get(name)
        for old, new in renamed.items():
            if units is not None and old in units and new not in units:
                units[new] = units.pop(old)
                if remapped is not None:
                    remapped[(name, new)] = UnitRef(name, old)
    for name in _NOTE_FAMILY.values():
        units = aligned.get(name) or {}
        for unit_id in sorted(units):
            payload = units[unit_id]
            anchor = payload.get("anchor") or {}
            if anchor.get("kind") != "paper_dir" or anchor.get("paper") not in renamed:
                continue
            moved = dict(anchor, paper=renamed[anchor["paper"]])
            new_id = file_unit_id(anchor_from_json(moved), payload["path"])
            if new_id not in units:
                del units[unit_id]
                units[new_id] = dict(payload, anchor=moved)
                if remapped is not None:
                    remapped[(name, new_id)] = UnitRef(name, unit_id)
    events = aligned.get("change_event") or {}
    for unit_id, payload in list(events.items()):
        if payload.get("target_kind") == "paper" and payload.get("target") in renamed:
            events[unit_id] = dict(payload, target=renamed[payload["target"]])
    return aligned, placed


def paper_overlaps(
    reference_papers: Mapping[str, Placement], papers: Mapping[str, Placement]
) -> dict[str, tuple[str, ...]]:
    """Each paper of one side that shares a canonical identifier with a reference
    paper without matching it one to one, with the reference papers it shares
    identifiers with, sorted (ruling R54).

    A paper whose own citation identity is a reference paper's overlaps it where
    the match is not one to one, as any other paper does.
    """
    found, matched = _one_to_one(reference_papers, papers)
    return {
        identity: tuple(sorted(references))
        for identity, references in sorted(found.items())
        if references and identity not in matched
    }


def carrying_family(
    family: str,
    unit_id: str,
    payload: Mapping[str, Any],
    papers: Mapping[str, Placement],
    *,
    held: bool = True,
) -> str | None:
    """The family that carries a unit on one side, whose scope key gates it there.

    A paper's is its literature family by its build policy there, and a note
    file's the note family of its paper there. A change event's is the family
    carrying its subject: the graph and the Goals
    always travel, a paper row with its paper's family, and a `config` row with
    the settings family of its leaf. Every other unit's is its own family. On a
    side that does not hold the unit, only a paper that side places answers.
    """
    if family in _LITERATURE_FAMILIES:
        if held:
            return _literature.FAMILY_BY_POLICY.get(
                payload.get("build_policy"), "literature_entry"
            )
        placed = papers.get(unit_id)
        return None if placed is None else placed[0]
    if family in _NOTE_FAMILY.values():
        anchor = payload.get("anchor") or {}
        placed = papers.get(anchor.get("paper")) if anchor.get("kind") == "paper_dir" else None
        if placed is not None:
            return _NOTE_FAMILY[placed[0]]
        return family if held else None
    if family == "change_event":
        kind = payload.get("target_kind")
        if kind != "paper" and not held:
            return None
        placed = papers.get(payload.get("target")) if kind == "paper" else None
        return _change_event.subject_family(
            kind, payload.get("target"), None if placed is None else placed[0]
        )
    return family if held else None


def logical_family(family: str) -> str:
    """The family a unit is compared under: a paper's and a note file's pair as one."""
    return _LOGICAL.get(family, family)


def covers(family: str, scope: Sequence[str]) -> bool:
    """Whether a side under ``scope`` carries ``family`` at all."""
    key = families.SCOPE_KEY_BY_FAMILY.get(family)
    if key is None:
        return True
    return key in scope and key not in _UNCOMPARED_KEYS


# --- internals ------------------------------------------------------------


def _comparable_scope(scope: Sequence[str]) -> tuple[ScopeKey, ...]:
    keys = sorted({str(key) for key in scope})
    unknown = [key for key in keys if key not in _SCOPE_KEYS]
    if unknown:
        raise ValidationError(f"unknown scope key(s): {unknown}")
    return tuple(key for key in keys if key not in _UNCOMPARED_KEYS)  # type: ignore[misc]


def _coverage(
    family: str, left: Sequence[str], right: Sequence[str]
) -> DiffCoverage:
    in_left = covers(family, left)
    in_right = covers(family, right)
    if in_left and in_right:
        return "compared"
    if in_left:
        return "omitted_right"
    if in_right:
        return "omitted_left"
    return "omitted_both"


def _relationship_fields(family: str) -> frozenset[str]:
    """The family's top-level `live` fields: those whose list value is a set."""
    references = getattr(families.family_for(family), "references", None) or {}
    return frozenset(
        name
        for name, kind in references.items()
        if kind == "live" and "." not in name and "[" not in name
    )


def _comparable(name: str, value: Any, relationships: frozenset[str]) -> Any:
    if value is _ABSENT:
        return ("absent",)
    if name in relationships and isinstance(value, list):
        return ("set", tuple(sorted({canonical_json(item) for item in value})))
    return ("value", canonical_json(value))


def _one_to_one(
    reference_papers: Mapping[str, Placement], papers: Mapping[str, Placement]
) -> tuple[dict[str, set[str]], dict[str, str]]:
    """The reference papers each paper of the side shares identifiers with, and
    the side's papers matched one to one, each with its reference paper.

    A match is one to one where the paper shares identifiers with exactly that
    reference paper and no other paper of the side shares identifiers with it
    (ruling R45). A paper keyed by a reference paper's identity is matched only
    to that paper.
    """
    by_identifier: dict[tuple[str, str], str] = {}
    for identity, (_, identifiers) in reference_papers.items():
        for pair in _identifier_pairs(identifiers):
            by_identifier.setdefault(pair, identity)
    found: dict[str, set[str]] = {}
    sharers: dict[str, set[str]] = {}
    for identity, (_, identifiers) in papers.items():
        references = {
            by_identifier[pair] for pair in _identifier_pairs(identifiers) if pair in by_identifier
        }
        found[identity] = references
        for reference in references:
            sharers.setdefault(reference, set()).add(identity)
    matched: dict[str, str] = {}
    for identity, references in sorted(found.items()):
        if len(references) != 1:
            continue
        (match,) = references
        if sharers[match] == {identity} and (identity not in reference_papers or identity == match):
            matched[identity] = match
    return found, matched


def _identifier_pairs(identifiers: Mapping[str, Any]) -> list[tuple[str, str]]:
    """A paper's canonical identifiers, as `(column, value)` pairs."""
    return [
        (column, str(identifiers[column]))
        for column, _ in _literature.IDENTITY_KINDS
        if identifiers.get(column) not in (None, "")
    ]


def _merged(
    payloads: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> dict[str, dict[str, Mapping[str, Any]]]:
    """A side's payloads with each paired family folded into its logical one."""
    merged: dict[str, dict[str, Mapping[str, Any]]] = {}
    for name, units in payloads.items():
        merged.setdefault(logical_family(name), {}).update(units)
    return merged


def _compares(
    family: str,
    key: str,
    sides: Sequence[tuple[Mapping[str, Mapping[str, Mapping[str, Any]]], Mapping[str, Placement], Sequence[str]]],
) -> bool:
    """Whether every side's scope covers every family carrying the unit anywhere."""
    holder = next(
        (units.get(family, {}).get(key) for units, _, _ in sides if units.get(family, {}).get(key) is not None),
        None,
    ) or {}
    carriers = set()
    for units, papers, _ in sides:
        payload = units.get(family, {}).get(key)
        carrier = carrying_family(
            family, key, payload if payload is not None else holder, papers, held=payload is not None
        )
        if carrier is not None:
            carriers.add(carrier)
    return all(covers(carrier, scope) for _, _, scope in sides for carrier in carriers)


def _real_family(
    family: str, key: str, payload: Mapping[str, Any] | None, papers: Mapping[str, Placement]
) -> str:
    """The published family a logical unit is held in on one side."""
    if family not in {"literature_entry", "research_file"} or payload is None:
        return family
    return carrying_family(family, key, payload, papers) or family


def _empty() -> dict[str, list[Any]]:
    return {"added": [], "removed": [], "changed": []}


def _entry(family: str, key: str, payload: Mapping[str, Any]) -> UnitRef | FileDiff:
    if families.SHAPE_BY_FAMILY[family] == "file":
        return _file_diff(family, payload)
    return UnitRef(family, key)


def _file_diff(family: str, payload: Mapping[str, Any]) -> FileDiff:
    return FileDiff(
        family=family,
        anchor=anchor_from_json(payload["anchor"]),
        path=str(payload["path"]),
    )


def _file_hash(path: Path) -> str:
    """A file's object hash, read as a capture reads it."""
    return file_object_hash(path)


def _listing(root: Path, file_root: bool) -> list[tuple[str, str, int]]:
    """A root's member listing and sizes from the same capture read."""
    return root_members(root, file_root=file_root)
