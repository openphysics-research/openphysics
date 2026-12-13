"""Reconciliation planning: the proposed result of a Pull or a Move Base.

A plan compares the workspace with the incoming sides — every checkpoint a Pull
takes, or the target of a Move Base — through the payloads `diff.py` reads, and
proposes the integrated result: which side each divergent unit takes, which
alternatives are kept both and under which fresh identities, which recognized
removals are kept or deleted, how colliding labels are disambiguated, and which
review state, lock, concerns and non-ordered values each node and Goal carries
now. Every decision the preview offers is a `Choice` under a stable id, and
`apply_choices` resolves the plan again under the answers given.

The defaults follow the design's section 10, item 3: an authored unit the
incoming side left as its comparison state had it keeps the workspace's
treatment; one only the incoming side changed offers that update; one both sides
changed offers the conflicting alternatives; distinct contributions union; a
newly proposed removal takes the keep-but-flag versus deletion decision. The
unit of each decision is the authored unit its meaning binds together (item 2):
a node's scientific statement, apart from its relationships and its metadata.
Trust selection runs over the participating copies only (section 7, ruling R5).

Before any unit is decided, every side — each incoming checkpoint and each
comparison state — is aligned to the workspace's lineages through its own
history (ruling R36): how it and the workspace hold the members of the
checkpoints the draft covers, as `history.held_identities` answers, says which
of its units continues which local unit, and a unit standing at a local
identity whose lineage it does not continue takes a fresh identity by the
keep-both rule.

A Move Base (ruling R10) adopts the target and carries the local work: the
carried contribution units, and every recognized removal relative to the base,
which is decided as a removal rather than lost to adoption.

The plan is what the preview shows and what the install writes: its `writes`
are published payloads under their resulting identities, with live references
remapped, and its `deletions` the units the result drops. `dispositions_for`
rolls it up into the contribution-unit dispositions the draft records.

The sharing contract's § Reconciliation, § Identity and labels, § Trust
selection and § Library API `reconcile.py` own these rules.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Any, Literal, get_args

from ..common import normalize_draft_handle, normalize_label
from ..errors import NotFoundError, ValidationError
from ..store._internal import new_uid
from ..vocab import REVIEW_STATE
from ..store.changelog import FLAG_CASCADE_OPERATIONS, flag_cascade_json, flag_cascade_payload
from . import families
from .families import change_event as _change_event
from .families import literature_entry as _literature_entry
from .families import record_directory as _record_directory
from .families.product_judgment import product_subject
from .canonical import (
    anchor_from_json,
    anchor_to_json,
    canonical_json,
    file_unit_id,
    is_import_id,
    parse_file_unit_id,
)
from .diff import (
    StateReads,
    WORKSPACE_LABEL,
    align_literature,
    carrying_family,
    changed_fields,
    covers,
    logical_family,
    paper_overlaps,
)
from .renames import rename_form
from .types import (
    NO_PROGRESS,
    Choice,
    ChoiceKind,
    ComparableState,
    ComparisonStates,
    FileAnchor,
    HeldIdentities,
    Holding,
    IdentityEvent,
    Progress,
    ReconciliationPlan,
    TrustPolicy,
    UnitDisposition,
    UnitRef,
)



__all__ = [
    "PlanNames",
    "inspect_choice",
    "apply_choices",
    "dispositions_for",
    "plan_move_base",
    "plan_names",
    "plan_pull",
]


# --- vocabulary -----------------------------------------------------------

WORKSPACE = WORKSPACE_LABEL
KEEP_BOTH = "keep_both"
KEPT_FLAGGED = "kept_flagged"
DELETED = "deleted"
SUFFIX = "suffix"
INCLUDE = "include"
EXCLUDE = "exclude"

_POLICIES: frozenset[str] = frozenset(get_args(TrustPolicy))

#: The families a `keep_both` can be offered for: a node takes a fresh uid, a
#: file or a directory a deterministic rename (design section 5 and 9). A
#: file's offer is `_offers_keep_both`'s.
_KEEP_BOTH_FAMILIES: frozenset[str] = frozenset(
    {"node"}
    | {name for name, shape in families.SHAPE_BY_FAMILY.items() if shape != "unit"}
)

#: The checkpoint prefix the offer renames a file under, which may be any eight
#: characters, since what a family carries does not depend on them.
_ANY_C8 = "0" * 8


def _offers_keep_both(family: str, published: Iterable[tuple[FileAnchor, str]]) -> bool:
    """Whether a `unit:` choice over a unit of ``family`` offers `keep_both`.

    A node and a directory always offer it. A file offers it only where the
    family it is keyed under carries, under each proposing side's anchor, the
    deterministic rename of the path that side published it at, the path a
    kept copy is installed at (`_copy`), so that the kept copy is a file a
    family carries (sharing.md, § Keep-both, removals and support).
    ``published`` holds one `(anchor, path)` per proposing side, read only for
    a file.
    """
    if family not in _KEEP_BOTH_FAMILIES:
        return False
    if families.SHAPE_BY_FAMILY[family] != "file":
        return True
    carrier = families.family_for(family)
    return all(
        carrier.carries(anchor, rename_form(path, _ANY_C8, whole=False))
        for anchor, path in published
    )


#: The prefix a fresh identity is minted under, per keep-both unit family.
_MINTED_PREFIX: Mapping[str, str] = {"node": "node", "stage": "stage", "imported_material": "imp"}

#: The field a keep-both copy's fresh identity is written to.
_IDENTITY_FIELD: Mapping[str, str] = {"node": "uid", "stage": "uid", "imported_material": "import_id"}

#: The evidence units that follow a node a `support: include` brings back
#: (ruling R21): its annotations, provenance, flag history and review judgments.
_EVIDENCE: tuple[str, ...] = (
    "node_annotation",
    "node_provenance",
    "flag_event",
    "node_review_judgment",
)

#: The families whose units a paired family's are compared as one with.
_PAIRED: frozenset[str] = frozenset({"restricted_literature_entry", "restricted_literature_file"})


@dataclass(frozen=True)
class _Group:
    """Fields decided together, and how.

    `main` is the unit's authored statement, decided by the `unit:` choice;
    `field` one metadata field; `relationship` an unordered set of references,
    merged element by element; `ordered` an ordered membership merged the same
    way; `non_ordered` a current assessment; `counter` a revision counter, which
    takes the larger value. `passive` fields follow the group's selection.
    """

    name: str
    mode: str
    fields: tuple[str, ...]
    passive: tuple[str, ...] = ()


#: The groups of the families whose meaning splits them (sharing.md, § Default
#: treatment). A field no group names is decided by `_REST_MODE`.
_GROUPS: Mapping[str, tuple[_Group, ...]] = {
    "node": (
        _Group(
            "content",
            "main",
            ("content", "description", "variables_introduced", "variables_used", "assumptions"),
            passive=("created_at", "created_by", "updated_at", "author_user"),
        ),
        _Group("dependencies", "relationship", ("dependencies",)),
        _Group("tags", "relationship", ("tags",)),
        _Group("kind", "field", ("kind",), passive=("status_changed_at", "status_changed_by")),
    ),
    "goal": (
        _Group(
            "definition",
            "main",
            (
                "label",
                "type",
                "deliverables",
                "suggested_stages",
                "suggested_nodes",
                "suggested_artifacts",
                "one_off_instructions",
                "make_plan_if_none_present",
            ),
            passive=("author_user", "created_at", "last_modified_at"),
        ),
        _Group("state", "non_ordered", ("state",)),
        _Group("revision", "counter", ("revision",)),
        _Group("dependencies", "relationship", ("dependencies",)),
    ),
    "stage": (
        _Group(
            "resolution",
            "non_ordered",
            ("resolution_state", "resolved_by"),
            passive=("resolved_at", "resolution_note", "updated_at"),
        ),
        _Group("products", "ordered", ("products",)),
    ),
    "cluster_node": (_Group("members", "relationship", ("members",)),),
    # A paper is one unit whichever literature family holds it, and its build
    # policy a non-ordered value (ruling R19).
    "literature_entry": (_Group("build_policy", "non_ordered", ("build_policy",)),),
    "communication": (_Group("provenance_ids", "relationship", ("provenance_ids",)),),
}

#: How the fields no group names are decided: each as its own `field:` choice,
#: or together as the unit's `main` statement.
_REST_MODE: Mapping[str, str] = {"node": "field", "stage": "field"}

#: The live node references a payload carries, per family, as paths: `name` a
#: scalar, `name[]` a list of identities, `name[].sub` a key of each list
#: element. `change_event.target` is a node reference on a `node` row only.
_NODE_REFERENCES: Mapping[str, tuple[str, ...]] = {
    "node": ("dependencies[]",),
    "node_assessment": ("node",),
    "node_annotation": ("node",),
    "node_provenance": ("node",),
    "flag_event": ("node", "source_node"),
    "node_review_judgment": ("node",),
    "product_judgment": ("node",),
    "stage": ("prenode", "products[].node"),
    "node_edit_proposal": ("subject",),
    "change_event": ("node",),
    "cluster_node": ("members[]",),
    "presentation_state": ("layout[].node",),
}

def _list_references(paths: Sequence[str]) -> tuple[tuple[str, str | None], ...]:
    """The list paths among ``paths`` (`name[]`, `name[].sub`) as `(name, sub)`."""
    found: list[tuple[str, str | None]] = []
    for path in paths:
        name, list_marker, sub = path.partition("[]")
        if list_marker:
            found.append((name, sub.lstrip(".") or None))
    return tuple(found)


#: The list references of `_NODE_REFERENCES`, per family: each list field, with
#: the key naming the node in each element where the elements are records, and
#: `None` where each element is a node uid.
_NODE_LIST_REFERENCES: Mapping[str, tuple[tuple[str, str | None], ...]] = {
    family: _list_references(paths)
    for family, paths in _NODE_REFERENCES.items()
    if _list_references(paths)
}

#: A family whose units follow a subject unit: `(subject family, payload field)`.
#: A follower the same source adds or removes together with its subject takes
#: its subject's decision rather than one of its own.
_FOLLOWS: Mapping[str, tuple[str, str]] = {
    "node_annotation": ("node", "node"),
    "node_provenance": ("node", "node"),
    "flag_event": ("node", "node"),
    "node_review_judgment": ("node", "node"),
    "node_edit_proposal": ("node", "subject"),
    "product_judgment": ("node", "node"),
    "stage": ("goal", "target"),
    "communication": ("goal", "target"),
    "goal_edit_proposal": ("goal", "goal"),
    "cluster_node": ("cluster_graph", "graph"),
}

#: A Goal removal carries its nodes as well: scientific nodes are reconciled one
#: by one inside a Goal, but a Goal the incoming side removed takes them with it.
_REMOVAL_FOLLOWS: Mapping[str, tuple[str, str]] = {"node": ("goal", "target")}

#: The name each label-constrained family must keep unique, by payload field.
_LABEL_FIELDS: Mapping[str, str] = {
    "goal": "label",
    "node": "label",
    "stage": "handle",
    "cluster_graph": "cluster_graph_id",
    "cluster_node": "cluster_id",
}

#: The fields whose referenced unit a written unit requires in the result.
_REQUIRED: Mapping[str, tuple[tuple[str, str], ...]] = {
    "node": (("dependencies", "node"), ("target", "goal")),
    "stage": (("target", "goal"),),
}

#: The concern a node takes when the operation itself raises one: both kept
#: alternatives, and a node kept against a removal. Each is the node's flag
#: reason, read in the inbox and by the roles that resolve flags.
_CONCERN_REASONS: Mapping[str, str] = {
    "alternative": "sharing kept both versions of this node; merge them or delete one, then clear the flag",
    "removal": (
        "sharing kept this node after an incoming checkpoint removed it; "
        "clear the flag to keep it, or delete it"
    ),
}


#: Where a node's change record is decided when the change log names the field
#: it records otherwise than the node's published fields do: a lock, a review,
#: a status change and a concern by the node's trust selection (§ Trust
#: selection), a rename by the node's label, a Stage's resolution by that
#: Stage's, and the two report columns under their published names. By
#: operation, then by recorded field.
_RECORDED_OPERATIONS: Mapping[str, tuple[str, str]] = {
    "lock": ("node_assessment", "locked"),
    "unlock": ("node_assessment", "locked"),
    "review_pass": ("node_assessment", "review_state"),
    "clear_review_pass": ("node_assessment", "review_state"),
    "verify": ("node_assessment", "status"),
    "unverify": ("node_assessment", "status"),
    "flag": ("node_assessment", "flag"),
    "flag_cascade": ("node_assessment", "flag"),
    "unflag": ("node_assessment", "concern"),
    "unflag_cascade": ("node_assessment", "concern"),
    "rename": ("node", "label"),
}
_RECORDED_FIELDS: Mapping[str, tuple[str, str]] = {
    "draft_handles.resolution_state": ("stage", "resolution_state"),
    "provenance_report_id": ("node", "provenance_report"),
    "origin_report_id": ("node", "origin_report"),
}


_ABSENT = object()


# --- the public surface ---------------------------------------------------


def plan_pull(
    workspace: ComparableState,
    incoming: Sequence[ComparableState],
    *,
    comparison: Sequence[ComparisonStates] = (),
    states: Mapping[str, ComparableState] | None = None,
    held: Mapping[str, HeldIdentities] | None = None,
    revisit: Sequence[str] = (),
    policy: TrustPolicy = "higher",
    prefer_source: str | None = None,
    progress: Progress = NO_PROGRESS,
    reads: StateReads | None = None,
) -> ReconciliationPlan:
    """Plan a Pull of ``incoming`` into ``workspace``.

    ``comparison`` is `history.py`'s answer for each incoming checkpoint, and
    ``states`` the materialized comparable state of every checkpoint those
    answers name. ``held`` holds, by checkpoint id, how each incoming
    checkpoint and each comparison state and the workspace hold the members of
    the checkpoints the draft covers in its lineage (`history.held_identities`):
    each side is aligned through its own (ruling R36), and a side ``held`` has
    no answer for by no holding. ``revisit`` names the checkpoints whose
    recorded dispositions this Pull sets aside. Reports `comparing` while the
    sides are read and aligned, then `planning`.
    """
    if not incoming:
        raise ValidationError("a Pull takes at least one incoming checkpoint.")
    progress.stage("comparing")
    set_aside = frozenset(revisit)
    pulled = [_checkpoint_id(state) for state in incoming]
    answers: dict[str, Any] = {}
    for answer in comparison:
        if answer.incoming not in pulled:
            raise ValidationError(
                f"a comparison answers for {answer.incoming!r}, which this Pull does not take."
            )
        answers[answer.incoming] = answer
    reads = reads if reads is not None else StateReads()
    workspace_side = _side(workspace, reads=reads)
    published = [_side(state, reads=reads) for state in incoming]
    raw = [_side(state, workspace_side, reads=reads) for state in incoming]
    named: dict[str, _Side] = {}
    for checkpoint_id in pulled:
        for named_id in _named(answers.get(checkpoint_id)):
            if named_id in named:
                continue
            state = (states or {}).get(named_id)
            if state is None:
                raise ValidationError(
                    f"no comparable state for {named_id!r}, which a comparison names."
                )
            named[named_id] = _side(state, workspace_side, reads=reads)
    aligner = _Aligner(
        workspace_side, set_aside, held, _members((*raw, *named.values())) if held else {}
    )

    def build(takes: Mapping[str, Sequence[tuple[str, str]]]) -> tuple[tuple[_Source, ...], None]:
        """The incoming sides and their comparison states, aligned to the
        workspace's lineages once each overlapping paper an answer takes is the
        side's copy of the workspace paper (rulings R36, R54)."""
        standing = [_taken(side, takes.get(side.label, ()), workspace_side) for side in raw]
        arriving = [_reanchored(aligner.align(side)) for side in standing]
        read: dict[tuple[str, str], tuple[_Aligned, _Side]] = {}

        def compared_aligned(label: str, named_id: str) -> tuple[_Aligned, _Side]:
            taking = takes.get(label, ())
            key = (label if taking else "", named_id)
            if key not in read:
                aligned = _reanchored(
                    aligner.align(_taken(named[named_id], taking, workspace_side))
                )
                read[key] = (aligned, _bound(aligned.side, workspace_side))
            return read[key]

        def compared(label: str, named_id: str) -> _Side:
            return compared_aligned(label, named_id)[1]

        sources: list[_Source] = []
        for before, aligned, checkpoint_id, original in zip(standing, arriving, pulled, published):
            answer = answers.get(checkpoint_id)
            label = aligned.side.label
            side, evidence = _reopen_bound(aligned.side, workspace_side, aligned.reopened)
            carried = {}
            for named_id in _named(answer):
                comparison, compared_side = compared_aligned(label, named_id)
                carried[compared_side.label] = aligner.carried(before, aligned, comparison)
            sources.append(
                _Source(
                    side=_bound(side, workspace_side),
                    research=tuple(compared(label, i) for i in answer.research) if answer else (),
                    scopes={
                        str(key): tuple(compared(label, i) for i in ids)
                        for key, ids in (answer.scopes if answer else {}).items()
                    },
                    units={
                        (unit.family, unit.unit_id): tuple(compared(label, i) for i in ids)
                        for unit, ids in (answer.units if answer else {}).items()
                    },
                    displaced=aligned.displaced,
                    moved=aligned.moved,
                    reopened=aligned.reopened,
                    reopened_evidence=evidence,
                    carried=carried,
                    published=original,
                )
            )
        return tuple(sources), None

    sources, _ = build({})
    # Keeping both of a unit a Revisit left at its identity keeps the copy
    # already kept, where the workspace still holds it (rulings R38, R41).
    minted: dict[tuple[str, str, str], str] = {
        (source.side.label, namespace, unit_id): kept
        for source in sources
        for (namespace, unit_id), kept in source.reopened.items()
        if namespace in _MINTED_PREFIX and kept in _held(workspace_side, namespace)
    }
    _unique_labels([workspace_side, *(source.side for source in sources)])
    basis = _Basis(
        operation="pull",
        workspace=workspace_side,
        sources=tuple(sources),
        base=None,
        carried=frozenset(),
        policy=_policy(policy),
        prefer_source=_preferred(policy, prefer_source, sources),
        minted=minted,
        overlaps=_overlap_offers(workspace_side, sources),
        rebuild=build,
        fresh=aligner.minted,
    )
    progress.stage("planning")
    return _plan(basis)


def plan_move_base(
    workspace: ComparableState,
    target: ComparableState,
    base: ComparableState | None,
    carried: Sequence[UnitRef],
    *,
    pending: Sequence[UnitRef] = (),
    comparison: ComparisonStates | None = None,
    states: Mapping[str, ComparableState] | None = None,
    held: Mapping[str, HeldIdentities] | None = None,
    policy: TrustPolicy = "higher",
    prefer_source: str | None = None,
    progress: Progress = NO_PROGRESS,
    reads: StateReads | None = None,
) -> ReconciliationPlan:
    """Plan a Move Base of ``workspace`` onto ``target``, carrying local work.

    ``base`` is the draft's current base as a comparable state, `None` when the
    draft has none; ``carried`` is the contribution closure of the Move Base
    seed. ``pending`` names the contribution units the draft's pending sources
    hold boundaries for, ``comparison`` is `history.py`'s comparison answer for
    the target, and ``states`` the comparable state of every checkpoint it
    names: a pending unit's material is decided against the checkpoints that
    answer for its part, as a Pull of the target decides it, instead of the
    base. ``held`` holds the same for the target, the base and those states,
    each aligned through its own, as `plan_pull` aligns its sides. So a
    decision a pending Pull already recorded — a copy kept both and the
    evidence installed against it, a rejection, a removal — is settled rather
    than offered again (ruling R28). Reports `comparing` while the sides are
    read and aligned, then `planning`.
    """
    target_id = _checkpoint_id(target)
    progress.stage("comparing")
    if base is not None:
        _checkpoint_id(base)
    if comparison is not None and comparison.incoming != target_id:
        raise ValidationError(
            f"a comparison answers for {comparison.incoming!r}, not the target {target_id!r}."
        )
    if pending and comparison is None:
        raise ValidationError(
            "pending material is decided against the target's comparison states; "
            "a Move Base naming pending units takes a comparison."
        )
    reads = reads if reads is not None else StateReads()
    workspace_side = _side(workspace, reads=reads)
    raw_base = None if base is None else _side(base, workspace_side, reads=reads)
    local = frozenset((ref.family, ref.unit_id) for ref in (*carried, *pending))
    published_target = _side(target, reads=reads)
    unadopted = _side(target, workspace_side, reads=reads)
    adopted = frozenset(
        held for held in unadopted.unclaimed
        if not _local_paper(held, workspace_side, raw_base, local)
    )
    raw_target = _adopting(unadopted, adopted)
    replaced = frozenset(held for held in adopted if held in (raw_target.payloads.get("literature_entry") or {}))
    named: dict[str, _Side] = {}
    answered: dict[tuple[str, str], tuple[str, ...]] = {}
    for ref in pending if comparison is not None else ():
        answer = comparison.units.get(ref)
        if answer is None:
            scope_key = families.SCOPE_KEY_BY_FAMILY.get(ref.family)
            answer = (
                comparison.research if scope_key is None else comparison.scopes.get(scope_key, ())
            )
        for checkpoint_id in answer:
            if checkpoint_id not in named:
                state = (states or {}).get(checkpoint_id)
                if state is None:
                    raise ValidationError(
                        f"no comparable state for {checkpoint_id!r}, which a comparison names."
                    )
                named[checkpoint_id] = _side(state, workspace_side, reads=reads)
        answered[(ref.family, ref.unit_id)] = tuple(answer)
    materialized: list[_Side] = []
    if held:
        materialized = [unadopted, *(() if raw_base is None else (raw_base,)), *named.values()]
        materialized.extend(
            _side(state, workspace_side, reads=reads)
            for checkpoint_id, state in (states or {}).items()
            if checkpoint_id not in named
        )
    members = _members(materialized)
    if raw_base is not None and raw_base.checkpoint_id in members:
        # The pending sources answer for the material their boundaries name
        # (§ Move Base): the base's members of it align no side, unless the
        # base is among the states answering for that unit.
        unanswered = {
            unit for unit, ids in answered.items() if raw_base.checkpoint_id not in ids
        }
        members[str(raw_base.checkpoint_id)] = tuple(
            member for member in members[str(raw_base.checkpoint_id)]
            if (member[2].family, member[2].unit_id) not in unanswered
        )
    aligner = _Aligner(workspace_side, frozenset(), held, members)

    def build(
        takes: Mapping[str, Sequence[tuple[str, str]]],
    ) -> tuple[tuple[_Source, ...], _Side | None]:
        """The target, the base and the comparison states, aligned to the
        workspace's lineages once each overlapping paper an answer takes is the
        target's copy of the workspace paper (rulings R36, R54)."""
        taking = takes.get(raw_target.label, ())
        standing = _taken(raw_target, taking, workspace_side)
        arrived = _reanchored(aligner.align(standing))
        carried: dict[str, frozenset[tuple[str, str]]] = {}
        base_side = None
        if raw_base is not None:
            base_aligned = _reanchored(aligner.align(_taken(raw_base, taking, workspace_side)))
            base_side = _bound(base_aligned.side, workspace_side)
            carried[base_side.label] = aligner.carried(standing, arrived, base_aligned)
        read: dict[str, _Side] = {}

        def comparison_side(checkpoint_id: str) -> _Side:
            if checkpoint_id not in read:
                aligned = _reanchored(
                    aligner.align(_taken(named[checkpoint_id], taking, workspace_side))
                )
                read[checkpoint_id] = _bound(aligned.side, workspace_side)
                carried[aligned.side.label] = aligner.carried(standing, arrived, aligned)
            return read[checkpoint_id]

        source = _Source(
            side=_bound(arrived.side, workspace_side),
            research=() if base_side is None else (base_side,),
            scopes={} if base_side is None else {key: (base_side,) for key in base_side.scope},
            units={
                unit: tuple(comparison_side(i) for i in ids) for unit, ids in answered.items()
            },
            displaced=arrived.displaced,
            moved=arrived.moved,
            carried=carried,
            published=published_target,
        )
        return (source,), base_side

    (source,), base_side = build({})
    units = source.units
    _unique_labels([workspace_side, source.side])
    basis = _Basis(
        operation="move_base",
        workspace=workspace_side,
        sources=(source,),
        base=base_side,
        carried=frozenset((ref.family, ref.unit_id) for ref in carried),
        policy=_policy(policy),
        prefer_source=_preferred(policy, prefer_source, [source]),
        pending=frozenset(units),
        overlaps=_overlap_offers(workspace_side, [source]),
        rebuild=build,
        replaced=replaced,
        fresh=aligner.minted,
    )
    progress.stage("planning")
    return _plan(basis)


#: The least of a checkpoint id an answer may give for a side: the length the
#: surfaces abbreviate a checkpoint id to.
SIDE_PREFIX_LENGTH = 12

_HEX = frozenset("0123456789abcdef")


def expand_answers(plan: ReconciliationPlan, choices: Mapping[str, str]) -> dict[str, str]:
    """``choices`` with each answer that gives a side by the first 12 characters
    or more of its checkpoint id replaced by that side's label.

    A prefix that begins the checkpoint id of two sides among the choice's
    options is refused. One that begins none, an answer to a choice the plan
    does not hold, and every other answer pass through unchanged, for
    ``apply_choices`` to judge.
    """
    expanded: dict[str, str] = {}
    for choice_id, answer in choices.items():
        choice = plan.choices.get(choice_id)
        if choice is not None and choice.kind != "label" and isinstance(answer, str):
            answer = _expand_side(choice_id, answer, choice.options)
        expanded[choice_id] = answer
    return expanded


def _expand_side(choice_id: str, answer: str, options: Sequence[str]) -> str:
    """The side label among ``options`` whose checkpoint id ``answer`` begins,
    where ``answer`` is 12 to 64 hex characters and begins exactly one; else
    ``answer`` itself."""
    if answer in options or not SIDE_PREFIX_LENGTH <= len(answer) <= 64 or not set(answer) <= _HEX:
        return answer
    named = [option for option in options if option.partition(":")[2].startswith(answer)]
    if len(named) > 1:
        raise ValidationError(
            f"choice {choice_id!r}: {answer!r} begins the checkpoint id of {len(named)} sides; "
            "give more of it."
        )
    return named[0] if named else answer


def apply_choices(
    plan: ReconciliationPlan, choices: Mapping[str, str], *, replace_answers: bool = False
) -> ReconciliationPlan:
    """Answer choices by id and resolve the plan again under the answers."""
    basis = plan.basis
    if not isinstance(basis, _Basis):
        raise ValidationError("this reconciliation plan carries no basis to resolve.")
    choices = expand_answers(plan, choices)
    answers = {} if replace_answers else dict(basis.answers)
    support = {} if replace_answers else dict(basis.support)
    for choice_id, answer in choices.items():
        choice = plan.choices.get(choice_id)
        if choice is None:
            # A support/overlap decision can hide an earlier answered choice.
            # Replacements may carry that exact answer; only visible choices
            # can be changed. The resolver decides whether it still applies.
            if replace_answers and choice_id in basis.answers and basis.answers[choice_id] == answer:
                answers[choice_id] = answer
                if choice_id in basis.support:
                    support[choice_id] = basis.support[choice_id]
                continue
            raise ValidationError(f"no such choice in this plan: {choice_id!r}")
        if not isinstance(answer, str) or not answer.strip():
            raise ValidationError(f"choice {choice_id!r} takes a non-empty answer.")
        if choice.kind != "label" and answer not in choice.options:
            raise ValidationError(
                f"choice {choice_id!r} offers {list(choice.options)}, not {answer!r}."
            )
        answers[choice_id] = answer
        if choice.kind == "support" and choice.related is not None:
            support[choice_id] = (answer, choice.unit, choice.related)
    return _plan(replace(basis, answers=answers, support=support))


def inspect_choice(
    plan: ReconciliationPlan, choice_id: str, *, include_comparisons: bool = False
) -> tuple[dict[str, Any], ...]:
    """The actual payloads behind a held choice, including support and kept copies.

    Side payloads already have lineage alignment applied. Fresh result identities
    resolve through the resolution's copy map, and overlapping papers are held
    apart until the user identifies them. Neither case can be looked up by the
    displayed UUID in the original checkpoint. ``include_comparisons`` is the
    read that binds a choice's inputs (§ Preview validity): it also reads the
    comparison sides, reads every side as the plan compared it before an
    `overlap:` answer took a paper, and writes each identity the alignment
    minted for a displaced unit as `<unit id>@displaced`, the identity it
    displaced so marked, as its choices are named. Two plans built over the
    same inputs then read the same inputs, whatever their answers and mints.
    """
    basis = plan.basis
    if not isinstance(basis, _Basis) or basis.resolution is None:
        raise ValidationError("this reconciliation plan carries no resolved basis.")
    choice = plan.choices.get(choice_id)
    if choice is None:
        raise ValidationError(f"no such choice in this plan: {choice_id!r}")
    resolution = basis.resolution
    working = basis if include_comparisons else resolution.b
    displaced = {
        fresh: f"{unit_id}@displaced"
        for (namespace, unit_id), fresh in basis.fresh.items()
        if include_comparisons and namespace in _MINTED_PREFIX
    }
    sides = [working.workspace, *(source.side for source in working.sources)]
    if include_comparisons:
        known = {side.label for side in sides}
        for source in working.sources:
            for side in source.comparisons:
                if side.label not in known:
                    sides.append(side)
                    known.add(side.label)
    if working.base is not None and working.base.label not in {side.label for side in sides}:
        sides.append(working.base)
    refs = [("Selected record", choice.unit)]
    if choice.related is not None:
        refs.append(("Required support" if choice.kind == "support" else "Related record", choice.related))
    reads: list[dict[str, Any]] = []
    for role, ref in refs:
        family = logical_family(ref.family)
        copied = resolution.copies.get((family, ref.unit_id))
        for side in sides:
            source_id = copied[0] if copied is not None and copied[1] == side.label else ref.unit_id
            content = _inspection_payload(side, family, source_id)
            if displaced:
                source_id = displaced.get(source_id, source_id)
                content = _named_displaced(content, displaced)
            reads.append({"side": side.label, "role": role, "family": ref.family,
                          "id": source_id, "content": content,
                          "shape": families.SHAPE_BY_FAMILY.get(ref.family, "unit")})
    return tuple(reads)


def _inspection_payload(side: _Side, family: str, unit_id: str) -> Mapping[str, Any] | None:
    content = side.get(family, unit_id)
    if content is None and family == "literature_entry" and unit_id in side.apart:
        content = side.apart[unit_id].payload
    if content is not None and family == "node":
        assessment = side.get("node_assessment", unit_id)
        if assessment is not None:
            content = {**content, "assessment": assessment}
    return content


def _inspection_unit_id(side: _Side, family: str, name: str) -> str:
    if _namespace(family, name) == _ROOTS:
        for unit_id, payload in (side.payloads.get(family) or {}).items():
            if payload.get("root") == name:
                return unit_id
    return name


class PlanNames:
    """The display names of the units a resolved plan names (`families.display_name`).

    A unit the workspace holds is named as the workspace holds it, any other as
    the result holds it, else as the incoming sides, the base and the
    comparison states hold it: a kept copy reads under the label the plan gives
    it. `relabelled` names each held unit the result gives another label. An
    identity event's source identity is named as its side's checkpoint
    publishes the unit.
    """

    def __init__(self, plan: ReconciliationPlan) -> None:
        basis = plan.basis
        if not isinstance(basis, _Basis) or basis.resolution is None:
            raise ValidationError("this reconciliation plan carries no resolved basis.")
        self._resolution = basis.resolution
        working = basis.resolution.b
        self._workspace = working.workspace
        self._sources = working.sources
        states = [working.workspace, *(source.side for source in working.sources)]
        if working.base is not None:
            states.append(working.base)
        for source in working.sources:
            states.extend(source.comparisons)
        self._states = tuple(states)
        self._names: dict[tuple[str, str], str] = {}
        self._labels: dict[str, dict[str, str]] = {}
        self._relabelled: tuple[tuple[str, str, str, str], ...] | None = None

    def inspect(self, ref: UnitRef, *, published: bool) -> tuple[dict[str, Any], ...]:
        """Read a named unit under the same alignment its name reads from."""
        family = logical_family(ref.family)
        unit_id = ref.unit_id
        copied = self._resolution.copies.get((family, unit_id))
        shape = families.SHAPE_BY_FAMILY[ref.family]
        if not published and copied is not None:
            written = self._resolution.writes.get((family, unit_id))
            if written is not None:
                return ({
                    "side": "result", "role": "Selected record", "family": ref.family,
                    "id": unit_id, "shape": shape, "content": written,
                },)
        if published:
            states = [source.published for source in self._sources if source.published is not None]
        else:
            states = self._states
        reads = []
        seen: set[str] = set()
        for side in states:
            if side.label in seen:
                continue
            seen.add(side.label)
            name = copied[0] if not published and copied is not None and copied[1] == side.label else unit_id
            source_id = _inspection_unit_id(side, family, name)
            content = _inspection_payload(side, family, source_id)
            holder = ref.family
            if content is not None and family in {"literature_entry", "research_file"}:
                holder = carrying_family(family, source_id, content, side.papers) or holder
            reads.append({
                "side": side.label, "role": "Selected record", "family": holder,
                "id": source_id, "shape": shape, "content": content,
            })
        if not published and not any(row["content"] is not None for row in reads):
            written = self._resolution.writes.get((family, unit_id))
            if written is None and _namespace(family, unit_id) == _ROOTS:
                written = next((
                    payload for (kind, _), payload in self._resolution.writes.items()
                    if kind == family and payload.get("root") == unit_id
                ), None)
            if written is not None:
                reads.append({
                    "side": "result", "role": "Selected record", "family": ref.family,
                    "id": unit_id, "shape": shape, "content": written,
                })
        return tuple(reads)

    def _read(self, family: str, unit_id: str) -> Mapping[str, Any] | None:
        logical = logical_family(family)
        held = self._workspace.get(logical, unit_id)
        if held is not None:
            return held
        written = self._resolution.writes.get((logical, unit_id))
        if written is not None:
            return written
        for side in self._states:
            payload = side.get(logical, unit_id)
            if payload is not None:
                return payload
        return None

    def payload(self, family: str, unit_id: str) -> Mapping[str, Any] | None:
        """``unit_id``'s payload as its name is read from, or `None`."""
        return self._read(family, unit_id)

    def published_payload(self, side: str, family: str, unit_id: str) -> Mapping[str, Any] | None:
        """A reference's payload in the incoming side that published it."""
        for source in self._sources:
            if source.published is not None and source.published.label == side:
                return source.published.get(logical_family(family), unit_id)
        return None

    def workspace_member_size(self, digest: str) -> int | None:
        return self._workspace.member_sizes.get(digest)

    def name(self, family: str, unit_id: str) -> str:
        """``unit_id``'s name, as the workspace, the result or a side holds it."""
        key = (family, unit_id)
        if key not in self._names:
            self._names[key] = families.display_name(family, unit_id, self._read)
        return self._names[key]

    def source_name(self, family: str, source_ref: str) -> str:
        """An identity event's source identity, named as the checkpoint of the
        side that moved it publishes it, before its alignment."""
        namespace = _namespace(family, source_ref)
        if namespace == _ROOTS:
            return source_ref
        holding = [
            (source.published, source.moved) for source in self._sources
            if source.published is not None
            and source.published.get(namespace, source_ref) is not None
        ]
        moving = [
            (published, moved) for published, moved in holding
            if any(
                moved_in == namespace and move.source == source_ref
                for (moved_in, _), move in moved.items()
            )
        ]
        for published, _ in (*moving, *holding):

            def read(name: str, unit_id: str, side: _Side = published) -> Mapping[str, Any] | None:
                return side.get(logical_family(name), unit_id) or self._read(name, unit_id)

            return families.display_name(family, source_ref, read)
        return self.name(family, source_ref)

    def held(self, family: str, unit_id: str) -> bool:
        """Whether the workspace holds ``unit_id`` before the operation."""
        return self._workspace.get(logical_family(family), unit_id) is not None

    def relabelled(self) -> tuple[tuple[str, str, str, str], ...]:
        """Each unit the workspace holds that the result gives another label:
        its family and identity, the label it is named by and the one it takes,
        read as its family's display name reads it (`families.label_name`)."""
        if self._relabelled is not None:
            return self._relabelled
        found = []
        for (family, unit_id), payload in sorted(self._resolution.writes.items()):
            held = self._workspace.get(family, unit_id)
            if held is None or family not in families.LABELLED_FAMILIES:
                continue
            before, after = families.label_name(family, held), families.label_name(family, payload)
            if before is not None and after is not None and before != after:
                found.append((family, unit_id, before, after))
        self._relabelled = tuple(found)
        return self._relabelled

    def becomes(self, family: str, unit_id: str) -> str | None:
        """The label the result gives a unit the workspace holds under another,
        or `None`."""
        logical = logical_family(family)
        return next(
            (after for name, held, _, after in self.relabelled()
             if name == logical and held == unit_id),
            None,
        )

    def kept_copies(self, family: str, unit_id: str) -> tuple[UnitRef, ...]:
        """The incoming copies a `keep_both` decision on ``unit_id`` keeps beside
        the workspace's, under the identities the plan gives them; none where
        the unit is not kept both."""
        logical = logical_family(family)
        decision = self._resolution.decisions.get((logical, unit_id))
        if decision is None or decision.main != KEEP_BOTH:
            return ()
        copies = [
            UnitRef(family, copy_id)
            for (copied, copy_id), (original, _) in sorted(self._resolution.copies.items())
            if copied == logical and original == unit_id
        ]
        for source in self._sources:
            kept = source.reopened.get((logical, unit_id))
            if kept is not None and self._workspace.get(logical, kept) is not None:
                copies.append(UnitRef(family, kept))
        return tuple(dict.fromkeys(copies))

    def renamed_from(self, key: str) -> str | None:
        """The label a unit `label_renames` names carried before the plan renamed it."""
        return self._resolution.renamed_from.get(key)

    def label_holder(self, family: str, label: str, *, besides: str) -> str | None:
        """The workspace's unit of ``family`` holding ``label`` under the store's
        lookup, other than ``besides``, or `None`."""
        field_name = _LABEL_FIELDS.get(family)
        if field_name is None:
            return None
        if family not in self._labels:
            self._labels[family] = {
                _label_key(family, str(payload[field_name])): unit_id
                for unit_id, payload in sorted(
                    (self._workspace.payloads.get(family) or {}).items()
                )
                if isinstance(payload.get(field_name), str)
            }
        holder = self._labels[family].get(_label_key(family, label))
        return None if holder == besides else holder


def plan_names(plan: ReconciliationPlan) -> PlanNames:
    """The display names of the units ``plan`` names."""
    return PlanNames(plan)


def _named_displaced(value: Any, displaced: Mapping[str, str]) -> Any:
    """``value`` with every identity ``displaced`` names replaced by its name there."""
    if isinstance(value, str):
        return displaced.get(value, value)
    if isinstance(value, Mapping):
        return {key: _named_displaced(item, displaced) for key, item in value.items()}
    if isinstance(value, list):
        return [_named_displaced(item, displaced) for item in value]
    return value


def dispositions_for(
    plan: ReconciliationPlan, source: ComparableState
) -> tuple[UnitDisposition, ...]:
    """The contribution-unit dispositions a resolved plan records for ``source``."""
    basis = plan.basis
    if not isinstance(basis, _Basis) or basis.resolution is None:
        raise ValidationError("this reconciliation plan carries no basis to resolve.")
    if plan.unresolved:
        raise ValidationError(
            f"{len(plan.unresolved)} choice(s) are unresolved; a plan records "
            "dispositions once every choice is answered."
        )
    resolution = basis.resolution
    label = source.label
    base_label = None if basis.base is None else basis.base.label
    if basis.operation == "move_base" and label in {WORKSPACE, base_label}:
        units: dict[UnitRef, list[IdentityEvent]] = {
            UnitRef(family, unit_id): []
            for family, unit_id in basis.carried
            if family in families.CONTRIBUTION_UNIT_FAMILIES
        }
        for unit, event in resolution.local_removals:
            units.setdefault(unit, []).append(event)
        if label == base_label and basis.base is not None:
            units = {
                unit: events
                for unit, events in units.items()
                if _holds(basis.base, unit)
            }
        return tuple(
            UnitDisposition(unit=unit, disposition="retained", events=_ordered(events))
            for unit, events in sorted(units.items(), key=_unit_order)
        )
    if label not in {item.side.label for item in basis.sources}:
        raise ValidationError(f"{label!r} is not a side of this plan.")
    taken: dict[UnitRef, bool] = {}
    for offered_by, unit, took in resolution.offers:
        if offered_by == label and unit is not None:
            taken[unit] = taken.get(unit, False) or took
    events: dict[UnitRef, list[IdentityEvent]] = {}
    for offered_by, unit, event in resolution.events:
        if offered_by == label and unit is not None:
            events.setdefault(unit, []).append(event)
            taken.setdefault(unit, True)
    return tuple(
        UnitDisposition(
            unit=unit,
            disposition="retained" if took or events.get(unit) else "rejected",
            events=_ordered(events.get(unit, ())),
        )
        for unit, took in sorted(taken.items(), key=_unit_order)
    )


# --- sides and the basis --------------------------------------------------


@dataclass(frozen=True)
class _Side:
    """One side's payloads, keyed by family and identity in workspace terms.

    A paper and a note file are keyed under the logical family they share with
    their pair whichever family holds them; `papers` places every paper the
    side's store holds, whatever its scope, and `folders` names the paper each
    of the side's projection folders holds, which is what a literature note's
    path names. `apart` holds each paper of the side that overlaps workspace
    papers, set apart from `payloads` with its note files and the change events
    about it, and `unclaimed` the workspace papers those overlap, for which the
    side supplies no comparison value (ruling R54). `versions` names, for each
    workspace paper an answer took one of the side's papers as the version of,
    that paper and the family the side holds it in, and `reanchored` each note
    file of such a paper that stands under the workspace paper's anchor, with
    the identity it has under its own. `members` are the members of a
    materialized side's checkpoint an alignment moves, in the checkpoint's own
    terms (`_alignable`).
    """

    label: str
    checkpoint_id: str | None
    scope: frozenset[str]
    payloads: Mapping[str, Mapping[str, Mapping[str, Any]]]
    papers: Mapping[str, tuple[str, Mapping[str, str]]] = field(default_factory=dict)
    folders: Mapping[str, str] = field(default_factory=dict)
    apart: Mapping[str, _Apart] = field(default_factory=dict)
    unclaimed: frozenset[str] = frozenset()
    versions: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    reanchored: Mapping[str, str] = field(default_factory=dict)
    members: tuple[tuple[str, str, UnitRef], ...] = ()
    member_sizes: Mapping[str, int] = field(default_factory=dict)

    def covers(self, family: str) -> bool:
        return covers(family, tuple(self.scope))

    def get(self, family: str, unit_id: str) -> Mapping[str, Any] | None:
        return (self.payloads.get(family) or {}).get(unit_id)


@dataclass(frozen=True)
class _Apart:
    """A paper of a side that overlaps workspace papers (ruling R54).

    It shares canonical identifiers with each paper in `held` without matching
    any of them one to one. `family` is the literature family the side holds it
    in, `payload` its unit, and `files` and `events` its note files and the
    change events about it, each by its key on the side.
    """

    family: str
    held: tuple[str, ...]
    payload: Mapping[str, Any]
    files: Mapping[str, Mapping[str, Any]]
    events: Mapping[str, Mapping[str, Any]]


@dataclass(frozen=True)
class _Overlap:
    """One `overlap:` choice: a side's paper, the workspace paper it overlaps,
    the incoming sides offering it, the family the first of them holds it in,
    and each identifier a take leaves out, as `identifiers.<column>` (ruling
    R69)."""

    paper: str
    held: str
    sides: tuple[str, ...]
    family: str
    fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Source:
    """An incoming side with the comparison states each part of it is decided against.

    `research` answers for the research state as a whole, `scopes` for each
    optional scope key, and `units` for the contribution units whose answer
    differs from their category's, as `history.py` answers them. `displaced`
    holds the side's units its alignment gave a fresh identity, by family and
    that identity, and `moved` every unit its alignment moved, displaced or
    onto a local identity, which the side's disposition records. `reopened`
    names, for each unit a Revisit left at its identity, the copy an earlier
    consideration kept beside it (rulings R38, R41), and `reopened_evidence`
    the side's evidence about such a unit that the workspace holds on the kept
    copy, bound to it for comparison, each with the side's own payload.
    `carried` names, by comparison state, each local identity at which that
    state holds a member of its checkpoint the side carries under an identity
    its alignment placed elsewhere, where that state answers no removal.
    `published` is the side before its alignment, each unit under the identity
    and the payload its checkpoint publishes it with.
    """

    side: _Side
    research: tuple[_Side, ...] = ()
    scopes: Mapping[str, tuple[_Side, ...]] = field(default_factory=dict)
    units: Mapping[tuple[str, str], tuple[_Side, ...]] = field(default_factory=dict)
    displaced: Mapping[tuple[str, str], _Moved] = field(default_factory=dict)
    moved: Mapping[tuple[str, str], _Moved] = field(default_factory=dict)
    reopened: Mapping[tuple[str, str], str] = field(default_factory=dict)
    reopened_evidence: Mapping[tuple[str, str], Mapping[str, Any]] = field(default_factory=dict)
    carried: Mapping[str, frozenset[tuple[str, str]]] = field(default_factory=dict)
    published: _Side | None = None

    @property
    def comparisons(self) -> tuple[_Side, ...]:
        """Every comparison side any part names, once each."""
        seen: dict[str, _Side] = {}
        answers = (self.research, *self.scopes.values(), *self.units.values())
        for answer in answers:
            for side in answer:
                seen.setdefault(side.label, side)
        return tuple(seen.values())


@dataclass
class _Basis:
    """Everything a resolution reads: the sides, the policy, and the answers.

    `minted` holds the fresh identities keep-both copies received, so a second
    resolution of one preview mints nothing new. `support` holds each answered
    support choice with the two units it names. `pending` names the contribution
    units a Move Base decides against the target's comparison states rather
    than its base. `facts` keeps the resolution with no support answer applied,
    by the other answers it was resolved under, which `_resolved` reads the
    units' facts from. `overlaps` holds every `overlap:` choice the plan
    offers, by its id, and `taken` each workspace paper an applied `overlap:`
    answer gives a side's paper as its version, with that side. `rebuild`
    builds the sources, and a Move Base's base, again with the takes applied
    before the sides are aligned to the workspace's lineages; `replaced` names
    each workspace paper a Move Base deletes whose identity a target paper it
    adopts carries (ruling R68). `fresh` is the aligner's: each identity it
    minted for a displaced unit, by namespace and the identity the unit's side
    holds it under, and it grows as `rebuild` aligns the sides again.
    """

    operation: Literal["pull", "move_base"]
    workspace: _Side
    sources: tuple[_Source, ...]
    base: _Side | None
    carried: frozenset[tuple[str, str]]
    policy: str
    prefer_source: str | None
    answers: Mapping[str, str] = field(default_factory=dict)
    support: Mapping[str, tuple[str, UnitRef, UnitRef]] = field(default_factory=dict)
    minted: dict[tuple[str, str, str], str] = field(default_factory=dict)
    resolution: _Resolution | None = None
    pending: frozenset[tuple[str, str]] = frozenset()
    digests: _Digests | None = None
    facts: dict[frozenset[tuple[str, str]], Any] = field(default_factory=dict)
    overlaps: Mapping[str, _Overlap] = field(default_factory=dict)
    taken: Mapping[str, str] = field(default_factory=dict)
    rebuild: Callable[
        [Mapping[str, Sequence[tuple[str, str]]]], tuple[tuple[_Source, ...], _Side | None]
    ] | None = None
    replaced: frozenset[str] = frozenset()
    fresh: Mapping[tuple[str, str], str] = field(default_factory=dict)


def _side(
    state: ComparableState, workspace: _Side | None = None, *, reads: StateReads | None = None
) -> _Side:
    """One side, its papers under the workspace's identities where one is given.

    A paper of the side that overlaps workspace papers is set apart, with its
    note files and the change events about it (ruling R54).
    """
    reads = reads if reads is not None else StateReads()
    payloads: Mapping[str, Mapping[str, Mapping[str, Any]]] = reads.payloads(state)
    papers: Mapping[str, tuple[str, Mapping[str, str]]] = reads.papers(state)
    folders = reads.folders(state)
    members = () if state.checkpoint is None else _alignable(payloads)
    overlaps: dict[str, tuple[str, ...]] = {}
    if workspace is not None:
        placed = papers
        overlaps = paper_overlaps(workspace.papers, placed)
        payloads, papers = align_literature(workspace.papers, payloads, papers)
        # A paper the alignment re-keyed keeps its identifiers under its new
        # identity, which is how its folder follows it.
        by_identifiers = {
            canonical_json(dict(identifiers)): identity
            for identity, (_, identifiers) in papers.items()
        }
        folders = {
            folder: by_identifiers.get(
                canonical_json(dict(placed[identity][1])), identity
            )
            if identity in placed
            else identity
            for folder, identity in folders.items()
        }
    merged: dict[str, dict[str, Mapping[str, Any]]] = {}
    for name, units in payloads.items():
        merged.setdefault(logical_family(name), {}).update(units)
    return _Side(
        label=state.label,
        checkpoint_id=None if state.checkpoint is None else state.checkpoint.checkpoint_id,
        scope=frozenset(state.context.scope),
        payloads=merged,
        papers=papers,
        folders=folders,
        apart=_set_apart(merged, papers, overlaps),
        unclaimed=frozenset(held for papers_held in overlaps.values() for held in papers_held),
        members=members,
        member_sizes=reads.member_sizes(state),
    )


def _set_apart(
    payloads: dict[str, dict[str, Mapping[str, Any]]],
    papers: Mapping[str, tuple[str, Mapping[str, str]]],
    overlaps: Mapping[str, tuple[str, ...]],
) -> dict[str, _Apart]:
    """Take each overlapping paper out of a side's payloads, with its note files
    and the change events about it (ruling R54).

    A paper whose family the side's scope omits has no payload to set apart;
    the workspace papers it overlaps are unclaimed all the same.
    """
    if not overlaps:
        return {}
    entries = payloads.get("literature_entry") or {}
    notes = payloads.get("research_file") or {}
    events = payloads.get("change_event") or {}
    apart: dict[str, _Apart] = {}
    for paper, held in overlaps.items():
        files = {
            key: notes.pop(key)
            for key in [key for key, payload in notes.items() if _note_paper(payload) == paper]
        }
        about = {
            key: events.pop(key)
            for key in [
                key for key, payload in events.items()
                if payload.get("target_kind") == "paper" and payload.get("target") == paper
            ]
        }
        payload = entries.pop(paper, None)
        if payload is not None:
            apart[paper] = _Apart(
                family=papers[paper][0], held=held, payload=payload, files=files, events=about
            )
    return apart


def _paper_of(family: str, unit_id: str, payload: Mapping[str, Any]) -> str | None:
    """The paper a unit is or is about: a paper itself, a note file under its
    `paper_dir` anchor, or a change event about it."""
    if family == "literature_entry":
        return unit_id
    if family == "research_file":
        anchor, _ = parse_file_unit_id(unit_id)
        return anchor.paper if anchor.kind == "paper_dir" else None
    if family == "change_event" and payload.get("target_kind") == "paper":
        target = payload.get("target")
        return target if isinstance(target, str) else None
    return None


def _note_paper(payload: Mapping[str, Any]) -> str | None:
    """The paper a note file's `paper_dir` anchor names, if it has one."""
    anchor = payload.get("anchor") or {}
    if anchor.get("kind") != "paper_dir":
        return None
    paper = anchor.get("paper")
    return paper if isinstance(paper, str) else None


def _checkpoint_id(state: ComparableState) -> str:
    if state.checkpoint is None:
        raise ValidationError(
            f"{state.label!r} is not a materialized checkpoint; an operation "
            "takes checkpoints and compares against checkpoints."
        )
    return state.checkpoint.checkpoint_id


def _unique_labels(sides: Iterable[_Side]) -> None:
    labels = [side.label for side in sides]
    if len(set(labels)) != len(labels):
        raise ValidationError(f"the sides of one plan are named apart: {labels}")


def _policy(policy: str) -> str:
    if policy not in _POLICIES:
        raise ValidationError(f"unknown trust policy {policy!r}; one of {sorted(_POLICIES)}.")
    return policy


def _preferred(policy: str, prefer_source: str | None, sources: Sequence[_Source]) -> str | None:
    """The label of the preferred incoming side, named by label or checkpoint id."""
    if policy != "prefer_source":
        if prefer_source is not None:
            raise ValidationError("prefer_source names a side only under the prefer_source policy.")
        return None
    for source in sources:
        if prefer_source in {source.side.label, source.side.checkpoint_id}:
            return source.side.label
    raise ValidationError(f"prefer_source {prefer_source!r} names no incoming side.")


def _named(answer: Any) -> list[str]:
    """Every checkpoint a comparison answer names, once each, in order."""
    if answer is None:
        return []
    named: dict[str, None] = {}
    for checkpoint_id in answer.research:
        named.setdefault(checkpoint_id)
    for ids in answer.scopes.values():
        for checkpoint_id in ids:
            named.setdefault(checkpoint_id)
    for ids in answer.units.values():
        for checkpoint_id in ids:
            named.setdefault(checkpoint_id)
    return list(named)


#: The namespace an imported material's root is aligned in, beside its identity.
_ROOTS = "imported_material:root"


@dataclass(frozen=True)
class _Moved:
    """A unit an alignment moved: onto a local identity, or displaced to a
    fresh one (rulings R36, R37).

    `source` is the identity the unit held on its side, `None` where only an
    import's root moved; `events` are the substitutions a result holding it
    records in that side's disposition.
    """

    source: str | None
    events: tuple[IdentityEvent, ...]


@dataclass(frozen=True)
class _Aligned:
    """One side aligned: its payloads under the workspace's identities, the
    units its alignment displaced and every unit it moved, and on a Revisit the
    kept copy each reopened unit stands beside at its original alignment
    target (ruling R38)."""

    side: _Side
    displaced: dict[tuple[str, str], _Moved]
    moved: dict[tuple[str, str], _Moved]
    reopened: dict[tuple[str, str], str]


class _Aligner:
    """Aligns each side of one plan to the workspace's lineages (ruling R36).

    A side is an incoming checkpoint or a comparison state, aligned through
    what `held` holds for its own checkpoint (`history.held_identities`): for
    a member of a checkpoint the draft covers, the identities the side's lineage
    holds it under and those the workspace holds it under, a member held as
    itself included. It asks for every member a substitution names and every
    member of the checkpoints the operation materializes (`members`), and
    composes none of the answers. One source identity displaced on several
    sides takes one fresh identity, from the first side aligned.
    """

    def __init__(
        self,
        workspace: _Side,
        set_aside: frozenset[str],
        held: Mapping[str, HeldIdentities] | None,
        members: Mapping[str, Sequence[tuple[str, str, UnitRef]]],
    ) -> None:
        self.w = workspace
        self.here = _holders(workspace.papers)
        self.set_aside = set_aside
        self.held = held or {}
        #: The members of each checkpoint the operation materializes that an
        #: alignment moves, by checkpoint id: each member's family as its
        #: identity events name it, its identity, and its contribution unit.
        self.members = members
        self.minted: dict[tuple[str, str], str] = {}

    def align(self, side: _Side) -> _Aligned:
        """``side`` under the workspace's identities, with the units it moved.

        A unit takes the one local identity its lineages reach where no other
        unit of the side continues it; a unit standing at a local identity
        whose lineage it does not continue, and which nothing moves, takes a
        fresh one by the keep-both rule, a taken paper's note where it stands
        (`_standing`). On a Revisit the auxiliary ancestry holdings identify
        the original alignment target of a kept copy, where one target is
        unambiguous and no other unit continues it. The unit is offered there
        again, whether or not the workspace still holds the kept copy;
        `reopened` names that copy (rulings R38, R41).
        """
        reached, revisited = self._reached(side)
        previous: dict[str, dict[str, set[str]]] = {}
        if side.checkpoint_id in self.set_aside:
            answer = self.held.get(str(side.checkpoint_id))
            if answer is not None:
                previous, _ = self._reached(
                    side, answer.before_consideration(str(side.checkpoint_id))
                )
        # A taken paper's note is aligned under its own paper's identity and
        # stands at the workspace paper's afterwards (ruling R54), where it is
        # displaced as any unit is.
        standing = _standing(side)
        renames: dict[str, dict[str, str]] = {}
        displaced: dict[str, dict[str, str]] = {}
        reopened: dict[tuple[str, str], str] = {}
        for namespace in sorted(reached):
            continued = reached[namespace]
            held = sorted(_held(side, namespace))
            here = _held(self.w, namespace)
            continuing: dict[str, set[str]] = {}
            for unit_id in held:
                for local in continued.get(unit_id, ()):
                    continuing.setdefault(local, set()).add(unit_id)
            earlier = previous.get(namespace, {})
            previously_continuing: dict[str, set[str]] = {}
            for unit_id in held:
                for local in earlier.get(unit_id, ()):
                    previously_continuing.setdefault(local, set()).add(unit_id)
            moving: dict[str, str] = {}
            reopening: set[str] = set()
            for unit_id in held:
                reaches = continued.get(unit_id, set())
                here_id = standing.get(unit_id, unit_id)
                # Reopen at the earlier alignment target, which can differ
                # from the source's own identity. The current holdings alone
                # distinguish the retained copy from the displaced reading.
                targets = earlier.get(unit_id, set())
                target = next(iter(targets)) if len(targets) == 1 else here_id
                unambiguous = len(targets) <= 1
                alone = (
                    continuing.get(target, set()) <= {unit_id}
                    and previously_continuing.get(target, set()) <= {unit_id}
                )
                beside = reaches - {target} if alone else reaches
                if len(beside) == 1:
                    (local,) = beside
                    if (
                        local != unit_id
                        and continuing[local] == {unit_id}
                        and local in revisited.get(namespace, {}).get(unit_id, ())
                        and target in here
                        and alone
                        and unambiguous
                    ):
                        reopened[(namespace, target)] = local
                        reopening.add(unit_id)
                        if target != unit_id:
                            moving[unit_id] = target
                        continue
                if len(reaches) == 1:
                    (local,) = reaches
                    if local != unit_id and continuing[local] == {unit_id}:
                        moving[unit_id] = local
            claimed = {local for reaches in continued.values() for local in reaches} | {
                target for name, target in reopened if name == namespace
            }
            for unit_id in held:
                at = standing.get(unit_id, unit_id)
                if (
                    unit_id in moving
                    or unit_id in reopening
                    or at not in claimed
                    or at in continued.get(unit_id, ())
                ):
                    continue
                fresh = self._fresh(namespace, unit_id, side, standing)
                moving[unit_id] = fresh
                displaced.setdefault(namespace, {})[unit_id] = fresh
            if moving:
                renames[namespace] = moving
        fresh = {
            (namespace, new) for namespace, moved in displaced.items() for new in moved.values()
        }
        aligned = self._named_as_here(side, _aligned(side, renames), renames, fresh)
        return _Aligned(
            side=aligned,
            displaced=_displacements(aligned, displaced),
            moved=_displacements(aligned, renames),
            reopened=reopened,
        )

    def _named_as_here(
        self,
        before: _Side,
        aligned: _Side,
        renames: Mapping[str, Mapping[str, str]],
        fresh: set[tuple[str, str]],
    ) -> _Side:
        """A moved unit read under the workspace's label where the two differ
        only by each side's own disambiguation.

        A keep-both copy's label carries `_<short_hex>` from the identity it held
        where it was kept; that suffix is a label convenience, not an edit. A
        Stage's handle carries its prenode's, and a product's label snapshot
        follows its node. A displaced unit keeps its label for the label pass.
        """
        nodes = dict(aligned.payloads.get("node") or {})
        stages = dict(aligned.payloads.get("stage") or {})
        relabelled: dict[str, tuple[str, str]] = {}
        for old, new in (renames.get("node") or {}).items():
            payload, here = nodes.get(new), self.w.get("node", new)
            if ("node", new) in fresh or payload is None or here is None:
                continue
            label, local = payload.get("label"), here.get("label")
            if (
                isinstance(label, str)
                and isinstance(local, str)
                and label != local
                and _unsuffixed(label, old) == _unsuffixed(local, new)
            ):
                nodes[new] = dict(payload, label=local)
                relabelled[new] = (label, local)
        for old, new in (renames.get("stage") or {}).items():
            payload, here = stages.get(new), self.w.get("stage", new)
            original = before.get("stage", old)
            if ("stage", new) in fresh or payload is None or here is None or original is None:
                continue
            handle, local = payload.get("handle"), here.get("handle")
            if (
                isinstance(handle, str)
                and isinstance(local, str)
                and handle != local
                and _unsuffixed(handle, str(original.get("prenode")))
                == _unsuffixed(local, str(here.get("prenode")))
            ):
                stages[new] = dict(payload, handle=local)
        if relabelled:
            for unit_id, payload in list(stages.items()):
                products = payload.get("products")
                if not isinstance(products, list):
                    continue
                stages[unit_id] = dict(payload, products=[
                    dict(product, label_snapshot=relabelled[product["node"]][1])
                    if isinstance(product, Mapping)
                    and product.get("node") in relabelled
                    and product.get("label_snapshot") == relabelled[product["node"]][0]
                    else product
                    for product in products
                ])
        if nodes == (aligned.payloads.get("node") or {}) and stages == (
            aligned.payloads.get("stage") or {}
        ):
            return aligned
        payloads = dict(aligned.payloads)
        if nodes:
            payloads["node"] = nodes
        if stages:
            payloads["stage"] = stages
        return replace(aligned, payloads=payloads)

    def _reached(
        self, side: _Side, answer: HeldIdentities | None = None,
    ) -> tuple[dict[str, dict[str, set[str]]], dict[str, dict[str, set[str]]]]:
        """For each namespace, the local identities each of the side's units
        continues, and those of them reached through a revisited checkpoint's
        records, which a Revisit keeps (ruling R38).

        An identity under a `paper_dir` anchor is read through the identifier
        its anchor names, as the replay resolves one: a local identity under
        the workspace paper holding it now, and the side's under the side's.
        """
        if side.checkpoint_id is None:
            return {}, {}
        there = _holders(side.papers, side.versions)
        holdings = self._holdings(side, there, answer)
        reached: dict[str, dict[str, set[str]]] = {}
        revisited: dict[str, dict[str, set[str]]] = {}
        for (source, family, member), holding in holdings.items():
            namespace = _namespace(family, member)
            # C's member held as itself is read under the side's papers, an
            # identity the workspace holds otherwise under its own.
            routes = holding.routes if holding.routes is not None else frozenset(
                (identity, local) for identity in holding.side for local in holding.workspace
            )
            for identity, local in routes:
                locals_ = {_through(namespace, local, there if local == member else self.here)}
                unit_id = _through(namespace, identity, there)
                reached.setdefault(namespace, {}).setdefault(unit_id, set()).update(locals_)
                if source in self.set_aside:
                    revisited.setdefault(namespace, {}).setdefault(unit_id, set()).update(
                        locals_
                    )
        return reached, revisited

    def _holdings(
        self, side: _Side, there: Mapping[str, Mapping[str, str]],
        answer: HeldIdentities | None = None,
    ) -> dict[tuple[str, str, str], Holding]:
        """How the side and the workspace hold each member the side is aligned
        by, by checkpoint, family and identity: every member `held` names and
        each member of the checkpoints the operation materializes it answers
        for; none where `held` has no answer for the side's checkpoint."""
        answer = answer if answer is not None else self.held.get(str(side.checkpoint_id))
        if answer is None:
            return {}
        holdings = dict(answer.named)
        # A member is one member under each identity the side's papers read it
        # as: a named member answers for its other spellings.
        read = {
            (source, namespace, _through(namespace, member, there))
            for source, family, member in holdings
            for namespace in (_namespace(family, member),)
        }
        for source, members in self.members.items():
            for family, member, unit in members:
                key = (source, family, member)
                namespace = _namespace(family, member)
                if key in holdings or (
                    (source, namespace, _through(namespace, member, there)) in read
                ):
                    continue
                holding = answer.held(source, family, member, unit)
                if holding is not None:
                    holdings[key] = holding
        return holdings

    def carried(
        self, side: _Side, aligned: _Aligned, comparison: _Aligned
    ) -> frozenset[tuple[str, str]]:
        """The local identities the aligned side holds nothing at where
        ``comparison`` holds a member of its checkpoint that the side, as it
        stood before its alignment, holds under an identity it carries: under
        each identity its lineage holds that member under (`_holdings`), and as
        itself where nothing along it renames it. The side's alignment placed
        that unit elsewhere, so the comparison state answers no removal there
        (§ Default treatment).
        """
        side_id, compared_id = side.checkpoint_id, comparison.side.checkpoint_id
        if side_id is None or compared_id is None:
            return frozenset()
        there = _holders(side.papers, side.versions)
        held_as: dict[tuple[str, str], set[str]] = {}
        for (source, family, member), holding in self._holdings(side, there).items():
            if source != compared_id or holding.side == {member}:
                continue
            namespace = _namespace(family, member)
            key = (namespace, _through(namespace, member, there))
            held_as.setdefault(key, set()).update(
                _through(namespace, identity, there) for identity in holding.side
            )
        # Only a namespace one of the two alignments moved a unit in, or the
        # side's lineage renames the comparison's members in, can hold a member
        # the side carries at an identity the aligned side lacks.
        namespaces = {
            namespace
            for namespace, _ in (*aligned.moved, *comparison.moved, *held_as)
            if namespace != _ROOTS
        }
        members = {
            key: move.source for key, move in comparison.moved.items() if move.source is not None
        }
        found: set[tuple[str, str]] = set()
        for namespace in sorted(namespaces):
            own = _held(side, namespace)
            lacking = set(comparison.side.payloads.get(namespace) or {}) - set(
                aligned.side.payloads.get(namespace) or {}
            )
            for unit_id in lacking:
                member = members.get((namespace, unit_id))
                if member is None:
                    member = comparison.side.reanchored.get(unit_id, unit_id)
                member = _through(namespace, member, there)
                if held_as.get((namespace, member), {member}) & own:
                    found.add((namespace, unit_id))
        return frozenset(found)

    def _fresh(
        self, namespace: str, unit_id: str, side: _Side, standing: Mapping[str, str]
    ) -> str:
        """A displaced unit's fresh identity: its family's keep-both form, where
        it stands (`_standing`)."""
        key = (namespace, unit_id)
        if key in self.minted:
            return self.minted[key]
        c8 = str(side.checkpoint_id)[:8]
        minted = {
            fresh for (name, _), fresh in self.minted.items() if name == namespace
        }
        if namespace in _MINTED_PREFIX:
            fresh = new_uid(_MINTED_PREFIX[namespace])
        elif namespace == _ROOTS:
            imports = [
                *(side.payloads.get("imported_material") or {}).values(),
                *(self.w.payloads.get("imported_material") or {}).values(),
            ]
            roots = {payload.get("root") for payload in imports} | minted
            holder = next(
                payload for payload in imports if payload.get("root") == unit_id
            )
            fresh = _first_free(
                unit_id, c8, lambda candidate: candidate in roots,
                whole=not families.family_for("imported_material").root_is_file(holder),
            )
        elif namespace == "record_directory":
            listing = canonical_json((side.get(namespace, unit_id) or {}).get("entries"))

            def taken_directory(candidate: str) -> bool:
                if candidate in minted or side.get(namespace, candidate) is not None:
                    return True
                there = self.w.get(namespace, candidate)
                return there is not None and canonical_json(there.get("entries")) != listing

            fresh = _first_free(unit_id, c8, taken_directory, whole=True)
        elif families.SHAPE_BY_FAMILY.get(namespace) == "file":
            anchor, path = parse_file_unit_id(standing.get(unit_id, unit_id))
            held = (side.get(namespace, unit_id) or {}).get("object")
            placed = set(standing.values())

            def taken_file(candidate: str) -> bool:
                candidate_id = file_unit_id(anchor, candidate)
                if (
                    candidate_id in minted
                    or candidate_id in placed
                    or side.get(namespace, candidate_id) is not None
                ):
                    return True
                there = self.w.get(namespace, candidate_id)
                return there is not None and there.get("object") != held

            fresh = file_unit_id(anchor, _first_free(path, c8, taken_file, whole=False))
        else:
            raise ValidationError(f"a {namespace} unit takes no fresh identity.")
        self.minted[key] = fresh
        return fresh


def _unsuffixed(label: str, uid: str) -> str:
    """``label`` without the disambiguation suffix ``uid`` gives it, where it has
    one, in either case: a node's is written upper-case (ruling R39)."""
    stem, separator, tail = label.rpartition("_")
    if separator and len(tail) >= 6 and _hex_body(uid).startswith(tail.lower()):
        return stem
    return label


#: The label families whose names the store upper-cases wherever it looks one up
#: (`common.normalize_label`, `normalize_draft_handle`): a disambiguation suffix
#: is written upper-case in them (ruling R39). A Goal's label keeps its authored
#: form and is looked up by a case-folded key.
_UPPER_CASE_LABELS: frozenset[str] = frozenset({"node", "stage"})


def _suffix_form(family: str, hex_body: str) -> str:
    """A uid's hex body as a label suffix of ``family`` is written (ruling R39)."""
    return hex_body.upper() if family in _UPPER_CASE_LABELS else hex_body


def _member(event: IdentityEvent) -> tuple[str, str]:
    """The namespace and identity a substitution renames: an import's root apart
    from its identity."""
    return _namespace(event.member_family, event.source_ref), event.source_ref


def _namespace(family: str, member: str) -> str:
    """The namespace a member of ``family`` is aligned in: an import's root apart
    from its identity."""
    family = logical_family(family)
    if family == "imported_material" and not is_import_id(member):
        return _ROOTS
    return family


#: The families whose units an alignment moves: those kept both under a fresh
#: identity, and a Stage, which a prenode's copy carries.
_ALIGNED_FAMILIES: frozenset[str] = _KEEP_BOTH_FAMILIES | {"stage"}


def _alignable(
    payloads: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> tuple[tuple[str, str, UnitRef], ...]:
    """The members of a materialized checkpoint an alignment moves, from its
    payloads by family, each with the family its identity events name it by,
    its identity in the checkpoint's own terms, and the contribution unit it
    lies under there: a node's and a Stage's Goal, a file's by its anchor, a
    record directory and an import themselves, and an import's root its
    import."""
    found: list[tuple[str, str, UnitRef]] = []
    for family, units in payloads.items():
        logical = logical_family(family)
        if logical not in _ALIGNED_FAMILIES:
            continue
        for unit_id, payload in units.items():
            unit = _unit_of(family, unit_id, payload)
            if unit is None:
                continue
            found.append((logical, unit_id, unit))
            if family == "imported_material" and payload.get("root"):
                found.append((logical, str(payload["root"]), unit))
    return tuple(found)


def _members(sides: Iterable[_Side]) -> dict[str, tuple[tuple[str, str, UnitRef], ...]]:
    """The members of each materialized side's checkpoint an alignment moves,
    by checkpoint id."""
    return {side.checkpoint_id: side.members for side in sides if side.checkpoint_id}


def _unit_of(family: str, unit_id: str, payload: Mapping[str, Any]) -> UnitRef | None:
    """The contribution unit one member of a materialized checkpoint lies under
    there (§ Contribution units)."""
    if family in {"node", "stage"}:
        target = payload.get("target")
        return UnitRef("goal", str(target)) if target else None
    if families.SHAPE_BY_FAMILY.get(family) == "file":
        anchor = payload.get("anchor") or {}
        if anchor.get("kind") == "working_dir" and anchor.get("target"):
            return UnitRef("goal", str(anchor["target"]))
        if anchor.get("kind") == "paper_dir" and anchor.get("paper"):
            paper = (
                "restricted_literature_entry"
                if family == "restricted_literature_file"
                else "literature_entry"
            )
            return UnitRef(paper, str(anchor["paper"]))
        return UnitRef(family, unit_id)
    return UnitRef(family, unit_id)


def _holders(
    papers: Mapping[str, tuple[str, Mapping[str, str]]],
    versions: Mapping[str, tuple[str, str]] | None = None,
) -> dict[tuple[str, str], str]:
    """Each identifier one paper of ``papers`` holds, with that paper's identity.

    A paper taken as a workspace paper's version (``versions``) stands for its
    notes' alignment under its own identity, not the workspace paper's; an
    identifier two papers hold names neither.
    """
    standing_in = {held for held, (paper, _) in (versions or {}).items() if paper != held}
    holders: dict[tuple[str, str], str | None] = {}
    for identity, (_, identifiers) in papers.items():
        if identity in standing_in:
            continue
        for column, value in identifiers.items():
            if value:
                key = (column, str(value))
                holders[key] = identity if key not in holders else None
    return {key: identity for key, identity in holders.items() if identity is not None}


def _through(namespace: str, unit_id: str, holders: Mapping[tuple[str, str], str]) -> str:
    """``unit_id`` with its `paper_dir` anchor naming the paper that now holds
    the identifier it names, as an install's replay resolves the anchor."""
    if families.SHAPE_BY_FAMILY.get(namespace) != "file":
        return unit_id
    try:
        anchor, path = parse_file_unit_id(unit_id)
        if anchor.kind != "paper_dir" or anchor.paper is None:
            return unit_id
        ((column, value),) = _literature_entry.parse_citation_identity(anchor.paper).items()
    except (NotFoundError, ValidationError):
        # Like the replay's, an identity naming no paper resolves to none.
        return unit_id
    paper = holders.get((column, value))
    if paper is None or paper == anchor.paper:
        return unit_id
    return file_unit_id(anchor_from_json({"kind": "paper_dir", "paper": paper}), path)


def _held(side: _Side, namespace: str) -> set[str]:
    """The identities a side holds in one namespace."""
    if namespace == _ROOTS:
        return {
            str(payload["root"])
            for payload in (side.payloads.get("imported_material") or {}).values()
            if payload.get("root")
        }
    return set(side.payloads.get(namespace) or {})


def _displacements(
    side: _Side, displaced: Mapping[str, Mapping[str, str]]
) -> dict[tuple[str, str], _Moved]:
    """Each moved unit of an aligned side, by its family and the identity it took."""
    roots = dict(displaced.get(_ROOTS) or {})
    moved_roots = {new: old for old, new in roots.items()}
    imports = side.payloads.get("imported_material") or {}
    result: dict[tuple[str, str], _Moved] = {}
    for namespace, moved in displaced.items():
        if namespace == _ROOTS:
            continue
        for old, new in moved.items():
            events = [
                IdentityEvent(kind="substitution", member_family=namespace,
                              source_ref=old, local_ref=new)
            ]
            if namespace == "imported_material":
                root = str((imports.get(new) or {}).get("root"))
                if root in moved_roots:
                    events.append(
                        IdentityEvent(kind="substitution", member_family=namespace,
                                      source_ref=moved_roots.pop(root), local_ref=root)
                    )
            result[(namespace, new)] = _Moved(source=old, events=tuple(events))
    for new_root, old_root in moved_roots.items():
        holder = next(
            unit_id for unit_id, payload in imports.items() if payload.get("root") == new_root
        )
        result[("imported_material", holder)] = _Moved(
            source=None,
            events=(
                IdentityEvent(kind="substitution", member_family="imported_material",
                              source_ref=old_root, local_ref=new_root),
            ),
        )
    return result


def _aligned(side: _Side, renames: Mapping[str, Mapping[str, str]]) -> _Side:
    """``side`` with its units moved to the identities an alignment gave them.

    The renames apply at once, so one unit may take the identity another
    leaves. Every live node reference follows a renamed node, a prenode
    verdict's Stage a renamed Stage, and a report's citation a renamed record
    directory; a renamed import root moves the import holding it, a file root's
    one listed entry with it.
    """
    renames = {name: mapping for name, mapping in renames.items() if mapping}
    if not renames:
        return side
    payloads = {name: dict(units) for name, units in side.payloads.items()}
    for name, mapping in renames.items():
        if name == _ROOTS:
            units = payloads.get("imported_material") or {}
            for unit_id, payload in list(units.items()):
                root = payload.get("root")
                if root in mapping:
                    units[unit_id] = _at_root("imported_material", payload, mapping[root])
            continue
        units = payloads.get(name)
        if not units:
            continue
        if name in {"node", "stage"}:
            payloads[name] = _rekeyed(units, mapping, lambda payload, new: dict(payload, uid=new))
            if name == "node" and "node_assessment" in payloads:
                payloads["node_assessment"] = _rekeyed(
                    payloads["node_assessment"], mapping,
                    lambda payload, new: dict(payload, node=new),
                )
        elif families.SHAPE_BY_FAMILY.get(name) == "file":
            payloads[name] = _rekeyed(units, mapping, _moved_file)
        elif name == "imported_material":
            payloads[name] = _rekeyed(
                units, mapping, lambda payload, new: dict(payload, import_id=new)
            )
        elif families.SHAPE_BY_FAMILY.get(name) == "directory":
            path_field = families.family_for(name).root_field
            payloads[name] = _rekeyed(
                units, mapping,
                lambda payload, new, key=path_field: dict(payload, **{key: new}),
            )
    node_map = dict(renames.get("node") or {})
    stage_map = dict(renames.get("stage") or {})
    record_map = dict(renames.get("record_directory") or {})
    if node_map or stage_map or record_map:
        for family, units in payloads.items():
            if family in _NODE_REFERENCES or family == "communication":
                for unit_id in list(units):
                    units[unit_id] = _rebind(family, units[unit_id], node_map, stage_map, record_map)
    return replace(side, payloads=payloads)


def _bound(side: _Side, workspace: _Side) -> _Side:
    """``side`` with each change record the workspace names a node for bound as it is here.

    A change event is an append-only record whose `node`, and `target` on a
    node's row, follow the decisions on its subject: a removal clears them and a
    keep-both rebinds them to the copy it keeps. Where the workspace's copy
    names a node, the side's copy takes that binding, so the record is decided
    by its subject's decisions rather than offered for them.
    """
    held = workspace.payloads.get("change_event") or {}
    units = side.payloads.get("change_event") or {}
    rebound: dict[str, Mapping[str, Any]] = {}
    for unit_id, payload in units.items():
        mine = held.get(unit_id)
        if mine is None or mine.get("node") is None:
            continue
        bound = dict(payload, node=mine["node"])
        if payload.get("target_kind") == "node" and mine.get("target_kind") == "node":
            bound["target"] = mine.get("target")
        if bound != payload:
            rebound[unit_id] = bound
    if not rebound:
        return side
    payloads = dict(side.payloads)
    payloads["change_event"] = {**units, **rebound}
    return replace(side, payloads=payloads)


#: The evidence about a node's statement, by family (`_FOLLOWS`), with a change
#: record, which names its node as the evidence does.
_STATEMENT_EVIDENCE: tuple[str, ...] = (
    *(family for family, (subject, _) in _FOLLOWS.items() if subject == "node"),
    "change_event",
)


def _reopen_bound(
    side: _Side, workspace: _Side, reopened: Mapping[tuple[str, str], str]
) -> tuple[_Side, dict[tuple[str, str], Mapping[str, Any]]]:
    """``side`` with its evidence about each re-opened unit, and its references
    to one, bound to the kept copy.

    A Revisit leaves a unit kept both earlier at its identity (ruling R41), while
    the workspace holds the side's evidence about it on the kept copy the
    earlier consideration wrote it to. Where the workspace holds the same record
    naming the kept copy, the side's copy is bound as the workspace binds it, so
    the record takes the unit's one decision rather than being offered on its
    own. A unit both hold whose relationship names the re-opened unit on the
    side and the kept copy, not the unit, here is read the same way, as is a
    report both hold whose citation names a re-opened record directory on the
    side and its kept rename, not the directory, here (ruling R26): the earlier
    consideration wrote the side's reference to the copy, and it follows the
    unit's one decision. Answers the bound side and each bound record's own
    payload.
    """
    nodes = {unit_id: kept for (namespace, unit_id), kept in reopened.items() if namespace == "node"}
    stages = {unit_id: kept for (namespace, unit_id), kept in reopened.items() if namespace == "stage"}
    records = {
        unit_id: kept for (namespace, unit_id), kept in reopened.items()
        if namespace == "record_directory"
    }
    if not nodes and not records:
        return side, {}
    payloads = dict(side.payloads)
    referencing = {**_reopen_referenced(side, workspace, nodes), **_reopen_cited(side, workspace, records)}
    payloads.update(referencing)
    originals: dict[tuple[str, str], Mapping[str, Any]] = {}
    for family in _STATEMENT_EVIDENCE if nodes else ():
        units = side.payloads.get(family) or {}
        held = workspace.payloads.get(family) or {}
        subject = "node" if family == "change_event" else _FOLLOWS[family][1]
        paths = [
            path for path in _NODE_REFERENCES.get(family, ())
            if "[" not in path
        ] + (["target"] if family == "change_event" else [])
        bound_units: dict[str, Mapping[str, Any]] = {}
        for unit_id, payload in units.items():
            mine = held.get(unit_id)
            kept = nodes.get(str(payload.get(subject)))
            if mine is None or kept is None or mine.get(subject) != kept:
                continue
            bound = dict(payload)
            for path in paths:
                value = nodes.get(str(payload.get(path)))
                if value is not None and mine.get(path) == value:
                    bound[path] = value
            if family == "product_judgment" and payload.get("product_kind") == "prenode":
                stage = stages.get(str(payload.get("product_ref")))
                if stage is not None and mine.get("product_ref") == stage:
                    bound["product_ref"] = stage
            bound_units[unit_id] = bound
            originals[(family, unit_id)] = payload
        if bound_units:
            payloads[family] = {**units, **bound_units}
    if not originals and not referencing:
        return side, {}
    return replace(side, payloads=payloads), originals


def _reopen_referenced(
    side: _Side, workspace: _Side, nodes: Mapping[str, str]
) -> dict[str, dict[str, Mapping[str, Any]]]:
    """The side's units the workspace holds whose node relationships name a
    re-opened node where the workspace's name its kept copy and not the node,
    by family, with those elements read as the kept copy."""
    found: dict[str, dict[str, Mapping[str, Any]]] = {}
    for family, paths in _NODE_LIST_REFERENCES.items():
        units = side.payloads.get(family) or {}
        for unit_id, payload in units.items():
            mine = workspace.get(family, unit_id)
            if mine is None:
                continue
            bound = dict(payload)
            for name, sub in paths:
                elements, held = payload.get(name), mine.get(name)
                if not isinstance(elements, list) or not isinstance(held, list):
                    continue
                here = {_element_node(element, sub) for element in held}
                rebound: list[Any] = []
                for element in elements:
                    node = _element_node(element, sub)
                    kept = nodes.get(str(node))
                    if kept is not None and kept in here and node not in here:
                        element = dict(element, **{sub: kept}) if sub else kept
                    rebound.append(element)
                bound[name] = rebound
            if bound != payload:
                found.setdefault(family, dict(units))[unit_id] = bound
    return found


def _reopen_cited(
    side: _Side, workspace: _Side, records: Mapping[str, str]
) -> dict[str, dict[str, Mapping[str, Any]]]:
    """The side's reports the workspace holds whose citations name a re-opened
    record directory where the workspace's name its kept rename and not the
    directory, with those citations read as the rename."""
    units = side.payloads.get("communication") or {}
    found: dict[str, Mapping[str, Any]] = {}
    for unit_id, payload in units.items() if records else ():
        mine = workspace.get("communication", unit_id)
        report = payload.get("payload")
        if mine is None or not isinstance(report, Mapping):
            continue
        here = _cited_directories(mine)
        renames = {
            directory: kept for directory, kept in records.items()
            if kept in here and directory not in here
        }
        bound = dict(payload, payload=_record_directory.rebind_citations(report, renames))
        if renames and bound != payload:
            found[unit_id] = bound
    return {"communication": {**units, **found}} if found else {}


def _cited_directories(payload: Mapping[str, Any]) -> set[str]:
    """The record directories a report payload cites, by project-relative path."""
    report = payload.get("payload")
    artifacts = report.get("artifacts") if isinstance(report, Mapping) else None
    return {
        str(artifact.get("ref") or "").strip().replace("\\", "/")
        for artifact in artifacts or ()
        if isinstance(artifact, Mapping)
        and artifact.get("kind") == _record_directory.RECORD_DIR_ARTIFACT_KIND
    }


def _element_node(element: Any, sub: str | None) -> Any:
    """The node a relationship element names: the element, or its ``sub`` key."""
    if sub is None:
        return element
    return element.get(sub) if isinstance(element, Mapping) else None


def _rekeyed(
    units: Mapping[str, Any],
    mapping: Mapping[str, str],
    rewrite: Callable[[Any, str], Any],
) -> dict[str, Any]:
    """``units`` with each renamed key moved at once, its payload rewritten."""
    return {
        mapping.get(key, key): rewrite(payload, mapping[key]) if key in mapping else payload
        for key, payload in units.items()
    }


def _first_free(
    path: str, c8: str, taken: Callable[[str], bool], *, whole: bool
) -> str:
    """A path's deterministic rename (sharing.md, § Deterministic renames).

    `<stem>_<c8><suffix>`, or `<name>_<c8>` for a directory renamed whole, with
    `_<n>` from 2 while ``taken`` answers that the candidate is another unit's;
    the stem shortened so the name fits the limit renames are planned within
    (ruling R47).
    """
    counter = 1
    while True:
        candidate = rename_form(path, c8, counter, whole=whole)
        if not taken(candidate):
            return candidate
        counter += 1


def _moved_file(payload: Mapping[str, Any], new_id: str) -> dict[str, Any]:
    anchor, path = parse_file_unit_id(new_id)
    return dict(payload, anchor=anchor_to_json(anchor), path=path)


class _Digests:
    """The canonical digest of each side payload a plan compares, computed once.

    Side payloads decode from JSON, so equal digests, which are equal canonical
    encodings, are payloads in which `changed_fields` names nothing: a
    comparison of two side payloads looks at the fields only where their
    digests differ, and then the set-aware comparison still decides. A side payload lives as long as the plan's basis,
    so its identity keys its digest; a payload the plan builds itself has none
    and is compared field by field.
    """

    def __init__(self, sides: Iterable[_Side]) -> None:
        self._held: set[int] = {
            id(payload)
            for side in sides
            for units in side.payloads.values()
            for payload in units.values()
        }
        self._digests: dict[int, bytes] = {}

    def same(
        self, family: str, left: Mapping[str, Any], right: Mapping[str, Any]
    ) -> bool:
        """Whether `changed_fields` names nothing between two payloads."""
        if left is right:
            return True
        first, second = self._digest(left), self._digest(right)
        if first is not None and first == second:
            return True
        return not changed_fields(family, left, right)

    def _digest(self, payload: Mapping[str, Any]) -> bytes | None:
        key = id(payload)
        if key not in self._held:
            return None
        digest = self._digests.get(key)
        if digest is None:
            digest = hashlib.sha256(canonical_json(payload)).digest()
            self._digests[key] = digest
        return digest


# --- overlapping papers ---------------------------------------------------


def _overlap_offers(workspace: _Side, sources: Sequence[_Source]) -> dict[str, _Overlap]:
    """Every `overlap:` choice a plan offers, by its id (ruling R54).

    An incoming side's overlapping paper is offered against each workspace paper
    it overlaps that the workspace's scope carries and the side leaves
    unclaimed, unless every comparison state answering for its part sets the
    same paper apart unchanged. Sides offering one paper against one workspace
    paper share its choice.
    """
    offering: dict[tuple[str, str], list[str]] = {}
    found: dict[tuple[str, str], _Apart] = {}
    for source in sources:
        for paper, apart in sorted(source.side.apart.items()):
            if _settled_apart(source, paper, apart):
                continue
            for held in apart.held:
                if held not in source.side.unclaimed or workspace.get("literature_entry", held) is None:
                    continue
                offering.setdefault((paper, held), []).append(source.side.label)
                found.setdefault((paper, held), apart)
    offers: dict[str, _Overlap] = {}
    for (paper, held), labels in sorted(offering.items()):
        apart = found[(paper, held)]
        _, left_out = _version_identifiers(workspace, held, apart.payload)
        offers[f"overlap:literature_entry:{paper}:literature_entry:{held}"] = _Overlap(
            paper=paper,
            held=held,
            sides=tuple(labels),
            family=apart.family,
            fields=tuple(f"identifiers.{column}" for column in left_out),
        )
    return offers


def _settled_apart(source: _Source, paper: str, apart: _Apart) -> bool:
    """Whether every comparison state answering for an overlapping paper's part
    sets the same paper apart, with the same payload and note files."""
    answer = source.units.get((apart.family, paper))
    if answer is None:
        scope_key = families.SCOPE_KEY_BY_FAMILY.get(apart.family)
        answer = source.research if scope_key is None else source.scopes.get(scope_key, ())
    compared = [side for side in answer if side.covers(apart.family)]
    if not compared:
        return False
    notes = {key: payload.get("object") for key, payload in apart.files.items()}
    for side in compared:
        earlier = side.apart.get(paper)
        if (
            earlier is None
            or changed_fields("literature_entry", earlier.payload, apart.payload)
            or {key: payload.get("object") for key, payload in earlier.files.items()} != notes
        ):
            return False
    return True


def _versions(basis: _Basis) -> tuple[_Basis, tuple[tuple[str, ...], ...]]:
    """The basis a resolution reads, with each applied `overlap:` answer taken,
    and the sets of conflicting `overlap:` answers (ruling R54).

    Answers taking two papers as one workspace paper's version, or one paper as
    the versions of two, conflict: none of them applies. Where an answer that
    no conflict voids takes a paper, the sides are built again with it the
    side's copy of the workspace paper, in the side and in each of its
    comparison states that sets the same paper apart, before they are aligned
    to the workspace's lineages (ruling R36).
    """
    taken = [
        (choice_id, overlap, basis.answers[choice_id])
        for choice_id, overlap in sorted(basis.overlaps.items())
        if basis.answers.get(choice_id) in overlap.sides
    ]
    if not taken or basis.rebuild is None:
        return basis, ()
    papers_of: dict[str, set[str]] = {}
    helds_of: dict[str, set[str]] = {}
    for _, overlap, _ in taken:
        papers_of.setdefault(overlap.held, set()).add(overlap.paper)
        helds_of.setdefault(overlap.paper, set()).add(overlap.held)
    conflicting = [
        (choice_id, overlap)
        for choice_id, overlap, _ in taken
        if len(papers_of[overlap.held]) > 1 or len(helds_of[overlap.paper]) > 1
    ]
    void = {choice_id for choice_id, _ in conflicting}
    applied = [(overlap, label) for choice_id, overlap, label in taken if choice_id not in void]
    _digests(basis)
    by_side: dict[str, list[tuple[str, str]]] = {}
    for overlap, label in applied:
        by_side.setdefault(label, []).append((overlap.paper, overlap.held))
    sources, base = basis.rebuild(by_side) if by_side else (basis.sources, basis.base)
    working = replace(
        basis,
        answers={
            choice_id: answer for choice_id, answer in basis.answers.items()
            if choice_id not in void
        },
        sources=sources,
        base=base,
        taken={overlap.held: label for overlap, label in applied},
    )
    return working, _overlap_sets(conflicting)


def _version_identifiers(
    workspace: _Side, held: str, payload: Mapping[str, Any]
) -> tuple[dict[str, str], tuple[str, ...]]:
    """A taken paper's identifiers as the workspace paper's version, and the
    columns of the incoming ones it leaves out (ruling R69).

    The version carries the workspace paper's identifiers and each of the
    incoming paper's that no other workspace paper holds; it leaves out one
    another workspace paper holds, and one whose column the workspace paper
    fills with another value.
    """
    identifiers = {
        column: str(value) for column, value in workspace.papers[held][1].items() if value
    }
    elsewhere = {
        (column, str(value))
        for paper, (_, others) in workspace.papers.items()
        if paper != held
        for column, value in others.items()
        if value
    }
    left_out: list[str] = []
    for column, _ in _literature_entry.IDENTITY_KINDS:
        value = (payload.get("identifiers") or {}).get(column)
        if not value or identifiers.get(column) == str(value):
            continue
        if column in identifiers or (column, str(value)) in elsewhere:
            left_out.append(column)
        else:
            identifiers[column] = str(value)
    return identifiers, tuple(left_out)


def _taken(side: _Side, takes: Sequence[tuple[str, str]], workspace: _Side) -> _Side:
    """``side`` with each overlapping paper it sets apart against a workspace paper
    taken as that paper's version (rulings R54, R69): under its identity, with
    the identifiers `_version_identifiers` gives it and its change events about
    it, and its note files among the side's under their own anchor."""
    takes = [
        (paper, held) for paper, held in takes
        if paper in side.apart and held in side.apart[paper].held
    ]
    if not takes:
        return side
    payloads = {name: dict(units) for name, units in side.payloads.items()}
    papers = dict(side.papers)
    apart = dict(side.apart)
    versions = dict(side.versions)
    for paper, held in takes:
        part = apart.pop(paper)
        identifiers, _ = _version_identifiers(workspace, held, part.payload)
        payloads.setdefault("literature_entry", {})[held] = dict(
            part.payload,
            identity=_literature_entry.citation_identity(identifiers),
            identifiers=identifiers,
        )
        papers[held] = (part.family, identifiers)
        versions[held] = (paper, part.family)
        # Its notes stay under its own anchor while the side is aligned to the
        # lineages, so a substitution recorded for one reaches that note alone;
        # `_reanchored` stands them under the workspace paper's afterwards.
        for key, payload in part.files.items():
            payloads.setdefault("research_file", {})[key] = payload
        for key, payload in part.events.items():
            payloads.setdefault("change_event", {})[key] = dict(payload, target=held)
    return replace(
        side,
        payloads=payloads,
        papers=papers,
        apart=apart,
        unclaimed=side.unclaimed - {held for _, held in takes},
        versions=versions,
    )


def _local_paper(
    held: str, workspace: _Side, base: _Side | None, local: frozenset[tuple[str, str]]
) -> bool:
    """Whether a Move Base carries a workspace paper as local work (§ Move Base):
    its own contribution unit is carried or pending, or the base supplies no
    comparison value for it."""
    family = workspace.papers[held][0]
    if base is None or not base.covers(family) or held in base.unclaimed:
        return True
    return (family, held) in local


def _adopting(side: _Side, adopted: frozenset[str]) -> _Side:
    """A Move Base's target with each workspace paper in ``adopted``, which is not
    local work, claimed again, and each target paper overlapping only such papers
    back among the target's units with its note files and change events: the
    target's reading of them is adopted (ruling R68)."""
    if not adopted or not (side.unclaimed & adopted):
        return side
    payloads = {name: dict(units) for name, units in side.payloads.items()}
    apart = dict(side.apart)
    for paper, part in sorted(side.apart.items()):
        if not set(part.held) <= adopted:
            continue
        del apart[paper]
        payloads.setdefault("literature_entry", {})[paper] = part.payload
        for key, payload in part.files.items():
            payloads.setdefault("research_file", {})[key] = payload
        for key, payload in part.events.items():
            payloads.setdefault("change_event", {})[key] = payload
    return replace(side, payloads=payloads, apart=apart, unclaimed=side.unclaimed - adopted)


def _standing(side: _Side) -> dict[str, str]:
    """Each note file of a paper an answer took as a workspace paper's version,
    by its identity under its own paper, with the identity it stands at under
    the workspace paper's `paper_dir` anchor (ruling R54)."""
    moving = {paper: held for held, (paper, _) in side.versions.items() if paper != held}
    if not moving:
        return {}
    standing: dict[str, str] = {}
    for key, payload in (side.payloads.get("research_file") or {}).items():
        paper = _note_paper(payload)
        if paper in moving:
            _, path = parse_file_unit_id(key)
            standing[key] = file_unit_id(
                anchor_from_json({"kind": "paper_dir", "paper": moving[paper]}), path
            )
    return standing


def _reanchored(aligned: _Aligned) -> _Aligned:
    """A side aligned to the workspace's lineages, with each note file of a paper
    an answer took as a workspace paper's version standing under that paper's
    `paper_dir` anchor, the identity it had under its own kept in `reanchored`.
    A note the alignment moved already stands at the workspace identity its
    lineage continues; the units the alignment reopened, displaced or moved are
    named as they now stand."""
    side = aligned.side
    standing = _standing(side)
    if not standing:
        return aligned
    notes = side.payloads.get("research_file") or {}
    placed: dict[str, Mapping[str, Any]] = {}
    for key, payload in notes.items():
        if key in standing:
            anchor, _ = parse_file_unit_id(standing[key])
            placed[standing[key]] = dict(payload, anchor=anchor_to_json(anchor))
        else:
            placed[key] = payload
    payloads = dict(side.payloads)
    payloads["research_file"] = placed
    reanchored = {**side.reanchored, **{new: old for old, new in standing.items()}}

    def named(units: Mapping[tuple[str, str], Any]) -> dict[tuple[str, str], Any]:
        return {
            (namespace, standing.get(unit_id, unit_id) if namespace == "research_file" else unit_id): value
            for (namespace, unit_id), value in units.items()
        }

    return _Aligned(
        side=replace(side, payloads=payloads, reanchored=reanchored),
        displaced=named(aligned.displaced),
        moved=named(aligned.moved),
        reopened=named(aligned.reopened),
    )


def _overlap_sets(conflicting: Sequence[tuple[str, _Overlap]]) -> tuple[tuple[str, ...], ...]:
    """Conflicting `overlap:` answers in sets, two sharing a set when they name a
    common paper, directly or through others of them."""
    parent: dict[str, str] = {}

    def root(name: str) -> str:
        while parent.setdefault(name, name) != name:
            name = parent[name]
        return name

    for _, overlap in conflicting:
        parent[root(f"paper:{overlap.paper}")] = root(f"held:{overlap.held}")
    sets: dict[str, list[str]] = {}
    for choice_id, overlap in conflicting:
        sets.setdefault(root(f"held:{overlap.held}"), []).append(choice_id)
    return tuple(sorted(tuple(sorted(ids)) for ids in sets.values()))


def _digests(basis: _Basis) -> _Digests:
    """The basis's payload digests, over every side it compares."""
    if basis.digests is None:
        basis.digests = _Digests(
            [
                basis.workspace,
                *([] if basis.base is None else [basis.base]),
                *(source.side for source in basis.sources),
                *(side for source in basis.sources for side in source.comparisons),
            ]
        )
    return basis.digests


# --- the plan -------------------------------------------------------------


def _plan(basis: _Basis) -> ReconciliationPlan:
    working, overlap_conflicts = _versions(basis)
    resolution = _resolved(working)
    basis.resolution = resolution
    choices = dict(sorted(resolution.choices.items()))
    return ReconciliationPlan(
        operation=basis.operation,
        sources=tuple(source.side.label for source in basis.sources),
        selections={
            _key(ref): choice.selected
            for choice in choices.values()
            if choice.choice_id.startswith("unit:") and choice.selected is not None
            for ref in (choice.unit,)
        },
        substitutions=_ordered(
            event for _, _, event in resolution.events if event.kind == "substitution"
        ),
        removals=_ordered(
            [event for _, _, event in resolution.events if event.kind == "removal"]
            + [event for _, event in resolution.local_removals]
        ),
        label_renames=dict(sorted(resolution.label_renames.items())),
        assessments=dict(sorted(resolution.assessments.items())),
        non_ordered=dict(sorted(resolution.non_ordered.items())),
        trust_policy=basis.policy,  # type: ignore[arg-type]
        prefer_source=basis.prefer_source,
        choices=choices,
        unresolved=tuple(
            choice_id for choice_id, choice in choices.items() if choice.selected is None
        ),
        conflicts=tuple(sorted((*resolution.conflicts, *overlap_conflicts))),
        writes={
            _key(UnitRef(resolution.real_family(family, unit_id, payload), unit_id)): payload
            for (family, unit_id), payload in sorted(resolution.writes.items())
        },
        deletions=tuple(
            sorted(
                (
                    UnitRef(
                        resolution.real_family(
                            family, unit_id, basis.workspace.get(family, unit_id)
                        ),
                        unit_id,
                    )
                    for family, unit_id in resolution.deletions
                ),
                key=lambda ref: (ref.family, ref.unit_id),
            )
        ),
        stage_content_dirty=resolution.stage_content_dirty,
        basis=basis,
    )


def _resolved(basis: _Basis) -> _Resolution:
    """The basis resolved under its answers, the support answers applied as the
    rule decides them (sharing.md, § Keep-both, removals and support).

    With no support answer the one resolution is the plan. Otherwise the
    resolution with no support answer applied gives the units' facts, which
    depend only on the other answers and are kept on the basis while those stay
    the same; `_decide_support` reads which answers apply from the facts alone,
    and one more resolution applies them. An answer the plan cannot carry out
    there, an `include` of a unit another decision removes, conflicts on its
    own, named alone, and the answers are decided again without it.
    """
    if not basis.support:
        resolution = _Resolution(basis)
        resolution.run()
        return resolution
    others = frozenset(
        (choice_id, answer) for choice_id, answer in basis.answers.items()
        if choice_id not in basis.support
    )
    unanswered = basis.facts.get(others)
    if unanswered is None:
        unanswered = _Resolution(basis)
        unanswered.run()
        basis.facts.clear()
        basis.facts[others] = unanswered
    facts = _SupportFacts(unanswered)
    answered = [
        _answered(unanswered, choice_id, entry)
        for choice_id, entry in sorted(basis.support.items())
    ]
    refused: set[str] = set()
    while True:
        applied, conflicting = _decide_support(
            [answer for answer in answered if answer.choice_id not in refused], facts
        )
        conflicted = frozenset(conflicting | refused)
        if not applied and not conflicted:
            # Applying nothing leaves the resolution the facts were read from.
            return unanswered
        resolution = _Resolution(basis, applied, conflicted)
        resolution.run()
        failed = {
            choice_id for choice_id in applied if not resolution.needs(basis.support[choice_id])
        }
        if not failed:
            named = _connected([answer for answer in answered if answer.choice_id in conflicting])
            resolution.conflicts = tuple(sorted(
                [tuple(sorted(answer.choice_id for answer in part)) for part in named]
                + [(choice_id,) for choice_id in refused]
            ))
            return resolution
        refused |= failed


# --- which support answers apply ----------------------------------------------


@dataclass(frozen=True)
class _Answered:
    """One support answer as the rule reads it: an `include` with the side it
    takes the unit from, or an `exclude`, and the two units its choice names."""

    choice_id: str
    include: bool
    side: str | None
    unit: tuple[str, str]
    related: tuple[str, str]
    field: str


def _answered(
    resolution: _Resolution, choice_id: str, entry: tuple[str, UnitRef, UnitRef]
) -> _Answered:
    answer, unit, related = entry
    include = answer != EXCLUDE
    side: str | None = None
    if include:
        holders = resolution._holders(related.family, related.unit_id)
        side = holders[0] if answer == INCLUDE and len(holders) == 1 else answer
    return _Answered(
        choice_id=choice_id,
        include=include,
        side=side,
        unit=(unit.family, unit.unit_id),
        related=(related.family, related.unit_id),
        field=_required_field(unit.family, related.family) or "",
    )


class _SupportFacts:
    """What the plan holds of a unit with no support answer applied: whether it
    is present, whether the workspace holds it, the units its write requires,
    and those it requires when brought from a side."""

    def __init__(self, resolution: _Resolution) -> None:
        self.r = resolution
        self._brought: dict[tuple[tuple[str, str], str, str], frozenset[str]] = {}

    def present(self, unit: tuple[str, str]) -> bool:
        return self.r._result_payload(*unit) is not None

    def held(self, unit: tuple[str, str]) -> bool:
        return self.r.w.get(*unit) is not None

    def written(self, unit: tuple[str, str], field_name: str) -> frozenset[str]:
        payload = self.r.writes.get(unit)
        return frozenset() if payload is None else _references(payload.get(field_name))

    def brought(self, unit: tuple[str, str], side: str, field_name: str) -> frozenset[str]:
        key = (unit, side, field_name)
        if key not in self._brought:
            payload = self.r._written_from(unit[0], unit[1], side)()
            self._brought[key] = (
                frozenset() if payload is None else _references(payload.get(field_name))
            )
        return self._brought[key]


def _references(value: Any) -> frozenset[str]:
    if isinstance(value, list):
        return frozenset(str(element) for element in value if isinstance(element, str))
    return frozenset((value,)) if isinstance(value, str) else frozenset()


#: The most answers of one group its bounds may leave open for the search to
#: find its consistent readings; past it the open answers conflict.
_OPEN_LIMIT = 12


def _decide_support(
    answers: Sequence[_Answered], facts: _SupportFacts
) -> tuple[frozenset[str], set[str]]:
    """The answers that apply and those that conflict (sharing.md, § Keep-both,
    removals and support).

    Each group of answers naming a common unit is decided on its own: where it
    has one consistent reading, applying no contradicting answers, that
    reading's answers apply; otherwise the answers the readings differ on and
    the contradicting ones conflict, or all of the group where no reading is
    consistent, and the rest of the group is decided again, in the groups it
    forms without them.
    """
    applied: set[str] = set()
    conflicting: set[str] = set()
    queue = _connected(answers)
    while queue:
        group = queue.pop()
        readings = _Grounded(group, facts).readings()
        found: set[str]
        if isinstance(readings, set):
            found = readings
        elif len(readings) == 1 and not _contradicting(group, readings[0]):
            applied |= readings[0]
            continue
        elif not readings:
            found = {answer.choice_id for answer in group}
        else:
            found = set(frozenset.union(*readings) - frozenset.intersection(*readings))
            for reading in readings:
                found |= _contradicting(group, reading)
        conflicting |= found
        queue.extend(_connected([answer for answer in group if answer.choice_id not in found]))
    return frozenset(applied), conflicting


def _connected(answers: Sequence[_Answered]) -> list[list[_Answered]]:
    """The answers in groups, two answers sharing a group when they name a common
    unit, directly or through others."""
    parent: dict[tuple[str, str], tuple[str, str]] = {}

    def root(unit: tuple[str, str]) -> tuple[str, str]:
        while parent.setdefault(unit, unit) != unit:
            parent[unit] = parent[parent[unit]]
            unit = parent[unit]
        return unit

    for answer in answers:
        parent[root(answer.unit)] = root(answer.related)
    groups: dict[tuple[str, str], list[_Answered]] = {}
    for answer in answers:
        groups.setdefault(root(answer.unit), []).append(answer)
    return sorted(groups.values(), key=lambda group: group[0].choice_id)


class _Grounded:
    """The answers of one group a reading grounds (sharing.md, § Keep-both,
    removals and support): reached from none, each in turn because its need
    holds, a unit brought or declined judged by the answers reached before it,
    and whether a unit stays undeclined, or is brought, judged by the reading.
    A consistent reading is a fixed point.
    """

    def __init__(self, group: Sequence[_Answered], facts: _SupportFacts) -> None:
        self.group = list(group)
        self.facts = facts
        self.requiring: dict[tuple[str, str], list[_Answered]] = {}
        self.required: dict[tuple[str, str], list[_Answered]] = {}
        for answer in self.group:
            self.requiring.setdefault(answer.unit, []).append(answer)
            self.required.setdefault(answer.related, []).append(answer)

    def __call__(self, reading: frozenset[str]) -> frozenset[str]:
        chosen = [answer for answer in self.group if answer.choice_id in reading]
        declined_by_reading = {answer.unit for answer in chosen if not answer.include}
        brought_by_reading = {answer.related for answer in chosen if answer.include}
        reached: set[str] = set()
        brought: dict[tuple[str, str], set[str]] = {}
        declined: set[tuple[str, str]] = set()
        work = list(self.group)
        while work:
            answer = work.pop()
            if answer.choice_id in reached or not self._needs(
                answer, brought, declined, declined_by_reading, brought_by_reading
            ):
                continue
            reached.add(answer.choice_id)
            if answer.include:
                sides = brought.setdefault(answer.related, set())
                if answer.side not in sides:
                    sides.add(str(answer.side))
                    work.extend(self.requiring.get(answer.related, ()))
            elif answer.unit not in declined:
                declined.add(answer.unit)
                work.extend(self.required.get(answer.unit, ()))
        return frozenset(reached)

    def _needs(
        self,
        answer: _Answered,
        brought: Mapping[tuple[str, str], set[str]],
        declined: set[tuple[str, str]],
        declined_by_reading: set[tuple[str, str]],
        brought_by_reading: set[tuple[str, str]],
    ) -> bool:
        facts, unit, related, name = self.facts, answer.unit, answer.related, answer.field
        from_sides = any(
            related[1] in facts.brought(unit, side, name) for side in brought.get(unit, ())
        )
        written = related[1] in facts.written(unit, name)
        missing = not facts.present(related) or (related in declined and not facts.held(related))
        if answer.include:
            return (written or from_sides) and unit not in declined_by_reading and missing
        return (written or from_sides) and missing and related not in brought_by_reading

    def settle(
        self, must: frozenset[str], may: frozenset[str]
    ) -> tuple[frozenset[str], frozenset[str]] | None:
        """The bounds of the consistent readings applying at least ``must`` and
        at most ``may``, closed in: `None` where there are none.

        Grounding reverses inclusion, so such a reading applies every answer
        grounded with the reading taken as ``may`` and only answers grounded with
        it taken as ``must``; the bounds close in on each other until they stop,
        and where they meet they are a consistent reading.
        """
        while must <= may:
            narrowed = (must | self(may), may & self(must))
            if narrowed == (must, may):
                return must, may
            must, may = narrowed
        return None

    def tried(
        self, bounds: tuple[frozenset[str], frozenset[str]] | None
    ) -> tuple[frozenset[str], frozenset[str]] | None:
        """The bounds closed in further by trying each open answer both ways:
        what both trials settle alike is settled, and a trial whose bounds cross
        settles its answer the other way. Each trial only narrows, so the bounds
        this stops at are the same in whatever order the answers are tried."""
        while bounds is not None:
            start = bounds
            for answer in sorted(bounds[1] - bounds[0]):
                must, may = bounds
                if answer in must or answer not in may:
                    continue
                applying = self.settle(must | {answer}, may)
                leaving = self.settle(must, may - {answer})
                if applying is None or leaving is None:
                    bounds = applying or leaving
                else:
                    bounds = self.settle(applying[0] & leaving[0], applying[1] | leaving[1])
                if bounds is None:
                    return None
            if bounds == start:
                return bounds
        return None

    def readings(self) -> list[frozenset[str]] | set[str]:
        """Every consistent reading of the group, found by trying the answers its
        bounds leave open each way, one inside another; the open answers
        themselves where they are more than `_OPEN_LIMIT`."""
        bounds = self.tried(self.settle(frozenset(), frozenset(a.choice_id for a in self.group)))
        if bounds is None:
            return []
        if len(bounds[1] - bounds[0]) > _OPEN_LIMIT:
            return set(bounds[1] - bounds[0])
        found: list[frozenset[str]] = []

        def trial(bounds: tuple[frozenset[str], frozenset[str]] | None) -> None:
            if bounds is None:
                return
            must, may = bounds
            if must == may:
                found.append(must)
                return
            answer = min(may - must)
            trial(self.settle(must | {answer}, may))
            trial(self.settle(must, may - {answer}))

        trial(bounds)
        return sorted(found, key=sorted)


def _contradicting(group: Sequence[_Answered], reading: frozenset[str]) -> set[str]:
    """The answers a reading applies that contradict one another: `include`
    answers taking one unit from different sides, and an `include` of a unit
    beside an `exclude` declining it."""
    taking: dict[tuple[str, str], dict[str, list[str]]] = {}
    declining: dict[tuple[str, str], list[str]] = {}
    for answer in group:
        if answer.choice_id not in reading:
            continue
        if answer.include:
            taking.setdefault(answer.related, {}).setdefault(str(answer.side), []).append(
                answer.choice_id
            )
        else:
            declining.setdefault(answer.unit, []).append(answer.choice_id)
    contradicting: set[str] = set()
    for unit, by_side in taking.items():
        if len(by_side) > 1 or unit in declining:
            contradicting.update(choice_id for ids in by_side.values() for choice_id in ids)
            contradicting.update(declining.get(unit, ()))
    return contradicting


def _key(ref: UnitRef) -> str:
    return f"{ref.family}:{ref.unit_id}"


def _unit_order(item: tuple[UnitRef, Any]) -> tuple[str, str]:
    return (item[0].family, item[0].unit_id)


def _ordered(events: Iterable[IdentityEvent]) -> tuple[IdentityEvent, ...]:
    unique: dict[tuple[Any, ...], IdentityEvent] = {}
    for event in events:
        unique[(event.kind, event.member_family, event.source_ref, event.local_ref, event.decision)] = event
    return tuple(unique[key] for key in sorted(unique, key=lambda key: tuple(str(part) for part in key)))


def _holds(side: _Side, unit: UnitRef) -> bool:
    """Whether ``side`` holds ``unit`` under that family and identity.

    A side keys a paper under the logical family it shares with its pair, so the
    family holding it there is read from its payload (ruling R19): a paper the
    side holds under the other literature family is not that unit.
    """
    logical = logical_family(unit.family)
    payload = side.get(logical, unit.unit_id)
    return payload is not None and (
        carrying_family(logical, unit.unit_id, payload, side.papers) == unit.family
    )


# --- one resolution -------------------------------------------------------


@dataclass
class _Decision:
    """What was decided about one unit, by the time its writes are assembled.

    `taken` is the side a unit the workspace lacks is written from, and
    `proposers` the sides that offered it; `main` is the `unit:` selection of a
    unit the workspace holds, `main_sources` the sides that choice concerns and
    `group_sources` those of each group's choice, and
    `groups` each other group's selected side;
    `removal` is a removal's decision and `removal_sources` the sides that
    removed the unit. `follows` names the subject whose decision this unit takes;
    `adopt` marks a unit a Move Base takes from the target outright.
    """

    family: str
    unit_id: str
    taken: str | None = None
    proposers: tuple[str, ...] = ()
    main: str | None = None
    main_sources: tuple[str, ...] = ()
    group_sources: dict[str, tuple[str, ...]] = field(default_factory=dict)
    groups: dict[str, str | None] = field(default_factory=dict)
    removal: str | None = None
    removal_sources: tuple[str, ...] = ()
    follows: tuple[str, str] | None = None
    adopt: bool = False


class _Resolution:
    """One pass over the basis under its answers: decide, assemble, select.

    ``applied`` names the support answers this pass applies. `forced_effect`
    records each unit an `include` took that the pass would otherwise leave
    out, and `declined` each unit an `exclude` kept from being written, with
    how to build the payload it would otherwise have had: the two needs a
    support answer holds by.
    """

    def __init__(
        self,
        basis: _Basis,
        applied: frozenset[str] = frozenset(),
        conflicted: frozenset[str] = frozenset(),
    ) -> None:
        self.b = basis
        self.applied = applied
        self.conflicted = conflicted
        self.conflicts: tuple[tuple[str, ...], ...] = ()
        self.w = basis.workspace
        self.same = _digests(basis).same
        self.move_base = basis.operation == "move_base"
        self.choices: dict[str, Choice] = {}
        self.decisions: dict[tuple[str, str], _Decision] = {}
        self.writes: dict[tuple[str, str], dict[str, Any]] = {}
        self.write_source: dict[tuple[str, str], str] = {}
        self.deletions: set[tuple[str, str]] = set()
        self.events: list[tuple[str, UnitRef | None, IdentityEvent]] = []
        self.offers: list[tuple[str, UnitRef | None, bool]] = []
        self.local_removals: list[tuple[UnitRef, IdentityEvent]] = []
        self.subs: dict[str, dict[str, str]] = {}
        self.stage_subs: dict[str, dict[str, str]] = {}
        self.record_renames: dict[str, dict[str, str]] = {}
        self.copies: dict[tuple[str, str], tuple[str, str]] = {}
        # Each side's unit, by the identity it stands at, that the result holds
        # at a kept copy rather than there.
        self.kept_apart: set[tuple[str, str, str]] = set()
        self.concerns: dict[str, list[dict[str, Any]]] = {}
        self.label_renames: dict[str, str] = {}
        # Each renamed unit's name before the label pass renamed it, keyed as
        # `label_renames` is.
        self.renamed_from: dict[str, str] = {}
        self.assessments: dict[str, dict[str, Any]] = {}
        self.non_ordered: dict[str, dict[str, Any]] = {}
        self.stage_content_dirty: dict[str, dict[str, bool]] = {}
        self.forced_take: dict[tuple[str, str], str] = {}
        self.forced_decline: set[tuple[str, str]] = set()
        self.forced_effect: set[tuple[str, str]] = set()
        self.declined: dict[tuple[str, str], list[Callable[[], Mapping[str, Any] | None]]] = {}
        self.parts: dict[tuple[str, str, str], tuple[_Side, ...]] = {}
        # Each kept copy of a node, and each kept rename of a record directory,
        # a one-copy answer removes, with the workspace's own identity its
        # source identity is re-mapped to.
        self.retired: dict[str, str] = {}
        self.retired_records: dict[str, str] = {}
        # Each node's lock and review selection that the sides disagreed on, by
        # its uid and the `node_assessment` field: the sides whose value
        # differed from the workspace's, and the side the result took it from.
        self.assessed: dict[tuple[str, str], tuple[tuple[str, ...], str]] = {}
        # Each side's nodes by label, for a cascade record's anchor.
        self.labelled: dict[str, dict[str, str]] = {}
        self.displaced: dict[tuple[str, str], tuple[str, str]] = {}
        for source in basis.sources:
            for key, displacement in source.displaced.items():
                if displacement.source is not None:
                    self.displaced.setdefault(key, (displacement.source, source.side.label))
        for choice_id in sorted(applied):
            answer, unit, related = basis.support[choice_id]
            if answer == EXCLUDE:
                self.forced_decline.add((unit.family, unit.unit_id))
                continue
            holders = self._holders(related.family, related.unit_id)
            if answer == INCLUDE and len(holders) == 1:
                self.forced_take[(related.family, related.unit_id)] = holders[0]
            elif answer in holders:
                self.forced_take[(related.family, related.unit_id)] = answer
        self.node_goal = self._node_goals()

    # -- the pass

    def run(self) -> None:
        universe = self._universe()
        # A change record of a lock or a review follows the node's trust
        # selection, which is made once the result's nodes are assembled.
        assessed = [key for key in universe if self._recorded_by_assessment(*key)]
        later = set(assessed)
        for family, unit_id in universe:
            if (family, unit_id) not in later:
                self._decide(family, unit_id)
        for family, unit_id in universe:
            self._mint_substitutions(family, unit_id)
        for family, unit_id in universe:
            self._assemble(family, unit_id)
        self._retire_copies()
        self._prune_orphans()
        self._assess()
        for family, unit_id in assessed:
            self._decide(family, unit_id)
            self._assemble(family, unit_id)
        self._labels()
        self._directory_roots()
        self._support()
        self._answered_support()
        self._displaced_events()
        self._overlaps()
        self._stage_freshness()

    def _recorded_by_assessment(self, family: str, unit_id: str) -> bool:
        """Whether a unit is a change record of a node's lock or review."""
        if family != "change_event":
            return False
        sides = (self.w, *(source.side for source in self.b.sources))
        payload = next(
            (side.get(family, unit_id) for side in sides if side.get(family, unit_id) is not None),
            None,
        )
        return payload is not None and _recorded(payload)[0] == "node_assessment"

    def _universe(self) -> list[tuple[str, str]]:
        """Every unit to decide, each subject before the units that follow it."""
        first = ("goal", "cluster_graph", "node", "literature_entry")
        names = [*first] + [
            name for name in families.FAMILY_NAMES
            if name not in first and name != "node_assessment" and name not in _PAIRED
        ]
        units: list[tuple[str, str]] = []
        for family in names:
            if family not in families.FAMILY_REGISTRY or not self.w.covers(family):
                continue
            keys: set[str] = set(self.w.payloads.get(family) or {})
            for source in self.b.sources:
                if not source.side.covers(family):
                    continue
                keys.update(source.side.payloads.get(family) or {})
                for comparison in source.comparisons:
                    if comparison.covers(family):
                        keys.update(comparison.payloads.get(family) or {})
            units.extend((family, unit_id) for unit_id in sorted(keys))
        return units

    # -- deciding

    def _decide(self, family: str, unit_id: str) -> None:
        decision = _Decision(family, unit_id)
        self.decisions[(family, unit_id)] = decision
        sources = [
            source for source in self.b.sources
            if self._comparable(family, unit_id, (self.w, source.side))
            and not self._goes_with_copy(source, family, unit_id)
            and (family, unit_id) not in source.reopened_evidence
        ]
        if not sources:
            return
        w = self.w.get(family, unit_id)
        if self.move_base:
            source = sources[0]
            base = self.b.base
            b_covers = base is not None and self._comparable(
                family, unit_id, (base,), among=(self.w, source.side, base)
            )
            b = base.get(family, unit_id) if base is not None and b_covers else None
            t = source.side.get(family, unit_id)
            if b is not None and w is None:
                self._local_removal(decision, source, t, b)
                return
            if not self._local_work(family, unit_id, w, t, b, b_covers):
                decision.adopt = True
                return
        presence = {
            source.side.label: _presence(
                family, w, source.side.get(family, unit_id),
                self._comps(
                    source, family, unit_id,
                    removal=w is not None and source.side.get(family, unit_id) is None,
                ),
                self.same,
            )
            for source in sources
        }
        if w is None:
            self._decide_absent(decision, sources, presence)
        else:
            self._decide_present(decision, sources, presence, w)

    def _decide_absent(
        self, decision: _Decision, sources: list[_Source], presence: Mapping[str, str | None]
    ) -> None:
        family, unit_id = decision.family, decision.unit_id
        key = (family, unit_id)
        proposing = [
            s for s in sources if presence[s.side.label] in {"addition", "readd", "ambiguous"}
        ]
        forced = self._forced(family, unit_id)
        if not proposing:
            if forced is not None:
                decision.taken = forced
                self.forced_effect.add(key)
                self._offer(forced, self._contribution_of(family, unit_id, forced), True)
            return
        labels = tuple(s.side.label for s in proposing)
        decision.proposers = labels
        additions = all(presence[label] == "addition" for label in labels)
        if family == "change_event":
            cascade_candidates = [
                (source, _inheritance_payload(source.side.get(family, unit_id) or {}))
                for source in proposing
            ]
            if any(payload.get("cause") for _, payload in cascade_candidates):
                decision.taken = next((
                    source.side.label for source, payload in cascade_candidates
                    if self._takes_inheritance_record(source, payload)
                ), None)
                return
        subject = (proposing[0].side.get(family, unit_id) or {}).get("node")
        if family == "flag_event" and additions and isinstance(subject, str) and (
            self.w.get("node", subject) is not None
        ):
            # The evidence of a concern the result keeps active from a
            # participating copy, whatever the decision on the node's statement
            # (ruling R5). It is dropped only where the result lacks the node.
            decision.follows, decision.taken = ("node", subject), labels[0]
            return
        # A change record takes the decision on its subject's group even where
        # the comparison states dispute the record itself (§ Keep-both); every
        # other disputed unit is a decision of its own.
        following = (
            self._follows(family, unit_id, proposing, "addition")
            if additions or (
                family == "change_event"
                and all(presence[label] in {"addition", "ambiguous"} for label in labels)
            )
            else None
        )
        if following is not None:
            decision.follows = following[0]
            decision.taken = self._followed_take(following[0], labels, following[1])
            return
        explicit = not additions or not _all_same(
            family, [s.side.get(family, unit_id) for s in proposing], self.same
        )
        contribution = self._contribution_of(family, unit_id, labels[0])
        if self.move_base and not explicit:
            if key in self.forced_decline:
                self._decline(key, self._written_from(family, unit_id, labels[0]))
                self._offer(labels[0], contribution, False)
                return
            decision.taken = labels[0]
            self._offer(labels[0], contribution, True)
            return
        mark = len(self.offers)
        selected = self._choose(
            f"unit:{family}:{self._choice_key(family, unit_id)}",
            "alternatives" if explicit else "addition",
            UnitRef(family, unit_id),
            (WORKSPACE, *labels),
            None if explicit else labels[0],
            labels,
            contribution,
        )
        if key in self.forced_decline:
            if selected not in {None, WORKSPACE}:
                self._decline(key, self._written_from(family, unit_id, str(selected)))
                self._retake(mark, None)
            selected = WORKSPACE
        elif forced is not None and selected in {None, WORKSPACE}:
            selected = forced
            self.forced_effect.add(key)
            self._retake(mark, forced)
        decision.taken = selected if selected not in {None, WORKSPACE} else None

    def _decide_present(
        self,
        decision: _Decision,
        sources: list[_Source],
        presence: Mapping[str, str | None],
        w: Mapping[str, Any],
    ) -> None:
        family, unit_id = decision.family, decision.unit_id
        removing = [s for s in sources if presence[s.side.label] == "removal"]
        if removing:
            labels = tuple(s.side.label for s in removing)
            decision.removal_sources = labels
            following = self._follows(family, unit_id, removing, "removal")
            if following is not None:
                decision.follows = following[0]
            elif family == "change_event":
                # A change record is never a removal decision of its own: where
                # it follows no removal of its subject it stays as the
                # workspace holds it (ruling R73).
                decision.removal_sources = ()
            else:
                # A node held locked here keeps its lock's protection by default,
                # and its choice names the lock; an explicit deletion is the
                # human's confirmation and is honoured (ruling R29).
                locked = family == "node" and bool(
                    (self.w.get("node_assessment", unit_id) or {}).get("locked")
                )
                decision.removal = self._choose(
                    f"removal:{family}:{self._choice_key(family, unit_id)}",
                    "removal",
                    UnitRef(family, unit_id),
                    (KEPT_FLAGGED, DELETED),
                    KEPT_FLAGGED if locked else None,
                    labels,
                    self._contribution(family, unit_id, w),
                    fields=("locked",) if locked else (),
                )
        present = [s for s in sources if presence[s.side.label] == "present"]
        payloads = [s.side.get(family, unit_id) or {} for s in present]
        for group in _groups(family, w, *payloads):
            if group.mode != "counter" and present:
                self._decide_group(decision, group, present, w)

    def _decide_group(
        self, decision: _Decision, group: _Group, present: list[_Source], w: Mapping[str, Any]
    ) -> None:
        family, unit_id = decision.family, decision.unit_id
        merging = group.mode in {"relationship", "ordered"}
        name = group.fields[0]
        cases: dict[str, str] = {}
        values: dict[str, Any] = {}
        for source in present:
            label = source.side.label
            if merging:
                merged, ambiguous = self._merged(family, unit_id, group, w, source)
                if not _same_value(family, name, merged, w.get(name)):
                    cases[label] = "ambiguous" if ambiguous else "incoming"
                    values[label] = merged
                continue
            i = source.side.get(family, unit_id) or {}
            case = _group_case(family, group.fields, w, i, self._comps(source, family, unit_id))
            if case not in {"same", "unchanged"}:
                cases[label], values[label] = case, _project(i, group.fields)
        taker = self.b.taken.get(unit_id) if family == "literature_entry" else None
        if group.mode == "main" and taker is not None and set(cases) <= {taker}:
            # A side's overlapping paper was taken as this paper's version: its
            # statement is the answer's, with no further offer (ruling R54).
            offering = self._source(taker).side
            i = offering.get(family, unit_id) or {}
            if changed_fields(family, _project(w, group.fields), _project(i, group.fields)):
                self._take_group(
                    decision, group, taker, self._contribution(family, unit_id, i, offering)
                )
            return
        if not cases:
            return
        labels = tuple(cases)
        first = values[labels[0]]
        agreeing = all(
            _same_value(family, name, values[label], first)
            if merging
            else not changed_fields(family, values[label], first)
            for label in labels
        )
        only_incoming = agreeing and all(case == "incoming" for case in cases.values())
        offering = self._source(labels[0]).side
        contribution = self._contribution(family, unit_id, offering.get(family, unit_id) or w, offering)
        options: tuple[str, ...] = (WORKSPACE, *labels)
        withheld = False
        if group.mode == "main":
            kind: ChoiceKind = "update" if only_incoming else "alternatives"
            choice_id = f"unit:{family}:{self._choice_key(family, unit_id)}"
            proposing = [self._source(label) for label in labels]
            published = (
                (
                    anchor_from_json((source.side.get(family, unit_id) or {})["anchor"]),
                    parse_file_unit_id(self._source_identity(source, family, unit_id))[1],
                )
                for source in proposing
            )
            if _offers_keep_both(family, published):
                options = (*options, KEEP_BOTH)
            elif families.SHAPE_BY_FAMILY.get(family) == "file":
                # The workspace holds the file, and its family does not carry
                # the rename a kept copy would take.
                withheld = True
            default: str | None = labels[0] if only_incoming else None
        elif merging:
            kind, choice_id = (
                "relationship",
                f"relationship:{family}:{self._choice_key(family, unit_id)}:{name}",
            )
            default = labels[0] if only_incoming else None
        elif group.mode == "non_ordered":
            kind, choice_id = "non_ordered", f"non_ordered:{family}:{self._choice_key(family, unit_id)}"
            default = WORKSPACE
        else:
            kind, choice_id = "field", f"field:{family}:{self._choice_key(family, unit_id)}:{name}"
            default = labels[0] if only_incoming else None
        key = (family, unit_id)
        if self.move_base and only_incoming:
            if key in self.forced_decline:
                self._decline(key, self._grouped(family, unit_id, group, labels[0], w))
                self._offer(labels[0], contribution, False)
                return
            self._take_group(decision, group, labels[0], contribution)
            return
        mark = len(self.offers)
        selected = self._choose(
            choice_id, kind, UnitRef(family, unit_id), options, default, labels,
            contribution, fields=group.fields, keep_both_withheld=withheld,
        )
        copies = self._declined_copies(family, unit_id) if selected == KEEP_BOTH else []
        if key in self.forced_decline or copies:
            if key in self.forced_decline and selected not in {None, WORKSPACE, KEEP_BOTH}:
                self._decline(key, self._grouped(family, unit_id, group, str(selected), w))
            for copy_key, label in copies:
                self._decline(copy_key, self._copied_from(family, unit_id, label, copy_key[1]))
            self._retake(mark, None)
            selected = WORKSPACE
        decision.group_sources[group.name] = labels
        if group.mode == "main":
            decision.main, decision.main_sources = selected, labels
        else:
            decision.groups[group.name] = selected
        if group.mode == "non_ordered":
            self.non_ordered[_key(UnitRef(family, unit_id))] = {
                "fields": group.fields,
                "selected": selected,
                "candidates": {
                    WORKSPACE: _project(w, group.fields),
                    **{label: values[label] for label in labels},
                },
            }

    def _take_group(
        self, decision: _Decision, group: _Group, label: str, contribution: UnitRef | None
    ) -> None:
        decision.group_sources[group.name] = (label,)
        if group.mode == "main":
            decision.main, decision.main_sources = label, (label,)
        else:
            decision.groups[group.name] = label
        self._offer(label, contribution, True)

    def _declined_copies(self, family: str, unit_id: str) -> list[tuple[tuple[str, str], str]]:
        """Each kept-both copy of a unit an `exclude` declines, with its side."""
        return [
            ((family, minted), label)
            for (label, minted_family, original), minted in self.b.minted.items()
            if minted_family == family and original == unit_id
            and (family, minted) in self.forced_decline
        ]

    def _decline(
        self, key: tuple[str, str], would_be: Callable[[], Mapping[str, Any] | None]
    ) -> None:
        """Record that an `exclude` kept ``key`` from being written, and how to
        build what it would have written."""
        self.declined.setdefault(key, []).append(would_be)

    def _retake(self, mark: int, taken: str | None) -> None:
        """Record the offers a choice made since ``mark`` as the result takes them:
        taken only from ``taken``, where a support answer overrode the selection."""
        self.offers[mark:] = [
            (label, contribution, label == taken) for label, contribution, _ in self.offers[mark:]
        ]

    def _written_from(
        self, family: str, unit_id: str, label: str
    ) -> Callable[[], Mapping[str, Any] | None]:
        """What `_write_from` would write for a unit from one side."""
        def build() -> Mapping[str, Any] | None:
            payload = self._source(label).side.get(family, unit_id)
            return None if payload is None else _rebind(
                family, payload, self.subs.get(label, {}), self.stage_subs.get(label, {}),
                self.record_renames.get(label, {}),
            )
        return build

    def _copied_from(
        self, family: str, unit_id: str, label: str, copy_id: str
    ) -> Callable[[], Mapping[str, Any] | None]:
        """What a kept-both copy of a unit from one side would carry."""
        def build() -> Mapping[str, Any] | None:
            payload = self._source(label).side.get(family, unit_id)
            if payload is None:
                return None
            rebound = _rebind(family, payload, self.subs.get(label, {}))
            return dict(rebound, **{_IDENTITY_FIELD.get(family, "uid"): copy_id})
        return build

    def _grouped(
        self, family: str, unit_id: str, group: _Group, label: str, w: Mapping[str, Any]
    ) -> Callable[[], Mapping[str, Any] | None]:
        """The workspace's unit with one group taken from one side."""
        def build() -> Mapping[str, Any] | None:
            source = self._source(label)
            result = dict(w)
            if group.mode in {"relationship", "ordered"}:
                result[group.fields[0]] = self._merged(family, unit_id, group, w, source)[0]
                return result
            i = source.side.get(family, unit_id) or {}
            for name in group.fields + group.passive:
                if name in i:
                    result[name] = i[name]
                else:
                    result.pop(name, None)
            return result
        return build

    def needs(self, entry: tuple[str, UnitRef, UnitRef]) -> bool:
        """Whether the need a support answer answered still holds in this result.

        `include` holds while the unit requiring the missing one is written
        requiring it and the result would lack the missing unit without the
        answer; `exclude` while the declined unit would be written requiring the
        unit its choice names, which the result lacks.
        """
        answer, unit, related = entry
        field_name = _required_field(unit.family, related.family)
        if field_name is None:
            return False
        if answer == EXCLUDE:
            present = {unit_id for (_, unit_id), _ in self._result_units(related.family)}
            return related.unit_id not in present and any(
                _names((payload or {}).get(field_name), related.unit_id)
                for payload in (build() for build in self.declined.get((unit.family, unit.unit_id), ()))
            )
        written = self.writes.get((unit.family, unit.unit_id))
        return (
            written is not None
            and _names(written.get(field_name), related.unit_id)
            and (related.family, related.unit_id) in self.forced_effect
        )

    def _local_removal(
        self,
        decision: _Decision,
        source: _Source,
        t: Mapping[str, Any] | None,
        b: Mapping[str, Any],
    ) -> None:
        """A unit the base holds and the workspace no longer does (ruling R10).

        It is decided as a removal rather than lost to adoption: deleted by
        default where the target holds the unit as the state it is compared
        with does — the base, or for pending material what the pending Pull
        decided on — and an open decision where the target changed it. Keeping
        it takes the target's copy. A support answer bearing on it decides it,
        and it is offered no more: `include` of the unit keeps it, `exclude` of
        the unit kept against its removal deletes it (sharing.md, § Keep-both,
        removals and support). A change record is no removal decision of its
        own: one the workspace left out stays out where it follows no removal
        of its subject (ruling R73).
        """
        if t is None:
            return
        family, unit_id = decision.family, decision.unit_id
        base = self.b.base
        assert base is not None
        decision.removal_sources = (base.label,)
        subject = _subject(family, b, removal=True)
        subject_decision = None if subject is None else self.decisions.get(subject)
        if subject_decision is not None and subject_decision.removal_sources == (base.label,):
            decision.follows = subject
            return
        contribution = self._contribution(family, unit_id, b)
        compared = self._comps(source, family, unit_id)
        unchanged = bool(compared) and all(
            c is not None and self.same(family, t, c) for c in compared
        )
        choice_id = f"removal:{family}:{self._choice_key(family, unit_id)}"
        options, default = (KEPT_FLAGGED, DELETED), DELETED if unchanged else None
        answer = self.b.answers.get(choice_id)
        would = answer if answer in options else default
        key, label = (family, unit_id), source.side.label
        selected: str | None
        if family == "change_event":
            selected = DELETED
        elif self._forced(family, unit_id) == label and would != KEPT_FLAGGED:
            selected = KEPT_FLAGGED
            self.forced_effect.add(key)
        elif key in self.forced_decline and would == KEPT_FLAGGED:
            selected = DELETED
            self._decline(key, self._written_from(family, unit_id, label))
        else:
            selected = self._choose(
                choice_id, "removal", UnitRef(family, unit_id), options, default,
                (base.label,), contribution,
            )
        if selected is not None and choice_id not in self.choices:
            self.events.append((base.label, contribution, _removal_event(family, unit_id, selected)))
            if selected == KEPT_FLAGGED and family == "node":
                self._concern(unit_id, "removal", base.label)
        decision.removal = selected
        if selected is not None and contribution is not None:
            self.local_removals.append(
                (contribution, _removal_event(family, unit_id, selected))
            )
        if selected == KEPT_FLAGGED:
            decision.taken = source.side.label

    def _local_work(
        self,
        family: str,
        unit_id: str,
        w: Mapping[str, Any] | None,
        t: Mapping[str, Any] | None,
        b: Mapping[str, Any] | None,
        b_covers: bool,
    ) -> bool:
        """Whether a Move Base carries this unit as local work.

        The material of a unit a pending source holds a boundary for is local
        work whether or not it is still held: its current result, a rejection
        among them, is what the pending Pull decided.
        """
        if not b_covers:
            return True
        payload = w if w is not None else (t if t is not None else b)
        contribution = self._contribution(family, unit_id, payload or {})
        if contribution is None:
            return w is not None and (b is None or not self.same(family, w, b))
        key = (contribution.family, contribution.unit_id)
        return key in self.b.carried or key in self.b.pending

    def _follows(
        self, family: str, unit_id: str, proposing: list[_Source], kind: str
    ) -> tuple[tuple[str, str], str | None] | None:
        """The subject whose decision this unit takes.

        A dependent unit follows its subject when every proposer moves the two
        together: removes both, or adds both where the workspace lacks the
        subject. Evidence about a node — its annotations, provenance,
        judgments and proposals — follows the decision on the node's statement,
        and a change event follows the decision on the field it records
        (`_recorded_decision`), since each was recorded against the side's copy:
        taken with it, rebound to its fresh uid when both are kept, and left
        behind when the workspace's copy stays. A flag event follows only its
        node's presence. The second value names the subject's group decided,
        `None` for a follower of an addition or a removal.
        """
        subjects: set[tuple[str, str]] = set()
        groups: set[str | None] = set()
        for source in proposing:
            payload = (
                self.w.get(family, unit_id) if kind == "removal"
                else source.side.get(family, unit_id)
            ) or {}
            subject = _subject(family, payload, removal=kind == "removal")
            cleared = None
            if subject is None and kind == "removal" and family == "change_event":
                subject = cleared = self._cleared_subject(source, unit_id, payload)
            decision = None if subject is None else self.decisions.get(subject)
            if decision is None or subject is None:
                return None
            label = source.side.label
            if kind == "removal":
                if label not in decision.removal_sources and cleared is None:
                    return None
                groups.add(None)
            elif label in decision.proposers:
                groups.add(None)
            elif family == "change_event":
                recorded = self._recorded_decision(payload, subject, decision, source)
                if recorded is None:
                    return None
                subject, group = recorded
                groups.add(group)
            else:
                group = self._statement_group(family, subject)
                if group is None or label not in decision.group_sources.get(group, ()):
                    return None
                groups.add(group)
            subjects.add(subject)
        if len(subjects) != 1 or len(groups) != 1:
            return None
        return subjects.pop(), groups.pop()

    def _cleared_subject(
        self, source: _Source, unit_id: str, payload: Mapping[str, Any]
    ) -> tuple[str, str] | None:
        """The node a change record the workspace holds cleared names in the
        states its removal is decided against, where the workspace deleted it.

        The deletion that removed the node cleared the record's binding here,
        and that deletion stands for the record as it does for the node: the
        record takes its subject's decision rather than being offered for
        removal on its own (§ Default treatment).
        """
        if payload.get("target_kind") != "node" or payload.get("node") is not None:
            return None
        named = {
            compared.get("node")
            for compared in self._comps(source, "change_event", unit_id, removal=True)
            if compared is not None
        }
        if len(named) != 1:
            return None
        (node,) = named
        if not isinstance(node, str) or self.w.get("node", node) is not None:
            return None
        return ("node", node)

    def _statement_group(self, family: str, subject: tuple[str, str]) -> str | None:
        """The group of its subject's decision an evidence unit follows, if any."""
        if family == "flag_event" or subject[0] != "node":
            return None
        return _main_group(subject[0], self.w.get(*subject) or {})

    def _recorded_decision(
        self,
        payload: Mapping[str, Any],
        subject: tuple[str, str],
        decision: _Decision,
        source: _Source,
    ) -> tuple[tuple[str, str], str | None] | None:
        """The decision a side's change record about a unit the workspace holds
        follows: the one on the field it records (§ Keep-both, removals and
        support), `None` where no decision on that field concerns the side.

        Every field of a node kept both is the side's copy's, so each of the
        side's records about it goes with the copy. A lock, a review or a status
        change follows the node's trust selection, read once `_assess` has made
        it (`_assessed`); a Stage's resolution follows the `non_ordered:`
        decision of the side's Stage of the prenode; any other field the group
        of its subject holding it, the subject's statement where none does.
        """
        label = source.side.label
        if subject[0] == "node" and decision.main == KEEP_BOTH and label in decision.main_sources:
            return subject, _main_group("node", self.w.get(*subject) or {})
        where, name = _recorded(payload)
        if where == "node_assessment":
            assessed = self._assessed(subject[1], str(name), payload, source)
            if assessed is None:
                return None
            node, field = assessed
            return ("node_assessment", node), field
        if where == "stage":
            stages = self._stages_of(source, subject[1])
            if len(stages) != 1:
                return None
            subject = ("stage", stages[0])
            stage = self.decisions.get(subject)
            if stage is None:
                return None
            if label in stage.proposers:
                return subject, None
            decision = stage
        groups = _groups(subject[0], self.w.get(*subject) or {})
        group = next(
            (group.name for group in groups if name in group.fields or name in group.passive),
            _main_group(subject[0], self.w.get(*subject) or {}),
        )
        if group is None or label not in decision.group_sources.get(group, ()):
            return None
        return subject, group

    def _assessed(
        self, uid: str, name: str, payload: Mapping[str, Any], source: _Source
    ) -> tuple[str, str] | None:
        """The node and the trust selection a side's lock, review or status
        record follows, where that selection concerns the side.

        A lock or a review record follows its node's selection of that field
        where the side's value differed from the workspace's. A status record
        (`verify`, `unverify`) follows the selection as a whole: the lock where
        the side's lock differed, otherwise the review; a status change a
        cascade carried down from the node it is anchored at follows that
        node's, where its own node's trust did not differ. A flag record goes
        with its flag event and an unflag record with the result's concern
        (`_followed_take`), each concerning every side.
        """
        label = source.side.label
        if name in {"flag", "concern"}:
            return uid, name

        def differed(node: str, field: str) -> bool:
            entry = self.assessed.get((node, field))
            return entry is not None and label in entry[0]

        if name != "status":
            return (uid, name) if differed(uid, name) else None
        nodes = [uid]
        anchor = self._cascade_anchor(payload, source)
        if anchor is not None and anchor != uid:
            nodes.append(anchor)
        for node in nodes:
            for field in ("locked", "review_state"):
                if differed(node, field):
                    return node, field
        return None

    def _cascade_anchor(self, payload: Mapping[str, Any], source: _Source) -> str | None:
        """The node a cascade record's change was carried down from: the side's
        node holding its `cascade_anchor_label`."""
        anchor = payload.get("cascade_anchor_label")
        if not isinstance(anchor, str):
            return None
        labelled = self.labelled.get(source.side.label)
        if labelled is None:
            labelled = {
                str(node.get("label")): uid
                for uid, node in (source.side.payloads.get("node") or {}).items()
            }
            self.labelled[source.side.label] = labelled
        return labelled.get(anchor)

    def _takes_inheritance_record(self, source: _Source, payload: Mapping[str, Any]) -> bool:
        anchor, cause, label = payload.get("anchor_uid"), payload.get("cause"), source.side.label
        mapping = self.subs.get(label, {})
        if cause == "migration":
            # The migration had no single graph subject. Its audit travels
            # wherever a member of its recorded change survives the selection.
            return any(
                self._result_payload("node", mapping.get(uid, uid)) is not None
                for kind in ("stamped", "cleared", "repointed")
                if isinstance(group := payload.get(kind), list)
                for member in group
                if isinstance(member, Mapping) and isinstance(uid := member.get("uid"), str)
            )
        if not isinstance(anchor, str):
            return False
        if cause == "delete":
            decision = self.decisions.get(("node", anchor))
            return (decision is not None
                    and self._removal_outcome(decision)[0] == DELETED
                    and label in decision.removal_sources)
        if cause == "dependency":
            decision = self.decisions.get(("node", anchor))
            group = None if decision is not None and label in decision.proposers else "dependencies"
            if self._followed_take(("node", anchor), (label,), group) is None:
                return False
            incoming = source.side.get("node", anchor) or {}
            installed = self._result_payload("node", mapping.get(anchor, anchor)) or {}
            # A relationship merge can keep another side's dependency path.
            # Take the source's record when its dependency statement lands.
            return {mapping.get(uid, uid) for uid in incoming.get("dependencies", ())} == set(
                installed.get("dependencies", ())
            )
        if cause == "sweep":
            tips = payload.get("cleared_tip_uids")
            return isinstance(tips, list) and bool(tips) and all(
                isinstance(uid, str) and self._followed_take(
                    ("node_assessment", mapping.get(uid, uid)), (label,), "concern"
                ) is not None for uid in tips
            )
        if cause in {"flag", "clear"}:
            group = "flag" if cause == "flag" else "concern"
            return self._followed_take(
                ("node_assessment", mapping.get(anchor, anchor)), (label,), group,
            ) is not None
        return False

    def _followed_take(
        self, follows: tuple[str, str], labels: tuple[str, ...], group: str | None
    ) -> str | None:
        """The side a follower is written from: the side its subject's decision took.

        A flag record is written wherever the result holds its node, as its
        flag event is; an unflag record where the result holds its node with
        no concern active (ruling R5).
        """
        if follows[0] == "node_assessment":
            uid = follows[1]
            if group in {"flag", "concern"}:
                if self._result_payload("node", uid) is None:
                    return None
                assessment = self._result_payload("node_assessment", uid) or {}
                return labels[0] if group == "flag" or not assessment.get("concern") else None
            entry = self.assessed.get((uid, str(group)))
            return None if entry is None or entry[1] not in labels else entry[1]
        subject = self.decisions.get(follows)
        if subject is None:
            return None
        if group is None:
            if subject.taken is None:
                return None
            return subject.taken if subject.taken in labels else labels[0]
        selected = subject.groups[group] if group in subject.groups else subject.main
        if selected == KEEP_BOTH:
            sources = subject.group_sources.get(group, ())
            return next((label for label in labels if label in sources), None)
        return selected if selected in labels else None

    # -- assembling

    def _assemble(self, family: str, unit_id: str) -> None:
        decision = self.decisions.get((family, unit_id))
        if decision is None:
            return
        w = self.w.get(family, unit_id)
        if decision.adopt:
            self._adopt(family, unit_id, w)
            return
        outcome, root = self._removal_outcome(decision)
        if decision.follows is not None and root is not None and outcome is not None:
            if family == "node" and root.family == "goal":
                goal_unit = UnitRef("goal", root.unit_id)
                event = _removal_event(family, unit_id, outcome)
                for label in root.removal_sources:
                    self.events.append((label, goal_unit, event))
                if self.move_base and self.b.base is not None and root.removal_sources == (self.b.base.label,):
                    self.local_removals.append((goal_unit, event))
            if outcome == KEPT_FLAGGED and family == "node":
                for label in root.removal_sources:
                    self._concern(unit_id, "removal", label)
        if w is None:
            if decision.taken is None and decision.follows is not None and outcome == KEPT_FLAGGED:
                decision.taken = self.b.sources[0].side.label if self.move_base else None
            if decision.taken is not None:
                self._write_from(family, unit_id, decision.taken)
            return
        if outcome == DELETED:
            self._delete(family, unit_id)
            return
        result = dict(w)
        # Whether anything was taken into the copy of the workspace's payload:
        # an untouched copy is the workspace's own and needs no comparison.
        touched = False
        for source in self.b.sources:
            i = source.side.get(family, unit_id)
            if i is None:
                continue
            label = source.side.label
            for group in _groups(family, w, i):
                if group.mode == "counter":
                    touched = self._counter(result, family, unit_id, group, source) or touched
                    continue
                selected = decision.main if group.mode == "main" else decision.groups.get(group.name)
                if selected != label:
                    continue
                touched = True
                if group.mode in {"relationship", "ordered"}:
                    result[group.fields[0]] = self._merged(family, unit_id, group, w, source)[0]
                    continue
                for name in group.fields + group.passive:
                    if name in i:
                        result[name] = i[name]
                    else:
                        result.pop(name, None)
        if decision.main == KEEP_BOTH:
            self._keep_both(family, unit_id, w)
        elif decision.main is not None:
            self._one_copy(family, unit_id, decision)
        touched = self._rebound_elements(family, unit_id, result) or touched
        if touched and changed_fields(family, w, result):
            self.writes[(family, unit_id)] = result
            if decision.main not in {None, WORKSPACE, KEEP_BOTH}:
                self.write_source[(family, unit_id)] = str(decision.main)

    def _adopt(self, family: str, unit_id: str, w: Mapping[str, Any] | None) -> None:
        """A unit a Move Base takes from the target as the target holds it."""
        label = self.b.sources[0].side.label
        t = self.b.sources[0].side.get(family, unit_id)
        if t is None:
            if w is not None:
                self._delete(family, unit_id)
            return
        key = (family, unit_id)
        if w is None:
            if key in self.forced_decline:
                self._decline(key, self._written_from(family, unit_id, label))
                return
            self._write_from(family, unit_id, label)
            return
        result = dict(t)
        rebound = self._rebound_elements(family, unit_id, result)
        if key in self.forced_decline:
            self._decline(key, lambda: result)
            return
        if (changed_fields(family, w, result) if rebound else not self.same(family, w, t)):
            self.writes[(family, unit_id)] = result
            self.write_source[(family, unit_id)] = label
            if family == "literature_entry" and unit_id in self.b.replaced:
                # The target's paper carrying this paper's identity is another
                # paper that overlapped it: the row goes, and the target's is
                # registered in its place (ruling R68).
                self.deletions.add((family, unit_id))

    def _removal_outcome(self, decision: _Decision) -> tuple[str | None, _Decision | None]:
        """A removal's decision, through the chain of subjects it follows."""
        seen: set[tuple[str, str]] = set()
        current = decision
        while current.follows is not None and current.removal is None:
            if (current.family, current.unit_id) in seen:
                return None, None
            seen.add((current.family, current.unit_id))
            subject = self.decisions.get(current.follows)
            if subject is None:
                return None, None
            current = subject
        if not current.removal_sources:
            return None, None
        return current.removal, current

    def _write_from(self, family: str, unit_id: str, label: str) -> None:
        payload = self._source(label).side.get(family, unit_id)
        if payload is None:
            return
        self.writes[(family, unit_id)] = _rebind(
            family, payload, self.subs.get(label, {}), self.stage_subs.get(label, {}),
            self.record_renames.get(label, {}),
        )
        self.write_source[(family, unit_id)] = label

    def _delete(self, family: str, unit_id: str) -> None:
        self.deletions.add((family, unit_id))
        if family == "node":
            self.deletions.add(("node_assessment", unit_id))

    def _counter(
        self, result: dict[str, Any], family: str, unit_id: str, group: _Group, source: _Source
    ) -> bool:
        name = group.fields[0]
        i = source.side.get(family, unit_id) or {}
        mine, theirs = result.get(name), i.get(name)
        if isinstance(theirs, int) and (not isinstance(mine, int) or theirs > mine):
            result[name] = theirs
            return True
        return False

    def _mint_substitutions(self, family: str, unit_id: str) -> None:
        """Mint each kept-both node's fresh uid, and each kept-both record
        directory's rename, before any payload is assembled.

        Every incoming reference to a kept-both node follows its fresh uid, and
        every incoming report's citation of a kept-both record directory its
        rename (ruling R26), so the substitutions have to be known before the
        first unit that might name one is written. Every side a kept copy stands
        for maps to that copy, the side that supplied it and any other whose copy
        is the same (ruling R35).
        """
        if family not in {"node", "record_directory"}:
            return
        for source, keeper, copy in self._represented(family, unit_id):
            label = source.side.label
            if family == "record_directory":
                kept = keeper.side.get(family, unit_id) or {}
                self.record_renames.setdefault(label, {})[unit_id] = self._record_rename(
                    unit_id, kept, keeper
                )
                continue
            supplier = keeper.side.label
            self.subs.setdefault(label, {})[unit_id] = self._mint(supplier, family, unit_id)
            if copy.get("kind") == "prenode":
                copied = set(self._stages_of(keeper, unit_id))
                for stage_uid in self._stages_of(source, unit_id):
                    if stage_uid in copied:
                        self.stage_subs.setdefault(label, {})[stage_uid] = self._mint(
                            supplier, "stage", stage_uid
                        )

    def _represented(
        self, family: str, unit_id: str
    ) -> list[tuple[_Source, _Source, Mapping[str, Any]]]:
        """Each side whose copy of a kept-both unit a kept copy stands for.

        `(side, keeper, copy)`: the side, the side whose kept copy stands for the
        side's — itself for a copy it supplied — and the side's own copy. Each
        such side records the substitution to the kept copy, and its dependents
        follow it (ruling R35).
        """
        decision = self.decisions.get((family, unit_id))
        w = self.w.get(family, unit_id)
        if decision is None or decision.main != KEEP_BOTH or w is None:
            return []
        main = _main_fields(family, w)
        kept = self._kept_copies(family, unit_id, w)
        represented: list[tuple[_Source, _Source, Mapping[str, Any]]] = []
        for source in self.b.sources:
            i = source.side.get(family, unit_id)
            if i is None:
                continue
            for keeper, copy in kept:
                if not changed_fields(family, _project(i, main), _project(copy, main)):
                    represented.append((source, keeper, i))
                    break
        return represented

    def _kept_copies(
        self, family: str, unit_id: str, w: Mapping[str, Any]
    ) -> list[tuple[_Source, Mapping[str, Any]]]:
        """The incoming copies keeping both retains: each distinct statement once."""
        main = _main_fields(family, w)
        kept: list[tuple[_Source, Mapping[str, Any]]] = []
        for source in self.b.sources:
            i = source.side.get(family, unit_id)
            if i is None or not changed_fields(family, _project(w, main), _project(i, main)):
                continue
            if any(
                not changed_fields(family, _project(i, main), _project(other, main))
                for _, other in kept
            ):
                continue
            kept.append((source, i))
        return kept

    def _keep_both(self, family: str, unit_id: str, w: Mapping[str, Any]) -> None:
        """Retain each proposing side's copy beside the workspace's (design section 5).

        A side whose copy another side's kept copy stands for records the same
        substitutions as that side (ruling R35). Keeping both again of a unit a
        Revisit re-opened keeps the copy the earlier consideration kept, where
        the workspace still holds it, as it stands: its content, assessment and
        path, and the identity events naming it (ruling R41). A side's unit an
        alignment moved here is recorded from the identity, and renamed from the
        path, the side holds it under, and the result holds it at its kept copy
        alone (ruling R71).
        """
        kept: dict[str, tuple[str, Mapping[str, Any]]] = {}
        for source, i in self._kept_copies(family, unit_id, w):
            label = source.side.label
            self.kept_apart.add((label, family, unit_id))
            held = self._held_copy(source, family, unit_id)
            if held is not None:
                kept[label] = held
                self._keep_held(family, unit_id, i, source, held)
                continue
            copy_id, payload = self._copy(family, unit_id, i, source)
            kept[label] = (copy_id, payload)
            self.writes[(family, copy_id)] = payload
            self.write_source[(family, copy_id)] = label
            self.copies[(family, copy_id)] = (unit_id, label)
            own = self._source_identity(source, family, unit_id)
            contribution = self._contribution(family, own, i, source.side)
            self.events.append(
                (label, contribution,
                 IdentityEvent(kind="substitution", member_family=family,
                               source_ref=own, local_ref=copy_id))
            )
            if family == "node":
                self._concern(unit_id, "alternative", label, counterpart=copy_id)
                self._concern(copy_id, "alternative", label, counterpart=unit_id)
                if i.get("kind") == "prenode":
                    self._copy_stages(unit_id, source)
            if family == "imported_material":
                self.events.append(
                    (label, contribution,
                     IdentityEvent(kind="substitution", member_family=family,
                                   source_ref=self._source_root(source, unit_id, i),
                                   local_ref=str(payload.get("root"))))
                )
        for source, keeper, i in self._represented(family, unit_id):
            if source is keeper:
                continue
            label = source.side.label
            self.kept_apart.add((label, family, unit_id))
            copy_id, payload = kept[keeper.side.label]
            own = self._source_identity(source, family, unit_id)
            contribution = self._contribution(family, own, i, source.side)
            self.events.append(
                (label, contribution,
                 IdentityEvent(kind="substitution", member_family=family,
                               source_ref=own, local_ref=copy_id))
            )
            if family == "imported_material":
                self.events.append(
                    (label, contribution,
                     IdentityEvent(kind="substitution", member_family=family,
                                   source_ref=self._source_root(source, unit_id, i),
                                   local_ref=str(payload.get("root"))))
                )
            stages = self.stage_subs.get(label) or {}
            for stage_uid in self._stages_of(source, unit_id) if family == "node" else ():
                if stage_uid in stages:
                    self.kept_apart.add((label, "stage", stage_uid))
                    stage = source.side.get("stage", stage_uid) or {}
                    self.events.append(
                        (label, self._contribution("stage", stage_uid, stage),
                         IdentityEvent(kind="substitution", member_family="stage",
                                       source_ref=self._source_identity(source, "stage", stage_uid),
                                       local_ref=stages[stage_uid]))
                    )

    def _held_copy(
        self, source: _Source, family: str, unit_id: str
    ) -> tuple[str, Mapping[str, Any]] | None:
        """The copy an earlier consideration kept of a re-opened unit, where the
        workspace still holds it: its identity and the workspace's payload."""
        kept = source.reopened.get((logical_family(family), unit_id))
        held = None if kept is None else self.w.get(family, kept)
        return None if kept is None or held is None else (kept, held)

    def _keep_held(
        self,
        family: str,
        unit_id: str,
        i: Mapping[str, Any],
        source: _Source,
        held: tuple[str, Mapping[str, Any]],
    ) -> None:
        """Keep the copy already kept as it stands, recording the identity events
        naming it again, a prenode's Stage copies with it (ruling R41)."""
        label = source.side.label
        copy_id, payload = held
        own = self._source_identity(source, family, unit_id)
        contribution = self._contribution(family, own, i, source.side)
        self.events.append(
            (label, contribution,
             IdentityEvent(kind="substitution", member_family=family,
                           source_ref=own, local_ref=copy_id))
        )
        if family == "imported_material":
            self.events.append(
                (label, contribution,
                 IdentityEvent(kind="substitution", member_family=family,
                               source_ref=self._source_root(source, unit_id, i),
                               local_ref=str(payload.get("root"))))
            )
        if family == "node" and i.get("kind") == "prenode":
            self._copy_stages(unit_id, source, held=True)

    def _one_copy(self, family: str, unit_id: str, decision: _Decision) -> None:
        """A re-opened keep-both answered with one copy (ruling R41).

        The workspace's identity carries the content the answer selected. The
        copy the earlier consideration kept beside it goes, with the units that
        follow it, and the side records that removal beside a substitution of
        its source identity to the workspace's own, which replaces the one to
        the kept copy when the events merge. The side's evidence the workspace
        holds on the kept copy follows the answer: the side's answer writes it
        at the workspace's identity, and a flag event is written there under
        either answer, its node being in the result. A change record naming the
        kept copy stays, cleared with it as a removal clears one.
        """
        for label in decision.main_sources:
            source = self._source(label)
            kept = source.reopened.get((logical_family(family), unit_id))
            if kept is None:
                continue
            own = self._source_identity(source, family, unit_id)
            contribution = self._contribution(
                family, own, source.side.get(family, unit_id) or {}, source.side
            )
            self.events.append(
                (label, contribution,
                 IdentityEvent(kind="substitution", member_family=family,
                               source_ref=own, local_ref=unit_id))
            )
            if self.w.get(family, kept) is None:
                continue
            self._delete(family, kept)
            if family == "record_directory":
                self.retired_records[kept] = unit_id
            if family == "node":
                self.retired[kept] = unit_id
                taken = decision.main == label
                for name, units in self.w.payloads.items():
                    for follower, payload in units.items():
                        if not (
                            _subject(name, payload, removal=False) == ("node", kept)
                            or (name == "stage" and payload.get("prenode") == kept)
                        ):
                            continue
                        original = source.reopened_evidence.get((name, follower))
                        if original is not None and (taken or name == "flag_event"):
                            self.writes[(name, follower)] = _rebind(
                                name, original, self.subs.get(label, {}),
                                self.stage_subs.get(label, {}),
                            )
                            self.write_source[(name, follower)] = label
                        elif name != "change_event":
                            self._delete(name, follower)
            self.events.append((label, contribution, _removal_event(family, kept, DELETED)))

    def _retire_copies(self) -> None:
        """Each unit the result holds that references a kept copy a one-copy
        answer removed references the workspace's own identity instead, the one
        the source identity is re-mapped to (ruling R41): its dependents follow
        it, each relationship naming the identity once, and each report citing
        a removed record-directory rename cites the directory (ruling R26). A
        change record naming the copy is cleared with it, as `_one_copy` leaves
        it."""
        referring = [*(_NODE_REFERENCES if self.retired else ())]
        if self.retired_records:
            referring.append("communication")
        for family in referring:
            if family == "change_event" or not self.w.covers(family):
                continue
            for (_, unit_id), payload in self._result_units(family):
                rebound = _once(
                    family, unit_id,
                    _rebind(family, payload, self.retired, records=self.retired_records),
                )
                if rebound != payload:
                    self.writes[(family, unit_id)] = rebound

    def _stages_of(self, source: _Source, prenode: str) -> list[str]:
        """The Stages a side holds for one prenode."""
        return sorted(
            stage_uid
            for stage_uid, payload in (source.side.payloads.get("stage") or {}).items()
            if payload.get("prenode") == prenode
        )

    def _copy_stages(self, prenode: str, source: _Source, *, held: bool = False) -> None:
        """A kept-both prenode's Stage, under a fresh uid naming the fresh prenode.

        The prenode's label and its Stage's handle are one string, so the pair
        stays bound through the label pass (design section 6: every prenode
        needs its Goal and Stage structure).
        """
        label = source.side.label
        for stage_uid in self._stages_of(source, prenode):
            payload = source.side.get("stage", stage_uid) or {}
            fresh = self._mint(label, "stage", stage_uid)
            own = self._source_identity(source, "stage", stage_uid)
            self.kept_apart.add((label, "stage", stage_uid))
            if held and self._held_copy(source, "stage", stage_uid) is not None:
                # The Stage copy an earlier consideration kept stays as it is.
                self.events.append(
                    (label, self._contribution("stage", stage_uid, payload),
                     IdentityEvent(kind="substitution", member_family="stage",
                                   source_ref=own, local_ref=fresh))
                )
                continue
            self.writes[("stage", fresh)] = dict(
                _rebind("stage", payload, self.subs.get(label, {})), uid=fresh
            )
            self.write_source[("stage", fresh)] = label
            self.copies[("stage", fresh)] = (stage_uid, label)
            self.events.append(
                (label, self._contribution("stage", stage_uid, payload),
                 IdentityEvent(kind="substitution", member_family="stage",
                               source_ref=own, local_ref=fresh))
            )

    def _copy(
        self, family: str, unit_id: str, payload: Mapping[str, Any], source: _Source
    ) -> tuple[str, dict[str, Any]]:
        """A kept-both incoming copy: its new identity and its payload.

        A file, record directory or import root takes the rename of the path or
        root its side published, where an alignment moved it (ruling R71).
        """
        label = source.side.label
        shape = families.SHAPE_BY_FAMILY[family]
        if shape == "file":
            anchor, held = payload["anchor"], payload.get("object")
            _, published = parse_file_unit_id(self._source_identity(source, family, unit_id))
            path = self._renamed(
                published, source,
                lambda candidate: self._file_at(anchor, candidate) not in {_ABSENT, held},
            )
            return file_unit_id(anchor_from_json(anchor), path), dict(payload, path=path)
        if shape == "directory":
            if family == "record_directory":
                path = self._record_rename(unit_id, payload, source)
            else:
                # The copy is an import of its own (ruling R32): every root
                # another import in the result holds is taken, whatever its
                # bytes; the copy's own, where a Revisit keeps the copy already
                # kept (ruling R38), is not.
                own = self._mint(label, family, unit_id)
                path = self._renamed(
                    self._source_root(source, unit_id, payload), source,
                    lambda candidate: self._import_at(candidate, excluding=own) is not None,
                    whole=not families.family_for(family).root_is_file(payload),
                )
            moved = _at_root(family, payload, path)
            if family in _MINTED_PREFIX:
                new_id = self._mint(label, family, unit_id)
                return new_id, dict(moved, **{_IDENTITY_FIELD[family]: new_id})
            return path, moved
        new_id = self._mint(label, family, unit_id)
        self.subs.setdefault(label, {})[unit_id] = new_id
        rebound = _rebind(family, payload, self.subs.get(label, {}))
        return new_id, dict(rebound, **{_IDENTITY_FIELD[family]: new_id})

    def _record_rename(self, unit_id: str, payload: Mapping[str, Any], source: _Source) -> str:
        """A kept-both record directory's rename, decided once per side, from the
        path its side published (ruling R71)."""
        renames = self.record_renames.setdefault(source.side.label, {})
        held = self._held_copy(source, "record_directory", unit_id)
        if unit_id not in renames and held is not None:
            renames[unit_id] = held[0]
        if unit_id not in renames:
            entries = canonical_json(payload.get("entries"))
            renames[unit_id] = self._renamed(
                self._source_identity(source, "record_directory", unit_id), source,
                lambda candidate: self._record_directory_at(candidate) not in {_ABSENT, entries},
                whole=True,
            )
        return renames[unit_id]

    def _mint(self, label: str, family: str, unit_id: str) -> str:
        key = (label, family, unit_id)
        if key not in self.b.minted:
            self.b.minted[key] = new_uid(_MINTED_PREFIX[family])
        return self.b.minted[key]

    def _renamed(
        self,
        path: str,
        source: _Source,
        taken: Callable[[str], bool],
        *,
        whole: bool = False,
    ) -> str:
        """An incoming path's deterministic rename from its side's checkpoint.

        For a file or a record directory a candidate holding the same content
        is the same unit, so a repeated Pull of one source lands on one name;
        an import's root is taken by any other import (ruling R32).
        """
        checkpoint_id = source.side.checkpoint_id
        if not checkpoint_id:
            raise ValidationError(f"{source.side.label!r} carries no checkpoint to rename under.")
        return _first_free(path, checkpoint_id[:8], taken, whole=whole)

    def _file_at(self, anchor: Mapping[str, Any], path: str) -> Any:
        """The object one anchored path holds in the result, or `_ABSENT`."""
        unit_id = file_unit_id(anchor_from_json(anchor), path)
        for name, shape in families.SHAPE_BY_FAMILY.items():
            if shape == "file":
                held = self._result_payload(name, unit_id)
                if held is not None:
                    return held.get("object")
        return _ABSENT

    def _record_directory_at(self, path: str) -> Any:
        """The listing one record-directory path holds in the result, as canonical
        JSON, or `_ABSENT`."""
        payload = self._result_payload("record_directory", path)
        return _ABSENT if payload is None else canonical_json(payload.get("entries"))

    def _import_at(self, root: str, excluding: str | None = None) -> str | None:
        """The import in the result whose root is ``root``, other than ``excluding``."""
        for (_, unit_id), payload in self._result_units("imported_material"):
            if unit_id != excluding and payload.get("root") == root:
                return unit_id
        return None

    def _result_payload(self, family: str, unit_id: str) -> Mapping[str, Any] | None:
        if (family, unit_id) in self.writes:
            return self.writes[(family, unit_id)]
        if (family, unit_id) in self.deletions:
            return None
        return self.w.get(family, unit_id)

    def _result_units(self, family: str) -> list[tuple[tuple[str, str], Mapping[str, Any]]]:
        keys = set(self.w.payloads.get(family) or {}) | {
            unit_id for name, unit_id in self.writes if name == family
        }
        units = []
        for unit_id in sorted(keys):
            payload = self._result_payload(family, unit_id)
            if payload is not None:
                units.append(((family, unit_id), payload))
        return units

    def _stage_freshness(self) -> None:
        """Select freshness over the assembled narrative and product contents.

        Product membership is merged by node identity, so its retained record
        does not say which side supplied the final node content. Compare the
        actual contents and product presence from each side after identity
        rebinding instead. The
        result is applied after all bulk writes: importing a product can affect
        a Stage the relationship merge did not write at all.
        """
        candidates: dict[str, list[tuple[str, Mapping[str, Any], Mapping[str, Any]]]] = {}
        for source in self.b.sources:
            label = source.side.label
            mapping = self.subs.get(label, {})
            nodes = {
                self.retired.get(mapping.get(uid, uid), mapping.get(uid, uid)): payload
                for uid, payload in (source.side.payloads.get("node") or {}).items()
            }
            for uid, payload in (source.side.payloads.get("stage") or {}).items():
                stage_uid = self.stage_subs.get(label, {}).get(uid, uid)
                rebound = _rebind("stage", _rebind("stage", payload, mapping), self.retired)
                candidates.setdefault(stage_uid, []).append((label, rebound, nodes))

        def content(nodes: Mapping[str, Any], uid: Any) -> Any:
            payload = nodes.get(str(uid))
            return _ABSENT if payload is None else payload.get("content")

        workspace_nodes = self.w.payloads.get("node") or {}
        for (_, uid), stage in self._result_units("stage"):
            if stage.get("resolution_state") != "resolved":
                continue
            prenode_uid = str(stage.get("prenode"))
            prenode = self._result_payload("node", prenode_uid)
            narrative = _ABSENT if prenode is None else prenode.get("content")
            local = self.w.get("stage", uid)
            local_products = {
                str(product.get("node")): product for product in (local or {}).get("products") or ()
            }
            # Deleting the narrative cannot acknowledge product changes.
            same_narrative = (
                local is not None
                and (
                    prenode is None
                    or content(workspace_nodes, local.get("prenode")) == narrative
                )
            )
            # A kept-both prenode's copy is supplied by its own side. Otherwise
            # the main node selection identifies the incoming narrative, even
            # where the Stage's product records stayed the workspace's own.
            copied = self.copies.get(("node", prenode_uid))
            decision = self.decisions.get(("node", prenode_uid))
            supplier = (
                copied[1] if copied is not None else
                decision.main if decision is not None else
                self.write_source.get(("node", prenode_uid))
            )
            sides = candidates.get(uid, [])
            selected = [candidate for candidate in sides if candidate[0] == supplier]
            if not selected:
                selected = sides
            flags: dict[str, bool] = {}
            for product in stage.get("products") or ():
                product_uid = str(product.get("node"))
                final_product = self._result_payload("node", product_uid)
                final_content = _ABSENT if final_product is None else final_product.get("content")
                coherent: list[bool] = []
                for _, source_stage, source_nodes in selected:
                    if (
                        source_stage.get("prenode") != stage.get("prenode")
                        or content(source_nodes, source_stage.get("prenode")) != narrative
                    ):
                        continue
                    for source_product in source_stage.get("products") or ():
                        if (
                            source_product.get("node") == product_uid
                            and content(source_nodes, product_uid) == final_content
                        ):
                            coherent.append(bool(source_product.get("content_dirty", False)))
                prior = local_products.get(product_uid)
                if prior is not None and same_narrative:
                    flags[product_uid] = (
                        bool(prior.get("content_dirty", False))
                        or (
                            content(workspace_nodes, product_uid) is not _ABSENT
                            and content(workspace_nodes, product_uid) != final_content
                        )
                        or any(coherent)
                    )
                else:
                    flags[product_uid] = any(coherent) if coherent else True
            self.stage_content_dirty[uid] = flags
            if ("stage", uid) in self.writes:
                self.writes[("stage", uid)] = dict(stage, products=[
                    dict(product, content_dirty=flags[str(product.get("node"))])
                    for product in stage.get("products") or ()
                ])

    def _rebound_elements(self, family: str, unit_id: str, result: dict[str, Any]) -> bool:
        """A unit both sides hold gains the fresh uid beside each kept-both element.

        The workspace's element stays: it names the workspace's copy. The
        element the incoming side's relationship held names the incoming copy,
        which now carries the fresh uid. Answers whether ``result`` changed.
        """
        changed = False
        for source in self.b.sources:
            mapping = self.subs.get(source.side.label)
            i = source.side.get(family, unit_id)
            if not mapping or i is None:
                continue
            for group in _GROUPS.get(family, ()):
                name = group.fields[0]
                if not isinstance(i.get(name), list) or not isinstance(result.get(name), list):
                    continue
                if group.mode == "relationship" and (name, None) in _NODE_LIST_REFERENCES.get(family, ()):
                    present = {str(element) for element in result[name]}
                    for element in i[name]:
                        rebound = mapping.get(str(element))
                        if rebound is not None and rebound not in present:
                            result[name] = [*result[name], rebound]
                            present.add(rebound)
                            changed = True
                elif group.mode == "ordered":
                    present = {str(element.get("node")) for element in result[name]}
                    for element in i[name]:
                        rebound = mapping.get(str(element.get("node")))
                        if rebound is not None and rebound not in present:
                            result[name] = _appended(result[name], [dict(element, node=rebound)])
                            present.add(rebound)
                            changed = True
        return changed

    def _prune_orphans(self) -> None:
        """A written dependent unit whose subject the result does not hold is dropped."""
        present: dict[str, set[str]] = {
            family: {unit_id for (_, unit_id), _ in self._result_units(family)}
            for family in ("node", "goal", "cluster_graph")
        }
        present["literature_entry"] = {
            unit_id for (_, unit_id), _ in self._result_units("literature_entry")
        }
        for (family, unit_id), payload in list(self.writes.items()):
            if family not in _FOLLOWS and family != "research_file":
                continue
            if self.w.get(family, unit_id) is not None:
                continue
            subject = _subject(family, payload, removal=False)
            if subject is not None and subject[1] not in present.get(subject[0], set()):
                del self.writes[(family, unit_id)]
                self.write_source.pop((family, unit_id), None)

    # -- relationships

    def _merged(
        self, family: str, unit_id: str, group: _Group, w: Mapping[str, Any], source: _Source
    ) -> tuple[list[Any], bool]:
        """The workspace's relationship with one side's element changes applied,
        and whether the comparison states disagree about that result.

        Against a comparison state the side's additions and removals apply;
        with none the two union. An ordered membership the workspace left as
        the comparison state had it takes the side's order whole. Where several
        comparison states give different results the relationship is
        ambiguous, and the side's reading of each element they disagree on is
        taken, in the side's order for an ordered membership (sharing.md,
        § Default treatment).
        """
        name = group.fields[0]
        mine = list(w.get(name) or [])
        theirs = list((source.side.get(family, unit_id) or {}).get(name) or [])
        key = _element_key(group)
        comps = self._comps(source, family, unit_id)
        if not comps:
            mine_keys = {key(element) for element in mine}
            added = [element for element in theirs if key(element) not in mine_keys]
            return _joined(group, mine, added), False
        bases = [list((c or {}).get(name) or []) for c in comps]
        results = [_merged_against(group, key, mine, theirs, base) for base in bases]

        def reading(elements: list[Any]) -> Any:
            keys = [key(element) for element in elements]
            return keys if group.mode == "ordered" else sorted(set(keys))

        if all(reading(result) == reading(results[0]) for result in results):
            return results[0], False
        return _side_reading(group, key, mine, theirs, bases), True

    # -- assessments

    def _assess(self) -> None:
        for (_, uid), payload in self._result_units("node"):
            self._assess_node(uid, payload)

    def _assess_node(self, uid: str, node: Mapping[str, Any]) -> None:
        """Select a node's standing review, lock and concerns (§ Trust selection)."""
        origin = self.copies.get(("node", uid))
        source_uid, copy_of = origin if origin is not None else (uid, None)
        decision = self.decisions.get(("node", source_uid))
        adopt = decision is not None and decision.adopt
        kept_both = decision is not None and decision.main == KEEP_BOTH
        w_node = None if copy_of is not None else self.w.get("node", uid)
        w_assessment = None if copy_of is not None else self.w.get("node_assessment", uid)
        participants: list[tuple[str, Mapping[str, Any], Mapping[str, Any]]] = []
        if w_node is not None and w_assessment is not None and not adopt:
            participants.append((WORKSPACE, w_assessment, w_node))
        for source in self.b.sources:
            label = source.side.label
            if (copy_of is not None and label != copy_of) or (kept_both and copy_of is None):
                continue
            s_node = source.side.get("node", source_uid)
            s_assessment = source.side.get("node_assessment", source_uid)
            if s_node is None or s_assessment is None:
                continue
            if adopt:
                participants = [(label, s_assessment, s_node)]
                break
            if w_node is None or self.move_base or self._participates(source, source_uid):
                participants.append((label, s_assessment, s_node))
        if not participants:
            return
        content = _project(node, _main_fields("node", node))
        applicable = [
            (label, assessment)
            for label, assessment, copy in participants
            if not changed_fields("node", content, _project(copy, _main_fields("node", copy)))
        ] or [(participants[0][0], participants[0][1])]
        selected_label, review = self._review(uid, applicable)
        if w_assessment is not None and not adopt:
            differing = tuple(
                label for label, assessment, _ in participants
                if label != WORKSPACE
                and assessment.get("review_state") != w_assessment.get("review_state")
            )
            if differing:
                self.assessed[(uid, "review_state")] = (differing, selected_label)
        locked = self._lock(uid, participants, w_assessment, adopt)
        concerns: list[dict[str, Any]] = [
            {"side": label, "reason": assessment["concern"].get("reason")}
            for label, assessment, _ in participants
            if isinstance(assessment.get("concern"), Mapping)
        ] + self.concerns.get(uid, [])
        result: dict[str, Any] = {
            "node": uid,
            "locked": locked,
            "review_state": review.get("review_state"),
            "reviewed_at": review.get("reviewed_at"),
            "reviewed_by": review.get("reviewed_by"),
        }
        if concerns and node.get("kind") != "prenode":
            first = concerns[0]
            result["concern"] = {
                "reason": first["reason"] if "side" in first else _CONCERN_REASONS[first["cause"]]
            }
        written = w_assessment is None or bool(changed_fields("node_assessment", w_assessment, result))
        if written:
            self.writes[("node_assessment", uid)] = result
        distinct = {
            (a.get("review_state"), bool(a.get("locked")), canonical_json(a.get("concern")))
            for _, a, _ in participants
        }
        if written or len(distinct) > 1:
            self.assessments[uid] = {
                "review_state": result["review_state"],
                "reviewed_at": result["reviewed_at"],
                "reviewed_by": result["reviewed_by"],
                "locked": locked,
                "concern": result.get("concern"),
                "concerns": tuple(concerns),
                "selected": selected_label,
                "candidates": {
                    label: {
                        "review_state": assessment.get("review_state"),
                        "locked": bool(assessment.get("locked")),
                        "applies": any(label == applied for applied, _ in applicable),
                    }
                    for label, assessment, _ in participants
                },
            }

    def _participates(self, source: _Source, uid: str) -> bool:
        """A Pull's incoming copy participates where it differs from its comparison."""
        comps = self._comps(source, "node", uid)
        assessment_comps = self._comps(source, "node_assessment", uid)
        if not comps and not assessment_comps:
            return True
        node = source.side.get("node", uid) or {}
        assessment = source.side.get("node_assessment", uid) or {}
        return any(c is None or not self.same("node", node, c) for c in comps) or any(
            c is None or not self.same("node_assessment", assessment, c)
            for c in assessment_comps
        )

    def _review(
        self, uid: str, applicable: list[tuple[str, Mapping[str, Any]]]
    ) -> tuple[str, Mapping[str, Any]]:
        states = {assessment.get("review_state") for _, assessment in applicable}
        if len(states) <= 1:
            return applicable[0]
        policy = self.b.policy
        if policy == "individual":
            labels = tuple(label for label, _ in applicable)
            selected = self._choose(
                f"review:{self._choice_key('node', uid)}", "review", UnitRef("node", uid), labels, None,
                tuple(label for label in labels if label != WORKSPACE),
                self._node_goal_unit(uid),
            )
            for label, assessment in applicable:
                if label == selected:
                    return label, assessment
            return applicable[0]
        if policy == "prefer_source":
            for label, assessment in applicable:
                if label == self.b.prefer_source:
                    return label, assessment
        order = {state: rank for rank, state in enumerate(REVIEW_STATE.members)}
        ranked = sorted(
            applicable,
            key=lambda item: order.get(item[1].get("review_state"), -1),
            reverse=policy != "lower",
        )
        return ranked[0]

    def _lock(
        self,
        uid: str,
        participants: list[tuple[str, Mapping[str, Any], Mapping[str, Any]]],
        w_assessment: Mapping[str, Any] | None,
        adopt: bool,
    ) -> bool:
        """A Pull keeps the workspace's lock and offers the incoming ones (ruling R5).

        A Move Base adopts the target's lock outside local work, and inside it
        takes a lock only the target changed from the state it is compared with:
        the base, or for pending material the state the pending Pull decided on.
        """
        if adopt:
            return bool(participants[0][1].get("locked"))
        if w_assessment is None:
            return self._incoming_lock(uid, participants)
        mine = bool(w_assessment.get("locked"))
        differing = tuple(
            label for label, assessment, _ in participants
            if label != WORKSPACE and bool(assessment.get("locked")) != mine
        )
        if not differing:
            return mine
        if self.move_base:
            # Only the target changed the lock from the state it is compared
            # with: the base, or what the pending Pull decided on (ruling R20).
            compared = self._comps(self.b.sources[0], "node_assessment", uid)
            if compared and all(
                c is not None and bool(c.get("locked")) == mine for c in compared
            ):
                self.assessed[(uid, "locked")] = (differing, differing[0])
                return not mine
        selected = self._choose(
            f"lock:{self._choice_key('node', uid)}", "lock", UnitRef("node", uid), (WORKSPACE, *differing),
            WORKSPACE, differing, self._node_goal_unit(uid),
        )
        taken = selected if selected in differing else WORKSPACE
        self.assessed[(uid, "locked")] = (differing, str(taken))
        return mine if taken == WORKSPACE else not mine

    def _choice_key(self, family: str, unit_id: str) -> str:
        """A unit's name in choice ids: one that took a fresh identity in this
        plan — a kept-both copy, or a unit an alignment displaced — is named by
        its source identity and side.

        A fresh identity is minted anew by every preview, so an id built from it
        would not survive a refresh (§ Preview validity). A kept copy of a unit
        an alignment moved is named by the identity its side holds it under.
        """
        copied = self.copies.get((family, unit_id))
        if copied is not None:
            original, label = copied
            return f"{self._source_identity(self._source(label), family, original)}@{label}"
        origin = self.displaced.get((family, unit_id))
        return unit_id if origin is None else f"{origin[0]}@{origin[1]}"

    def _incoming_lock(
        self, uid: str, participants: list[tuple[str, Mapping[str, Any], Mapping[str, Any]]]
    ) -> bool:
        """The lock of a unit with no workspace copy: its incoming copy's (ruling R23).

        Where several incoming sides hold it locked differently, which lock it
        carries is a choice no default settles.
        """
        locks = {label: bool(assessment.get("locked")) for label, assessment, _ in participants}
        if len(set(locks.values())) <= 1:
            return next(iter(locks.values()), False)
        selected = self._choose(
            f"lock:{self._choice_key('node', uid)}", "lock", UnitRef("node", uid),
            tuple(locks), None, tuple(locks), self._node_goal_unit(uid),
        )
        return locks.get(selected or "", False)

    def _concern(self, uid: str, cause: str, label: str, counterpart: str | None = None) -> None:
        entry: dict[str, Any] = {"cause": cause, "source": label}
        if counterpart is not None:
            entry["counterpart"] = counterpart
        if entry not in self.concerns.setdefault(uid, []):
            self.concerns[uid].append(entry)

    # -- labels

    def _labels(self) -> None:
        """Disambiguate every name two units of the result would share (§ Identity and labels)."""
        prenode_suffixes: dict[str, tuple[str, str]] = {}
        for family in ("goal", "node", "stage", "cluster_graph", "cluster_node"):
            if family not in families.FAMILY_REGISTRY or not self.w.covers(family):
                continue
            name = _LABEL_FIELDS[family]
            if family == "stage":
                self._paired_handles(prenode_suffixes)
            by_key: dict[str, list[str]] = {}
            for (_, unit_id), payload in self._result_units(family):
                value = payload.get(name)
                if isinstance(value, str):
                    by_key.setdefault(_label_key(family, value), []).append(unit_id)
            taken = set(by_key)
            for key in sorted(by_key):
                holders = by_key[key]
                if len(holders) < 2:
                    continue
                movers = [u for u in holders if not self._holds_name(family, u, key)]
                for unit_id in movers:
                    payload = self._result_payload(family, unit_id) or {}
                    value = str(payload.get(name))
                    new_label = self._disambiguated(family, unit_id, payload, value, taken)
                    taken.add(_label_key(family, new_label))
                    if family == "node" and payload.get("kind") == "prenode":
                        prenode_suffixes[unit_id] = (value, new_label)

    def _holds_name(self, family: str, unit_id: str, key: str) -> bool:
        w = self.w.get(family, unit_id)
        value = None if w is None else w.get(_LABEL_FIELDS[family])
        return isinstance(value, str) and _label_key(family, value) == key

    def _disambiguated(
        self, family: str, unit_id: str, payload: Mapping[str, Any], value: str, taken: set[str]
    ) -> str:
        """`<label>_<short_hex>` from the unit's own uid, extended until free,
        in the store's label form (ruling R39)."""
        name = _LABEL_FIELDS[family]
        hex_body = _suffix_form(family, _hex_body(self._suffix_source(family, unit_id, payload)))
        width = 6
        candidate = f"{value}_{hex_body[:width]}"
        while _label_key(family, candidate) in taken and width < len(hex_body):
            width += 1
            candidate = f"{value}_{hex_body[:width]}"
        source = self.write_source.get((family, unit_id))
        selected = self._choose(
            f"label:{family}:{self._choice_key(family, unit_id)}", "label",
            UnitRef(family, unit_id), (SUFFIX,), SUFFIX,
            () if source is None else (source,), self._contribution(family, unit_id, payload),
            fields=(name,),
        )
        new_label = (
            candidate if selected in {None, SUFFIX} else _answered_label(family, payload, str(selected))
        )
        if new_label != candidate and _label_key(family, new_label) in taken:
            raise ValidationError(f"the label {new_label!r} is already taken in the result.")
        self._set_label(family, unit_id, payload, new_label)
        return new_label

    def _suffix_source(self, family: str, unit_id: str, payload: Mapping[str, Any]) -> str:
        """The uid a unit's disambiguation suffix is taken from."""
        if family == "cluster_graph" or family == "cluster_node":
            return str(payload.get("uid") or unit_id)
        return unit_id

    def _paired_handles(self, prenode_suffixes: Mapping[str, tuple[str, str]]) -> None:
        """A Stage's handle takes the suffix its prenode's label took."""
        for (_, unit_id), payload in self._result_units("stage"):
            pair = prenode_suffixes.get(str(payload.get("prenode")))
            handle = payload.get("handle")
            if pair is None or not isinstance(handle, str):
                continue
            old, new = pair
            if handle == old:
                self._set_label("stage", unit_id, payload, new)

    def _set_label(self, family: str, unit_id: str, payload: Mapping[str, Any], label: str) -> None:
        key = _key(UnitRef(family, unit_id))
        self.renamed_from.setdefault(key, str(payload.get(_LABEL_FIELDS[family])))
        self.writes[(family, unit_id)] = dict(payload, **{_LABEL_FIELDS[family]: label})
        self.label_renames[key] = label
        if family == "node":
            self._resnapshot_products(unit_id, label)

    def _resnapshot_products(self, uid: str, label: str) -> None:
        """An incoming resolution row snapshots its product's label after the rename."""
        for (family, unit_id), payload in list(self.writes.items()):
            if family != "stage" or not isinstance(payload.get("products"), list):
                continue
            own = {
                str(p.get("node")) for p in ((self.w.get("stage", unit_id) or {}).get("products") or [])
            }
            if uid in own or not any(str(p.get("node")) == uid for p in payload["products"]):
                continue
            self.writes[(family, unit_id)] = dict(
                payload,
                products=[
                    dict(p, label_snapshot=label) if str(p.get("node")) == uid else p
                    for p in payload["products"]
                ],
            )

    def _directory_roots(self) -> None:
        """An incoming import whose root another import holds takes the root's rename.

        An import is one row and one root (ruling R32): the rename skips every
        root another import holds, whatever its bytes.
        """
        family = "imported_material"
        if family not in families.FAMILY_REGISTRY or not self.w.covers(family):
            return
        path_field = families.family_for(family).root_field
        held: dict[str, str] = {}
        for (_, unit_id), payload in self._result_units(family):
            root = payload.get(path_field)
            if not isinstance(root, str):
                continue
            if root not in held:
                held[root] = unit_id
                continue
            other = held[root]
            mine = (self.w.get(family, unit_id) or {}).get(path_field) == root
            mover, keeper = (other, unit_id) if mine else (unit_id, other)
            label = self.write_source.get((family, mover))
            if label is None:
                continue
            moving = self._result_payload(family, mover) or {}
            new_root = self._renamed(
                root, self._source(label),
                lambda candidate, mover=mover: self._import_at(candidate, mover) is not None,
                whole=not families.family_for(family).root_is_file(moving),
            )
            self.writes[(family, mover)] = _at_root(family, moving, new_root)
            self.events.append(
                (label, self._contribution(family, mover, moving),
                 IdentityEvent(kind="substitution", member_family=family,
                               source_ref=root, local_ref=new_root))
            )
            held[root] = keeper
            held[new_root] = mover

    # -- required support

    def _support(self) -> None:
        """Expose each written unit whose required support the result lacks."""
        present = {
            family: {unit_id for (_, unit_id), _ in self._result_units(family)}
            for family in ("node", "goal")
        }
        for (family, unit_id), payload in sorted(self.writes.items()):
            for field_name, required in _REQUIRED.get(family, ()):
                value = payload.get(field_name)
                for ref in value if isinstance(value, list) else [value]:
                    if not isinstance(ref, str) or ref in present[required]:
                        continue
                    holders = self._holders(required, ref)
                    options = (
                        (INCLUDE, EXCLUDE) if len(holders) == 1
                        else (*holders, EXCLUDE)
                    )
                    choice_id = (
                        f"support:{family}:{self._choice_key(family, unit_id)}:"
                        f"{required}:{self._choice_key(required, ref)}"
                    )
                    self._choose(
                        choice_id,
                        "support",
                        UnitRef(family, unit_id),
                        options,
                        None,
                        holders,
                        self._contribution(family, unit_id, payload),
                        fields=(field_name,),
                        related=UnitRef(required, ref),
                    )

    def _answered_support(self) -> None:
        """Keep each support answer this pass applies, and each conflicted one,
        among the choices.

        An applied answer settles the need that raised its choice, `include` by
        bringing the missing unit and `exclude` by declining the unit requiring
        it, so `_support` raises that choice no more; it stays offered, with the
        answer selected, so it can be answered again. A conflicted answer's
        choice stays offered with no selection.
        """
        for choice_id in sorted(self.applied | self.conflicted):
            if choice_id in self.choices:
                continue
            _, unit, related = self.b.support[choice_id]
            holders = self._holders(related.family, related.unit_id)
            field_name = _required_field(unit.family, related.family)
            payload = self._result_payload(unit.family, unit.unit_id) or next(
                (
                    built for built in (
                        build() for build in self.declined.get((unit.family, unit.unit_id), ())
                    )
                    if built is not None
                ),
                {},
            )
            self._choose(
                choice_id,
                "support",
                unit,
                (INCLUDE, EXCLUDE) if len(holders) == 1 else (*holders, EXCLUDE),
                None,
                holders,
                self._contribution(unit.family, unit.unit_id, payload),
                fields=() if field_name is None else (field_name,),
                related=related,
            )

    def _holders(self, family: str, unit_id: str) -> tuple[str, ...]:
        """Every incoming side holding a unit."""
        return tuple(
            source.side.label for source in self.b.sources
            if source.side.get(family, unit_id) is not None
        )

    def _forced(self, family: str, unit_id: str) -> str | None:
        """The side a `support: include` takes a unit from: the node, or its evidence."""
        forced = self.forced_take.get((family, unit_id))
        if forced is not None or family not in _EVIDENCE:
            return forced
        for (subject_family, subject), label in self.forced_take.items():
            if subject_family != "node":
                continue
            payload = self._source(label).side.get(family, unit_id)
            if payload is not None and payload.get("node") == subject:
                return label
        return None

    def _displaced_events(self) -> None:
        """Record the identities an alignment gave a side's units (ruling R37).

        Every incoming side records each unit its alignment moved that the
        result holds: one aligned onto a local identity, and a displaced one
        where the result's copy is that side's own or one the same (ruling R35).
        A unit aligned onto a local identity whose copy the plan keeps both is
        held at the kept copy, which `_keep_both` records (ruling R71).
        """
        for source in self.b.sources:
            label = source.side.label
            for (family, unit_id), move in sorted(source.moved.items()):
                if (
                    self._result_payload(family, unit_id) is None
                    or (label, family, unit_id) in self.kept_apart
                ):
                    continue
                held = source.side.get(family, unit_id)
                if (family, unit_id) in source.displaced:
                    taken = self.write_source.get((family, unit_id))
                    if taken is None or (
                        taken != label
                        and not _all_same(
                            family,
                            [held, self._source(taken).side.get(family, unit_id)],
                            self.same,
                        )
                    ):
                        continue
                contribution = self._contribution(
                    family, move.source or unit_id, held or {}, source.side
                )
                for event in move.events:
                    self.events.append((label, contribution, event))

    def _overlaps(self) -> None:
        """Offer each overlapping paper against each workspace paper it overlaps,
        with no default (ruling R54): `workspace` rejects it, a side takes it as
        that paper's version. A conflicting answer is not among the answers."""
        for choice_id, overlap in sorted(self.b.overlaps.items()):
            paper = UnitRef(overlap.family, overlap.paper)
            self._choose(
                choice_id,
                "overlap",
                paper,
                (WORKSPACE, *overlap.sides),
                None,
                overlap.sides,
                paper,
                fields=overlap.fields,
                related=UnitRef(self.w.papers[overlap.held][0], overlap.held),
            )

    # -- choices and offers

    def _choose(
        self,
        choice_id: str,
        kind: ChoiceKind,
        unit: UnitRef,
        options: tuple[str, ...],
        default: str | None,
        sources: tuple[str, ...],
        contribution: UnitRef | None,
        *,
        fields: tuple[str, ...] = (),
        related: UnitRef | None = None,
        keep_both_withheld: bool = False,
    ) -> str | None:
        """Record one choice and return its selection: the answer, or the default."""
        answer = self.b.answers.get(choice_id)
        if kind == "support" and choice_id not in self.applied:
            # An answer applies only while its need holds (`_resolved`).
            answer = None
        selected = answer if answer is not None and (answer in options or kind == "label") else default
        self.choices[choice_id] = Choice(
            choice_id=choice_id,
            kind=kind,
            unit=unit,
            options=options,
            selected=selected,
            sources=sources,
            contribution=contribution,
            fields=fields,
            related=related,
            keep_both_withheld=keep_both_withheld,
            default=default,
        )
        if kind in {"label", "support", "review"}:
            return selected
        for label in sources:
            if kind == "removal":
                took = selected is not None
            elif kind in {"addition", "update", "alternatives"}:
                took = selected in {label, KEEP_BOTH}
            else:
                took = selected == label
            self._offer(label, contribution, took)
            if kind == "removal" and selected is not None:
                self.events.append((label, contribution, _removal_event(unit.family, unit.unit_id, selected)))
                if selected == KEPT_FLAGGED and unit.family == "node":
                    self._concern(unit.unit_id, "removal", label)
        return selected

    def _offer(self, label: str, contribution: UnitRef | None, took: bool) -> None:
        self.offers.append((label, contribution, took))

    # -- lookups

    def _source(self, label: str) -> _Source:
        for source in self.b.sources:
            if source.side.label == label:
                return source
        raise ValidationError(f"{label!r} is not a side of this plan.")

    def _comps(
        self, source: _Source, family: str, unit_id: str, *, removal: bool = False
    ) -> list[Mapping[str, Any] | None]:
        """One unit's comparison payloads: `None` where a state lacks the unit.

        For a removal — the side holding nothing at the identity — a state whose
        member there the side carries elsewhere answers none (§ Default
        treatment).
        """
        return [
            comparison.get(family, unit_id)
            for comparison in self._part(source, family, unit_id)
            if self._comparable(
                family, unit_id, (comparison,), among=(self.w, source.side, comparison)
            )
            and not (
                removal and (family, unit_id) in source.carried.get(comparison.label, ())
            )
        ]

    def _comparable(
        self,
        family: str,
        unit_id: str,
        checked: Sequence[_Side],
        among: Sequence[_Side] | None = None,
    ) -> bool:
        """Whether each checked side's scope covers every family carrying the unit.

        The carrying families are those of the unit on each side among the
        compared ones: a paper's literature family and a change event's subject
        category differ from the unit's own family (sharing.md, § Diff). A side
        supplies no comparison value for a workspace paper one of its papers
        overlaps, nor for that paper's note files and change events (ruling R54).
        """
        sides = tuple(among if among is not None else checked)
        holder = next(
            (side.get(family, unit_id) for side in sides if side.get(family, unit_id) is not None),
            None,
        ) or {}
        if any(side.unclaimed for side in checked):
            paper = _paper_of(family, unit_id, holder)
            if paper is not None and any(paper in side.unclaimed for side in checked):
                return False
        carriers = set()
        for side in sides:
            payload = side.get(family, unit_id)
            carrier = carrying_family(
                family, unit_id, payload if payload is not None else holder,
                side.papers, held=payload is not None,
            )
            if carrier is not None:
                carriers.add(carrier)
        return all(side.covers(carrier) for side in checked for carrier in carriers)

    def _goes_with_copy(self, source: _Source, family: str, unit_id: str) -> bool:
        """Whether a side's Stage belongs to the fresh copy of its kept-both prenode."""
        if family != "stage":
            return False
        payload = source.side.get(family, unit_id)
        prenode = None if payload is None else payload.get("prenode")
        return isinstance(prenode, str) and any(
            side is source
            and copy.get("kind") == "prenode"
            and unit_id in self._stages_of(keeper, prenode)
            for side, keeper, copy in self._represented("node", prenode)
        )

    def _part(self, source: _Source, family: str, unit_id: str) -> tuple[_Side, ...]:
        """The comparison states answering for the part of the material a unit is in.

        Its contribution unit's own answer where one is given, otherwise its
        scope key's for an optional family, otherwise the research state's.
        """
        key = (source.side.label, family, unit_id)
        if key in self.parts:
            return self.parts[key]
        answer: tuple[_Side, ...] | None = None
        if source.units:
            payload = source.side.get(family, unit_id) or self.w.get(family, unit_id)
            for comparison in source.comparisons:
                payload = payload or comparison.get(family, unit_id)
            contribution = self._contribution(family, unit_id, payload or {})
            if contribution is not None:
                answer = source.units.get((contribution.family, contribution.unit_id))
        if answer is None:
            carrier = self._carrier(family, unit_id, source)
            scope_key = families.SCOPE_KEY_BY_FAMILY.get(carrier or family)
            answer = source.research if scope_key is None else source.scopes.get(scope_key, ())
        self.parts[key] = answer
        return answer

    def _carrier(self, family: str, unit_id: str, source: _Source) -> str | None:
        """The family carrying a unit, read from the first side holding it."""
        for side in (self.w, source.side, *source.comparisons):
            payload = side.get(family, unit_id)
            if payload is not None:
                return carrying_family(family, unit_id, payload, side.papers)
        return None

    def real_family(self, family: str, unit_id: str, payload: Mapping[str, Any] | None) -> str:
        """The published family a logical unit's write or deletion goes under.

        A paper's is named by its build policy, and a note file's by the build
        policy its paper has in the result.
        """
        if payload is None:
            return family
        if family == "literature_entry":
            return carrying_family(family, unit_id, payload, {}) or family
        if family == "research_file":
            anchor = payload.get("anchor") or {}
            if anchor.get("kind") == "paper_dir":
                paper = self._paper_family(str(anchor.get("paper")))
                return "restricted_literature_file" if paper == "restricted_literature_entry" else family
        return family

    def _paper_family(self, identity: str, side: _Side | None = None) -> str:
        """The literature family a paper sits in on ``side``, else in the result."""
        if side is not None and identity in side.papers:
            return side.papers[identity][0]
        payload = self._result_payload("literature_entry", identity)
        if payload is not None:
            return carrying_family("literature_entry", identity, payload, {}) or "literature_entry"
        for side in (self.w, *(source.side for source in self.b.sources)):
            placed = side.papers.get(identity)
            if placed is not None:
                return placed[0]
        return "literature_entry"

    def _node_goals(self) -> dict[str, str]:
        goals: dict[str, str] = {}
        sides = [self.w, *(source.side for source in self.b.sources)]
        sides += [comparison for source in self.b.sources for comparison in source.comparisons]
        for side in sides:
            for uid, payload in (side.payloads.get("node") or {}).items():
                target = payload.get("target")
                if isinstance(target, str):
                    goals.setdefault(uid, target)
        return goals

    def _node_goal_unit(self, uid: str) -> UnitRef | None:
        goal = self.node_goal.get(uid)
        return None if goal is None else UnitRef("goal", goal)

    def _contribution_of(self, family: str, unit_id: str, label: str) -> UnitRef | None:
        side = self._source(label).side
        return self._contribution(family, unit_id, side.get(family, unit_id) or {}, side)

    def _contribution(
        self,
        family: str,
        unit_id: str,
        payload: Mapping[str, Any],
        side: _Side | None = None,
    ) -> UnitRef | None:
        """The contribution unit covering one unit (sharing.md, § Contribution units).

        A paper's family is the one the offering side holds it in. A unit an
        alignment displaced belongs to the contribution unit of its source
        identity. A side's copy of a workspace paper an answer took one of the
        side's papers as the version of, its note files and its change events
        belong to that paper (ruling R54).
        """
        version = self._version(family, unit_id, payload, side)
        if version is not None:
            return version
        displaced = self.displaced.get((family, unit_id))
        if displaced is not None:
            unit_id = displaced[0]
        if family == "research_file":
            anchor = payload.get("anchor") or {}
            if anchor.get("kind") == "working_dir" and anchor.get("target"):
                return UnitRef("goal", str(anchor["target"]))
            if anchor.get("kind") == "paper_dir" and anchor.get("paper"):
                paper = str(anchor["paper"])
                return UnitRef(self._paper_family(paper, side), paper)
            return UnitRef(family, unit_id)
        if family == "literature_entry":
            return UnitRef(carrying_family(family, unit_id, payload, {}) or family, unit_id)
        if family in families.CONTRIBUTION_UNIT_FAMILIES:
            return UnitRef(family, unit_id)
        if family == "node":
            target = payload.get("target")
            return UnitRef("goal", str(target)) if target else None
        if family == "node_assessment":
            return self._node_goal_unit(unit_id)
        if family in {"node_annotation", "node_provenance", "flag_event", "node_review_judgment"}:
            return self._node_goal_unit(str(payload.get("node")))
        if family == "node_edit_proposal":
            return self._node_goal_unit(str(payload.get("subject")))
        if family == "product_judgment":
            return self._judgment_contribution(payload, side)
        if family == "stage":
            return UnitRef("goal", str(payload["target"])) if payload.get("target") else None
        if family == "goal_edit_proposal":
            return UnitRef("goal", str(payload.get("goal") or unit_id))
        if family == "communication":
            target = payload.get("target")
            return UnitRef("goal", str(target)) if target else UnitRef("research_context", "project")
        if family == "cluster_node":
            graph = payload.get("graph")
            return UnitRef("cluster_graph", str(graph)) if graph else None
        if family == "change_event":
            return self._change_subject(payload, side)
        return None

    def _own(self, source: _Source, unit_id: str) -> str:
        """The identity ``source``'s side holds a unit under: a taken paper's note
        its identity under its own paper (ruling R54)."""
        return source.side.reanchored.get(unit_id, unit_id)

    def _source_identity(self, source: _Source, family: str, unit_id: str) -> str:
        """The identity ``source``'s side holds the unit standing at ``unit_id``
        under: the one its alignment moved it from, else its own (ruling R71)."""
        move = source.moved.get((family, unit_id))
        if move is not None and move.source is not None:
            return move.source
        return self._own(source, unit_id)

    def _source_root(self, source: _Source, unit_id: str, payload: Mapping[str, Any]) -> str:
        """The root ``source``'s side holds an imported material at: the one its
        alignment moved the root from, else the root it stands at (ruling R71)."""
        move = source.moved.get(("imported_material", unit_id))
        for event in () if move is None else move.events:
            if _member(event)[0] == _ROOTS:
                return event.source_ref
        return str(payload.get("root"))

    def _version(
        self,
        family: str,
        unit_id: str,
        payload: Mapping[str, Any],
        side: _Side | None,
    ) -> UnitRef | None:
        """The side's paper a unit belongs to where an answer took that paper as a
        workspace paper's version: the unit is the taking side's copy of that
        workspace paper, a note file under it, or a change event about it."""
        if not self.b.taken:
            return None
        # A note's paper is its payload's anchor where it has one, as
        # `_contribution` reads it: a moved note is named by the identity it
        # moved from and stands under the anchor it moved to.
        paper = (
            _note_paper(payload)
            if family == "research_file" and payload.get("anchor")
            else _paper_of(family, unit_id, payload)
        )
        label = None if paper is None else self.b.taken.get(paper)
        if label is None:
            return None
        taker = self._source(label).side
        if side is not None:
            if side.label != label:
                return None
        elif taker.get(family, unit_id) is not payload:
            return None
        taken, taken_family = taker.versions[str(paper)]
        return UnitRef(taken_family, taken)

    def _judgment_contribution(
        self, payload: Mapping[str, Any], side: _Side | None = None
    ) -> UnitRef | None:
        """The contribution unit a verdict follows, by its product's kind, as the
        closure takes it (sharing.md, § Complete-Goal closure).

        A prenode verdict's Stage carries the Goal; a target completion names
        its Goal; a write-up file is its own `research_file` unit; a literature
        note follows the literature entry whose folder holds it. A code
        directory, a verdict whose Stage or literature entry no side holds, and
        one whose literature entry sits in a family the workspace's effective
        scope omits follow the Goal of its round.
        """
        target = payload.get("target")
        round_goal = (
            UnitRef("goal", str(target))
            if target
            else self._node_goal_unit(str(payload.get("node")))
        )
        subject = product_subject(payload.get("product_kind"), payload.get("product_ref"))
        if subject is None:
            return round_goal
        kind, ref = subject
        if kind == "goal":
            return UnitRef("goal", ref)
        if kind == "research_file":
            return UnitRef("research_file", ref)
        sides = (side,) if side is not None else ()
        sides += (self.w, *(source.side for source in self.b.sources))
        if kind == "stage":
            for holder in sides:
                stage = holder.get("stage", ref) or {}
                if stage.get("target"):
                    return UnitRef("goal", str(stage["target"]))
            return round_goal
        for holder in sides:
            paper = holder.folders.get(ref)
            if paper is not None:
                family = self._paper_family(paper, holder)
                return UnitRef(family, paper) if self.w.covers(family) else round_goal
        return round_goal

    def _change_subject(self, payload: Mapping[str, Any], side: _Side | None = None) -> UnitRef | None:
        kind, target = payload.get("target_kind"), payload.get("target")
        if kind == "node":
            node = payload.get("node") or target
            return self._node_goal_unit(str(node)) if node else None
        if kind == "target" and target:
            return UnitRef("goal", str(target))
        if kind == "paper" and target:
            return UnitRef(self._paper_family(str(target), side), str(target))
        if kind == "config" and _change_event.subject_family(kind, target, None) == "research_context":
            return UnitRef("research_context", "project")
        return None


def _subject(
    family: str, payload: Mapping[str, Any], *, removal: bool
) -> tuple[str, str] | None:
    """The unit a dependent unit follows, by its payload.

    A note file under a `paper_dir` anchor follows its paper, whose contribution
    unit covers it (sharing.md, § Contribution units).
    """
    if family == "research_file":
        anchor = payload.get("anchor") or {}
        paper = anchor.get("paper") if anchor.get("kind") == "paper_dir" else None
        return ("literature_entry", paper) if isinstance(paper, str) else None
    if family == "change_event":
        kind = payload.get("target_kind")
        if kind == "node":
            node = payload.get("node") or payload.get("target")
            return ("node", node) if isinstance(node, str) else None
        if kind == "target" and isinstance(payload.get("target"), str):
            return ("goal", payload["target"])
        if kind == "paper" and isinstance(payload.get("target"), str):
            return ("literature_entry", payload["target"])
        return None
    rule = _FOLLOWS.get(family) or (_REMOVAL_FOLLOWS.get(family) if removal else None)
    if rule is None:
        return None
    subject = payload.get(rule[1])
    return (rule[0], subject) if isinstance(subject, str) else None


def _at_root(family: str, payload: Mapping[str, Any], root: str) -> dict[str, Any]:
    """A directory unit's payload under the path ``root``.

    A root that is one file lists that file under the root's own name, so its
    one entry is renamed with the root.
    """
    directory = families.family_for(family)
    moved = dict(payload, **{directory.root_field: root})
    held = directory.file_root_object(payload)
    if held is not None:
        moved["entries"] = [[PurePosixPath(root).name, held]]
    return moved


def _required_field(family: str, required: str) -> str | None:
    """The field of ``family`` through which it requires a unit of ``required``."""
    return next(
        (name for name, needed in _REQUIRED.get(family, ()) if needed == required), None
    )


def _names(value: Any, unit_id: str) -> bool:
    """Whether a reference field, a list or a scalar, names ``unit_id``."""
    return unit_id in value if isinstance(value, list) else value == unit_id


def _removal_event(family: str, unit_id: str, decision: str) -> IdentityEvent:
    return IdentityEvent(
        kind="removal", member_family=family, source_ref=unit_id,
        decision=decision,  # type: ignore[arg-type]
    )


# --- comparisons ----------------------------------------------------------


def _presence(
    family: str,
    w: Mapping[str, Any] | None,
    i: Mapping[str, Any] | None,
    comps: Sequence[Mapping[str, Any] | None],
    same: Callable[[str, Mapping[str, Any], Mapping[str, Any]], bool],
) -> str | None:
    """How one incoming side's copy stands against the workspace's (§ Default treatment)."""
    if i is None:
        if w is None or not comps or not any(c is not None for c in comps):
            return None
        return "removal"
    if w is None:
        held = [c is not None for c in comps]
        if not comps or not any(held):
            return "addition"
        if not all(held):
            return "ambiguous"
        unchanged = [same(family, i, c) for c in comps if c is not None]
        if all(unchanged):
            return None
        return "readd" if not any(unchanged) else "ambiguous"
    if same(family, w, i):
        return None
    return "present"


def _group_case(
    family: str,
    fields: tuple[str, ...],
    w: Mapping[str, Any],
    i: Mapping[str, Any],
    comps: Sequence[Mapping[str, Any] | None],
) -> str:
    """One group's case for one side: same, unchanged, incoming, both, conflict or ambiguous."""
    mine, theirs = _project(w, fields), _project(i, fields)
    if not changed_fields(family, mine, theirs):
        return "same"
    if not comps:
        return "conflict"
    outcomes = set()
    for c in comps:
        base = None if c is None else _project(c, fields)
        if base is not None and not changed_fields(family, theirs, base):
            outcomes.add("unchanged")
        elif base is not None and not changed_fields(family, mine, base):
            outcomes.add("incoming")
        else:
            outcomes.add("both")
    return outcomes.pop() if len(outcomes) == 1 else "ambiguous"


def _groups(family: str, *payloads: Mapping[str, Any]) -> list[_Group]:
    """The family's groups, with its remaining fields grouped by `_REST_MODE`."""
    explicit = list(_GROUPS.get(family, ()))
    claimed = {name for group in explicit for name in group.fields + group.passive}
    rest = sorted({name for payload in payloads for name in payload} - claimed)
    mode = _REST_MODE.get(family, "main")
    if mode == "field":
        return explicit + [_Group(name, "field", (name,)) for name in rest]
    main = [group for group in explicit if group.mode == "main"]
    if main:
        return explicit
    return explicit + ([_Group("unit", "main", tuple(rest))] if rest else [])


def _main_group(family: str, payload: Mapping[str, Any]) -> str | None:
    """The name of the group holding a unit's statement, if it has one."""
    return next(
        (group.name for group in _groups(family, payload) if group.mode == "main"), None
    )


def _recorded(payload: Mapping[str, Any]) -> tuple[str | None, Any]:
    """Where a change record's field is decided: the family and field of the
    decision holding it (`_RECORDED_OPERATIONS`, `_RECORDED_FIELDS`), or `None`
    and the field as recorded, which its subject's own groups hold."""
    if payload.get("target_kind") == "node":
        recorded = _RECORDED_OPERATIONS.get(str(payload.get("operation")))
        if recorded is None:
            recorded = _RECORDED_FIELDS.get(str(payload.get("field")))
        if recorded is not None:
            return recorded
    return None, payload.get("field")


def _main_fields(family: str, payload: Mapping[str, Any]) -> tuple[str, ...]:
    for group in _groups(family, payload):
        if group.mode == "main":
            return group.fields
    return ()


def _project(payload: Mapping[str, Any], fields: Sequence[str]) -> dict[str, Any]:
    return {name: payload[name] for name in fields if name in payload}


def _all_same(
    family: str,
    payloads: Sequence[Mapping[str, Any] | None],
    same: Callable[[str, Mapping[str, Any], Mapping[str, Any]], bool],
) -> bool:
    first = payloads[0]
    return all(
        (p is None and first is None)
        or (p is not None and first is not None and same(family, p, first))
        for p in payloads
    )


def _merged_against(
    group: _Group, key: Callable[[Any], str], mine: list[Any], theirs: list[Any], base: list[Any]
) -> list[Any]:
    """The workspace's relationship with the side's changes against one comparison state."""
    def without_freshness(elements: list[Any]) -> list[Any]:
        # Freshness is selected after assembly. It must not change the existing
        # choice of product order or saved snapshot fields, including hashes.
        return [
            {name: value for name, value in element.items() if name != "content_dirty"}
            if isinstance(element, Mapping) else element
            for element in elements
        ]

    if group.mode == "ordered" and (
        canonical_json(without_freshness(mine)) == canonical_json(without_freshness(base))
    ):
        return theirs
    base_keys = {key(element) for element in base}
    their_keys = {key(element) for element in theirs}
    mine_keys = {key(element) for element in mine}
    kept = [
        element for element in mine
        if not (key(element) in base_keys and key(element) not in their_keys)
    ]
    added = [
        element for element in theirs
        if key(element) not in base_keys and key(element) not in mine_keys
    ]
    return _joined(group, kept, added)


def _side_reading(
    group: _Group,
    key: Callable[[Any], str],
    mine: list[Any],
    theirs: list[Any],
    bases: list[list[Any]],
) -> list[Any]:
    """The relationship the side's option takes where comparison states disagree.

    An element every comparison state treats alike — added, removed, or left —
    takes that treatment; one they treat differently is present as the side
    holds it. An ordered membership takes the side's order, the workspace's own
    elements after it.
    """
    their_keys = {key(element) for element in theirs}
    mine_keys = {key(element) for element in mine}
    base_keys = [{key(element) for element in base} for base in bases]

    def present(element_key: str) -> bool:
        treatments = {
            "added" if element_key in their_keys and element_key not in keys
            else "removed" if element_key not in their_keys and element_key in keys
            else "left"
            for keys in base_keys
        }
        if len(treatments) > 1:
            return element_key in their_keys
        (treatment,) = treatments
        return treatment == "added" or (treatment == "left" and element_key in mine_keys)

    if group.mode == "ordered":
        return _appended(
            [element for element in theirs if present(key(element))],
            [
                element for element in mine
                if key(element) not in their_keys and present(key(element))
            ],
        )
    return [element for element in mine if present(key(element))] + [
        element for element in theirs
        if key(element) not in mine_keys and present(key(element))
    ]


def _element_key(group: _Group) -> Callable[[Any], str]:
    if group.mode == "ordered":
        return lambda element: str((element or {}).get("node"))
    return lambda element: canonical_json(element).decode("utf-8")


def _same_value(family: str, name: str, left: Any, right: Any) -> bool:
    return not changed_fields(family, {name: left or []}, {name: right or []})


def _joined(group: _Group, kept: list[Any], added: list[Any]) -> list[Any]:
    return kept + added if group.mode == "relationship" else _appended(kept, added)


def _appended(elements: list[Any], added: list[Any]) -> list[Any]:
    """Append ordered-membership elements after the last one's sort order."""
    if not added:
        return list(elements)
    orders = [e.get("sort_order") for e in elements if isinstance(e, Mapping) and isinstance(e.get("sort_order"), int)]
    start = (max(orders) + 1) if orders else 0
    return list(elements) + [
        dict(element, sort_order=start + offset) if isinstance(element, Mapping) else element
        for offset, element in enumerate(added)
    ]


def _inheritance_payload(event: Mapping[str, Any]) -> dict[str, Any]:
    if event.get("operation") in FLAG_CASCADE_OPERATIONS:
        return flag_cascade_payload(event.get("new_value"))
    return {}


def _rebind(
    family: str,
    payload: Mapping[str, Any],
    mapping: Mapping[str, str],
    stages: Mapping[str, str] | None = None,
    records: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """``payload`` with each live node reference moved through ``mapping``.

    A prenode verdict's `product_ref` names a Stage and moves through
    ``stages``; a report's `record_dir` citation names a record directory by
    path and moves through ``records``, each record directory's path to its
    rename.
    """
    result = dict(payload)
    if records and family == "communication" and isinstance(result.get("payload"), Mapping):
        result["payload"] = _record_directory.rebind_citations(result["payload"], records)
    if (
        stages
        and family == "product_judgment"
        and result.get("product_kind") == "prenode"
        and isinstance(result.get("product_ref"), str)
    ):
        result["product_ref"] = stages.get(result["product_ref"], result["product_ref"])
    if not mapping:
        return result
    for path in _NODE_REFERENCES.get(family, ()):
        if path.endswith("[]"):
            name = path[:-2]
            if isinstance(result.get(name), list):
                result[name] = [mapping.get(str(value), value) if isinstance(value, str) else value for value in result[name]]
        elif "[]." in path:
            name, sub = path.split("[].", 1)
            if isinstance(result.get(name), list):
                result[name] = [
                    dict(element, **{sub: mapping.get(str(element.get(sub)), element.get(sub))})
                    if isinstance(element, Mapping) else element
                    for element in result[name]
                ]
        elif isinstance(result.get(path), str):
            result[path] = mapping.get(result[path], result[path])
    if family == "change_event" and result.get("target_kind") == "node" and isinstance(result.get("target"), str):
        result["target"] = mapping.get(result["target"], result["target"])
    if family == "change_event":
        cascade = _inheritance_payload(result)
        if cascade:
            original = flag_cascade_json(cascade)
            if isinstance(anchor := cascade.get("anchor_uid"), str):
                cascade["anchor_uid"] = mapping.get(anchor, anchor)
            if isinstance(tips := cascade.get("cleared_tip_uids"), list):
                cascade["cleared_tip_uids"] = [mapping.get(tip, tip) for tip in tips]
            for kind in ("stamped", "cleared", "repointed"):
                for member in cascade.get(kind) or ():
                    if isinstance(member, dict):
                        for key in ("uid", "source_uid", "old_source_uid"):
                            if isinstance(uid := member.get(key), str):
                                member[key] = mapping.get(uid, uid)
            rebound = flag_cascade_json(cascade)
            if rebound != original:
                result["new_value"] = rebound
    return result


def _once(family: str, unit_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """``payload`` with each node relationship naming every node once, the first
    element naming it kept, and a node not among its own dependencies."""
    result = dict(payload)
    for name, sub in _NODE_LIST_REFERENCES.get(family, ()):
        elements = result.get(name)
        if not isinstance(elements, list):
            continue
        seen: set[str] = set() if family != "node" else {unit_id}
        kept: list[Any] = []
        for element in elements:
            node = _element_node(element, sub)
            if isinstance(node, str) and node in seen:
                continue
            if isinstance(node, str):
                seen.add(node)
            kept.append(element)
        result[name] = kept
    return result


def _label_key(family: str, value: str) -> str:
    """The key a label is unique under, as the store looks one up.

    A Goal's is `targets.label_key`, `store/targets.py`'s `_target_label_key`:
    trimmed, internal whitespace collapsed, case-folded. A node's label and a
    Stage's handle are looked up in their normalized form.
    """
    if family == "goal":
        return re.sub(r"\s+", " ", value.strip()).casefold()
    if family in _UPPER_CASE_LABELS:
        return _store_label(value)
    return value


def _store_label(value: str) -> str:
    """A node label or Stage handle as the store looks one up: a `draft:` name
    through `normalize_draft_handle`, any other through `normalize_label`."""
    stripped = value.strip()
    if stripped.lower().startswith("draft:"):
        return normalize_draft_handle(stripped.split(":", 1)[1])
    return normalize_label(stripped)


def _answered_label(family: str, payload: Mapping[str, Any], answer: str) -> str:
    """A `label:` answer in the store's label form (sharing.md, § Identity and labels).

    A prenode's label is its Stage's handle, so it and a Stage's handle take the
    `draft:` form; a stable node's label is normalized; a Goal's label and a
    cluster id are written as given, trimmed.
    """
    if family == "stage" or (family == "node" and payload.get("kind") == "prenode"):
        stem = answer.strip()
        if stem.lower().startswith("draft:"):
            stem = stem.split(":", 1)[1]
        label, name = normalize_draft_handle(stem), normalize_label(stem)
    elif family == "node":
        label = name = normalize_label(answer)
    else:
        label = name = answer.strip()
    if not name:
        raise ValidationError(
            f"The label {answer!r} leaves no name once written in a label's form; "
            "answer with another label."
        )
    return label


def _hex_body(uid: str) -> str:
    return uid.rsplit("-", 1)[-1]
